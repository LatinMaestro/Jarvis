"""Announce new YouTube uploads, unlisted ones included, in a Discord channel.

YouTube only shows unlisted uploads to the channel's owner, so this signs in
once with read-only access and then polls. Uploads by anyone with access to the
channel are picked up. Private videos and drafts are remembered and announced
only once they become unlisted or public.

Everything needed at runtime (Google keys, sign-in, which videos were already
announced) is stored in the bot's SQLite database, never in the repository.
"""

import asyncio
import base64
import hashlib
import re
import secrets
import time
import urllib.parse

import aiohttp
import discord
from discord.ext import commands, tasks


AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://www.googleapis.com/youtube/v3"
SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
# Nothing listens here. After signing in, the browser lands on this address
# with a one-time code in it, and the address is pasted back into Discord.
REDIRECT_URI = "http://127.0.0.1:53682/"

DEFAULT_CHANNEL_NAME = "clips"
POLL_MINUTES = 2
# search.list is expensive, so it only runs as an hourly backstop.
SEARCH_INTERVAL_SECONDS = 3600
MAX_PENDING_CHECKED = 100

VISIBLE = {"public", "unlisted"}
DEAD_UPLOADS = {"deleted", "failed", "rejected"}


class YouTubeError(Exception):
    """A YouTube call failed; trying again later may work."""


class SignInExpired(YouTubeError):
    """Google no longer accepts the saved sign-in."""


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
class Store:
    def __init__(self, conn):
        self.conn = conn
        conn.execute(
            "CREATE TABLE IF NOT EXISTS youtube_settings (k TEXT PRIMARY KEY, v TEXT)"
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS youtube_videos (
                video_id TEXT PRIMARY KEY,
                state TEXT NOT NULL CHECK (state IN ('pending', 'done')),
                added_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        conn.commit()

    def get(self, key):
        row = self.conn.execute(
            "SELECT v FROM youtube_settings WHERE k=?", (key,)
        ).fetchone()
        return row[0] if row else None

    def set(self, **values):
        for key, value in values.items():
            if value is None:
                self.conn.execute("DELETE FROM youtube_settings WHERE k=?", (key,))
            else:
                self.conn.execute(
                    "INSERT INTO youtube_settings(k, v) VALUES(?, ?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                    (key, str(value)),
                )
        self.conn.commit()

    def known(self):
        return {r[0] for r in self.conn.execute("SELECT video_id FROM youtube_videos")}

    def pending(self):
        return [
            r[0]
            for r in self.conn.execute(
                "SELECT video_id FROM youtube_videos WHERE state='pending' "
                "ORDER BY rowid DESC LIMIT ?",
                (MAX_PENDING_CHECKED,),
            )
        ]

    def mark(self, video_id, state):
        self.conn.execute(
            "INSERT INTO youtube_videos(video_id, state) VALUES(?, ?) "
            "ON CONFLICT(video_id) DO UPDATE SET state=excluded.state",
            (video_id, state),
        )
        self.conn.commit()

    def forget_videos(self):
        self.conn.execute("DELETE FROM youtube_videos")
        self.conn.commit()


# ---------------------------------------------------------------------------
# Google sign-in
# ---------------------------------------------------------------------------
def new_sign_in(client_id):
    """Return (url, state, verifier) for one sign-in attempt."""
    state = secrets.token_urlsafe(12)
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    query = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "scope": SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        }
    )
    return f"{AUTH_URL}?{query}", state, verifier


def code_from_address(address, state):
    """Pull the one-time code out of the pasted address, or raise ValueError."""
    query = urllib.parse.urlsplit(address.strip()).query or address.strip().partition("?")[2]
    params = urllib.parse.parse_qs(query)
    if "error" in params:
        raise ValueError("Google says the sign-in was cancelled or refused. Please try again.")
    if "code" not in params:
        raise ValueError(
            "That isn't the right address. After signing in, copy the whole address "
            "of the page that won't load. It starts with 127.0.0.1."
        )
    if params.get("state") != [state]:
        raise ValueError(
            "That address is from an earlier try. Use the sign-in button above, "
            "then paste the new address."
        )
    return params["code"][0]


class YouTube:
    """The few YouTube calls the announcer needs."""

    def __init__(self, store, session_factory=aiohttp.ClientSession):
        self.store = store
        self.session_factory = session_factory
        self._access_token = None
        self._expires_at = 0.0

    async def _request(self, method, url, **kwargs):
        timeout = aiohttp.ClientTimeout(total=30)
        try:
            async with self.session_factory(timeout=timeout) as session:
                async with session.request(method, url, **kwargs) as response:
                    try:
                        body = await response.json(content_type=None)
                    except ValueError:
                        body = None
                    return response.status, body if isinstance(body, dict) else {}
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise YouTubeError(f"could not reach Google ({type(exc).__name__})") from exc

    async def _token_request(self, **fields):
        status, body = await self._request(
            "POST",
            TOKEN_URL,
            data={
                "client_id": self.store.get("client_id"),
                "client_secret": self.store.get("client_secret"),
                **fields,
            },
        )
        if status == 200 and body.get("access_token"):
            self._access_token = body["access_token"]
            self._expires_at = time.monotonic() + int(body.get("expires_in", 3600)) - 120
            return body
        error = body.get("error", f"HTTP {status}")
        if error in ("invalid_grant", "invalid_client", "unauthorized_client", "deleted_client"):
            raise SignInExpired(error)
        raise YouTubeError(f"Google sign-in failed: {error}")

    async def finish_sign_in(self, code, verifier):
        body = await self._token_request(
            grant_type="authorization_code",
            code=code,
            code_verifier=verifier,
            redirect_uri=REDIRECT_URI,
        )
        if not body.get("refresh_token"):
            raise YouTubeError("Google did not return a lasting sign-in")
        return body["refresh_token"]

    async def get(self, resource, **params):
        for attempt in (1, 2):
            if not self._access_token or time.monotonic() >= self._expires_at:
                await self._token_request(
                    grant_type="refresh_token",
                    refresh_token=self.store.get("refresh_token"),
                )
            status, body = await self._request(
                "GET",
                f"{API_BASE}/{resource}",
                params=params,
                headers={"Authorization": f"Bearer {self._access_token}"},
            )
            if status == 200:
                return body
            if status == 401 and attempt == 1:
                self._access_token = None
                continue
            error = body.get("error")
            message = error.get("message") if isinstance(error, dict) else None
            raise YouTubeError(f"{resource}: {message or f'HTTP {status}'}")

    async def my_channel(self):
        body = await self.get("channels", part="snippet,contentDetails", mine="true")
        items = body.get("items") or []
        if not items:
            return None
        return {
            "id": items[0]["id"],
            "title": items[0]["snippet"]["title"],
            "uploads": items[0]["contentDetails"]["relatedPlaylists"]["uploads"],
        }

    async def _ids(self, resource, read_id, all_pages, **params):
        ids = []
        while True:
            try:
                body = await self.get(resource, maxResults="50", **params)
            except YouTubeError as exc:
                # A channel without any videos has no uploads playlist yet.
                if resource == "playlistItems" and "cannot be found" in str(exc):
                    return ids
                raise
            ids += [read_id(item) for item in body.get("items", [])]
            if not all_pages or not body.get("nextPageToken"):
                return ids
            params["pageToken"] = body["nextPageToken"]

    async def uploads(self, playlist_id, all_pages=False):
        return await self._ids(
            "playlistItems",
            lambda item: item["contentDetails"]["videoId"],
            all_pages,
            part="contentDetails",
            playlistId=playlist_id,
        )

    async def search_mine(self, all_pages=False):
        return await self._ids(
            "search",
            lambda item: item["id"]["videoId"],
            all_pages,
            part="id",
            forMine="true",
            type="video",
            order="date",
        )

    async def videos(self, video_ids):
        found = {}
        for start in range(0, len(video_ids), 50):
            body = await self.get(
                "videos",
                part="snippet,status",
                id=",".join(video_ids[start:start + 50]),
                maxResults="50",
            )
            for item in body.get("items", []):
                found[item["id"]] = {
                    "id": item["id"],
                    "title": item["snippet"]["title"],
                    "published": item["snippet"].get("publishedAt", ""),
                    "privacy": item["status"].get("privacyStatus"),
                    "upload": item["status"].get("uploadStatus"),
                }
        return found


# ---------------------------------------------------------------------------
# Deciding what to announce
# ---------------------------------------------------------------------------
def is_ready(video):
    """True once anyone with the link can watch the video."""
    return video["privacy"] in VISIBLE and video["upload"] == "processed"


async def search_or_nothing(youtube, all_pages=False):
    """The search is only a backstop, so its failure must not stop a check."""
    try:
        return await youtube.search_mine(all_pages=all_pages)
    except SignInExpired:
        raise
    except YouTubeError as exc:
        print("YouTube clips: backstop search failed:", exc)
        return []


async def remember_existing(store, youtube, uploads_playlist):
    """Mark what is already on the channel, so only later uploads are announced."""
    ids = await youtube.uploads(uploads_playlist, all_pages=True)
    ids += await search_or_nothing(youtube, all_pages=True)
    videos = await youtube.videos(list(dict.fromkeys(ids)))
    for video in videos.values():
        waiting = not is_ready(video) and video["upload"] not in DEAD_UPLOADS
        store.mark(video["id"], "pending" if waiting else "done")
    return list(videos.values())


async def find_new(store, youtube, search=False):
    """Return videos to announce, oldest first. The caller marks them done."""
    ids = await youtube.uploads(store.get("uploads_playlist"))
    if search:
        ids += await search_or_nothing(youtube)
    known = store.known()
    unseen = [i for i in dict.fromkeys(ids) if i not in known]
    to_check = unseen + store.pending()
    if not to_check:
        return []

    videos = await youtube.videos(to_check)
    ready = []
    for video_id in to_check:
        video = videos.get(video_id)
        if video is None:
            # Deleted while waiting. If it's brand new, look again next time.
            if video_id in known:
                store.mark(video_id, "done")
        elif video["upload"] in DEAD_UPLOADS:
            store.mark(video_id, "done")
        elif is_ready(video):
            ready.append(video)
        else:
            store.mark(video_id, "pending")
    return sorted(ready, key=lambda v: v["published"])


def announcement(channel_title, video):
    title = discord.utils.escape_markdown(video["title"])
    channel_title = discord.utils.escape_markdown(channel_title)
    return (
        f"🎬 Hey, there's a new video on {channel_title}: **{title}**\n"
        f"https://youtu.be/{video['id']}"
    )


# ---------------------------------------------------------------------------
# Discord
# ---------------------------------------------------------------------------
class Announcer:
    def __init__(self, bot, conn):
        self.bot = bot
        self.store = Store(conn)
        self.youtube = YouTube(self.store)
        self.last_search = None
        self.last_error = None
        self.lock = asyncio.Lock()  # a check and a new sign-in must not overlap
        self.loop = tasks.loop(minutes=POLL_MINUTES)(self.tick)

    def start(self):
        # Keeps the button on an older welcome post working after a restart.
        self.bot.add_view(WelcomeView(self))
        if not self.loop.is_running():
            self.loop.start()

    async def discord_channel(self):
        channel_id = int(self.store.get("discord_channel_id"))
        return self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)

    async def post_welcome(self, admin_id):
        """Post or update the welcome message. Editor requests go to admin_id."""
        channel = await self.discord_channel()
        text = welcome_text(self.store.get("channel_title"), self.store.get("channel_id"))
        view = WelcomeView(self)
        message = None
        if self.store.get("welcome_message_id"):
            try:
                message = await channel.fetch_message(int(self.store.get("welcome_message_id")))
                await message.edit(content=text, view=view)
            except discord.NotFound:
                message = None
        if message is None:
            message = await channel.send(text, view=view)
        self.store.set(welcome_message_id=message.id, editor_admin_id=admin_id)
        try:
            await message.pin()
        except discord.HTTPException:
            pass  # Pinning is only a nicety and needs an extra permission.
        return message

    async def send_editor_request(self, user, email):
        """Pass one request privately to the admin. The email isn't stored."""
        admin_id = int(self.store.get("editor_admin_id"))
        admin = self.bot.get_user(admin_id) or await self.bot.fetch_user(admin_id)
        title = discord.utils.escape_markdown(self.store.get("channel_title"))
        name = discord.utils.escape_markdown(user.display_name)
        await admin.send(
            f"✋ **{name}** ({user.mention}) would like to be an editor on **{title}**.\n"
            f"Email: `{email}`\n"
            f"To invite them, open <https://studio.youtube.com/channel/{self.store.get('channel_id')}>, "
            "then **Settings**, **Permissions**, **Invite**. Paste the email, choose **Editor** and save.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def tick(self):
        """One check. Never raises, so the loop keeps running."""
        async with self.lock:
            await self._tick()

    async def _tick(self):
        if not self.store.get("refresh_token") or self.store.get("expired"):
            return
        try:
            await self.check()
            self.last_error = None
        except SignInExpired:
            self.store.set(expired="1")
            self.last_error = "The YouTube sign-in has stopped working."
            print("YouTube clips: sign-in expired")
            try:
                channel = await self.discord_channel()
                await channel.send(
                    "⚠️ I've lost my YouTube sign-in, so new videos won't show up here. "
                    "An admin can fix it by typing `!youtube_connect`."
                )
            except discord.HTTPException as exc:
                print("YouTube clips: could not post the warning:", repr(exc))
        except Exception as exc:
            self.last_error = str(exc) or type(exc).__name__
            print("YouTube clips: check failed:", repr(exc))

    async def check(self):
        now = time.monotonic()
        search = self.last_search is None or now - self.last_search >= SEARCH_INTERVAL_SECONDS
        new = await find_new(self.store, self.youtube, search=search)
        if search:
            self.last_search = now
        if not new:
            return
        channel = await self.discord_channel()
        for video in new:
            await channel.send(
                announcement(self.store.get("channel_title"), video),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            self.store.mark(video["id"], "done")

    async def connect(self, code, verifier, discord_channel_id):
        """Finish the sign-in. Returns the message to show."""
        # A separate client, so a failed attempt leaves a working one alone.
        trial = YouTube(self.store, self.youtube.session_factory)
        refresh_token = await trial.finish_sign_in(code, verifier)
        channel = await trial.my_channel()
        if channel is None:
            raise YouTubeError(
                "that Google account has no YouTube channel of its own. "
                "Sign in with the account that owns the channel"
            )

        async with self.lock:
            if self.store.get("channel_id") != channel["id"]:
                self.store.set(refresh_token=None, channel_id=None)
                self.store.forget_videos()
                videos = await remember_existing(self.store, trial, channel["uploads"])
                unlisted = sum(v["privacy"] == "unlisted" for v in videos)
                seen = (
                    f"I can see {len(videos)} videos already there, {unlisted} of them "
                    "unlisted. I won't post those, only new ones."
                )
            else:
                seen = "Anything uploaded while I was signed out will be posted shortly."
            self.store.set(
                refresh_token=refresh_token,
                channel_id=channel["id"],
                channel_title=channel["title"],
                uploads_playlist=channel["uploads"],
                discord_channel_id=discord_channel_id,
                expired=None,
            )
            self.youtube = trial
            self.last_search = None
            self.last_error = None
        title = discord.utils.escape_markdown(channel["title"])
        return (
            f"✅ Connected to **{title}**. New videos will be posted in "
            f"<#{discord_channel_id}>.\n{seen}"
        )


class KeysModal(discord.ui.Modal, title="Google keys"):
    client_id = discord.ui.TextInput(
        label="Client ID", placeholder="Ends in .apps.googleusercontent.com", max_length=200
    )
    client_secret = discord.ui.TextInput(label="Client secret", max_length=200)

    def __init__(self, announcer, discord_channel_id):
        super().__init__()
        self.announcer = announcer
        self.discord_channel_id = discord_channel_id

    async def on_submit(self, interaction):
        client_id = str(self.client_id).strip()
        client_secret = str(self.client_secret).strip()
        if not re.fullmatch(r"[\w.-]+\.apps\.googleusercontent\.com", client_id):
            await interaction.response.send_message(
                "That Client ID doesn't look right. It should end in "
                "`.apps.googleusercontent.com`. Press the keys button to try again.",
                ephemeral=True,
            )
            return
        self.announcer.store.set(client_id=client_id, client_secret=client_secret)
        await send_sign_in(interaction, self.announcer, self.discord_channel_id)


class AddressModal(discord.ui.Modal, title="Paste the address"):
    address = discord.ui.TextInput(
        label="Address of the page that won't load",
        placeholder="127.0.0.1:53682/?state=...",
        style=discord.TextStyle.paragraph,
        max_length=3000,
    )

    def __init__(self, announcer, discord_channel_id, state, verifier):
        super().__init__()
        self.announcer = announcer
        self.discord_channel_id = discord_channel_id
        self.state = state
        self.verifier = verifier

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            code = code_from_address(str(self.address), self.state)
            message = await self.announcer.connect(
                code, self.verifier, self.discord_channel_id
            )
        except ValueError as exc:
            message = f"❌ {exc}"
        except SignInExpired as exc:
            message = (
                f"❌ Google didn't accept that (`{exc}`). Type `!youtube_connect` and "
                "try again. If it keeps happening, enter the Google keys again."
            )
        except YouTubeError as exc:
            message = f"❌ It didn't work: {exc}. Type `!youtube_connect` to try again."
        await interaction.followup.send(message, ephemeral=True)


class SignInView(discord.ui.View):
    def __init__(self, announcer, discord_channel_id):
        super().__init__(timeout=1800)
        self.announcer = announcer
        self.discord_channel_id = discord_channel_id
        url, self.state, self.verifier = new_sign_in(announcer.store.get("client_id"))
        self.add_item(discord.ui.Button(label="1. Sign in with Google", url=url, row=0))

    @discord.ui.button(label="2. Paste the address", style=discord.ButtonStyle.primary, row=1)
    async def paste(self, interaction, _button):
        await interaction.response.send_modal(
            AddressModal(self.announcer, self.discord_channel_id, self.state, self.verifier)
        )


async def send_sign_in(interaction, announcer, discord_channel_id):
    await interaction.response.send_message(
        "**1.** Press **Sign in with Google**, pick the account that owns the YouTube "
        "channel, and allow access.\n"
        "**2.** You'll land on a page that **won't load**. That's expected. Copy its whole "
        "address from the top of the browser.\n"
        "**3.** Come back here, press **Paste the address**, and paste it in.",
        view=SignInView(announcer, discord_channel_id),
        ephemeral=True,
    )


class ConnectView(discord.ui.View):
    """Public starting message. Everything after a press is only shown to the presser."""

    def __init__(self, announcer, owner_id, discord_channel_id):
        super().__init__(timeout=3600)
        self.announcer = announcer
        self.owner_id = owner_id
        self.discord_channel_id = discord_channel_id
        self.sign_in.disabled = not announcer.store.get("client_id")

    async def interaction_check(self, interaction):
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message(
            "Only the person who typed the command can use these buttons.", ephemeral=True
        )
        return False

    @discord.ui.button(label="Enter Google keys", style=discord.ButtonStyle.primary)
    async def keys(self, interaction, _button):
        await interaction.response.send_modal(
            KeysModal(self.announcer, self.discord_channel_id)
        )

    @discord.ui.button(label="Sign in again with saved keys")
    async def sign_in(self, interaction, _button):
        await send_sign_in(interaction, self.announcer, self.discord_channel_id)


def welcome_text(channel_title, channel_id):
    title = discord.utils.escape_markdown(channel_title)
    return (
        "# 🎬 Welcome to Clips\n"
        f"Jarvis posts every unlisted or public video here as it's uploaded to the "
        f"**{title}** YouTube channel:\n"
        f"https://www.youtube.com/channel/{channel_id}\n\n"
        "**Want to upload your own clips?**\n"
        "Press the button below and enter your Google account email to be added as an "
        "editor on our shared channel. Only the channel's admin will see your email."
    )


class EditorRequestModal(discord.ui.Modal, title="Become an editor"):
    email = discord.ui.TextInput(
        label="Your Google account email", placeholder="you@gmail.com", max_length=254
    )

    def __init__(self, announcer):
        super().__init__()
        self.announcer = announcer

    async def on_submit(self, interaction):
        email = str(self.email).strip()
        if not re.fullmatch(r"[^\s@`<>]+@[^\s@`<>]+\.[^\s@`<>]+", email):
            await interaction.response.send_message(
                "That doesn't look like an email address. Please press the button and try again.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.announcer.send_editor_request(interaction.user, email)
            message = (
                "✅ Sent to the channel's admin. Once they invite you, look for an email "
                "from YouTube and accept it to start uploading."
            )
        except (discord.HTTPException, TypeError) as exc:
            print("YouTube clips: could not pass on an editor request:", type(exc).__name__)
            message = "❌ I couldn't reach the channel's admin. Please message them yourself."
        await interaction.followup.send(message, ephemeral=True)


class WelcomeView(discord.ui.View):
    def __init__(self, announcer):
        super().__init__(timeout=None)
        self.announcer = announcer

    @discord.ui.button(
        label="Become an editor",
        style=discord.ButtonStyle.primary,
        custom_id="youtube_clips:become_editor",
    )
    async def become_editor(self, interaction, _button):
        await interaction.response.send_modal(EditorRequestModal(self.announcer))


async def find_or_create_channel(guild):
    for channel in guild.text_channels:
        if channel.name == DEFAULT_CHANNEL_NAME:
            return channel
    return await guild.create_text_channel(
        DEFAULT_CHANNEL_NAME, topic="New videos from our YouTube channel, posted by Jarvis."
    )


def setup(bot, conn):
    """Register the commands and return the announcer. Call start() once ready."""
    announcer = Announcer(bot, conn)

    def is_admin(ctx):
        return ctx.guild is not None and ctx.author.guild_permissions.administrator

    @bot.command(name="youtube_connect")
    async def youtube_connect(ctx, channel: discord.TextChannel = None):
        if not is_admin(ctx):
            await ctx.send("Only a server administrator can connect YouTube.")
            return
        try:
            channel = channel or await find_or_create_channel(ctx.guild)
        except discord.Forbidden:
            await ctx.send(
                f"I'm not allowed to make channels here. Please make a text channel called "
                f"`{DEFAULT_CHANNEL_NAME}`, then type `!youtube_connect` again."
            )
            return
        allowed = channel.permissions_for(ctx.guild.me)
        if not (allowed.view_channel and allowed.send_messages and allowed.embed_links):
            await ctx.send(
                f"I can't post in {channel.mention}. Please allow me to view it, send "
                "messages and embed links there, then type `!youtube_connect` again."
            )
            return
        await ctx.send(
            f"New videos will go in {channel.mention}. Now let's connect YouTube. "
            "Only you will see what you enter.",
            view=ConnectView(announcer, ctx.author.id, channel.id),
        )

    @youtube_connect.error
    async def youtube_connect_error(ctx, error):
        if isinstance(error, commands.BadArgument):
            await ctx.send("I couldn't find that channel. Try `!youtube_connect #clips`.")
            return
        print("YouTube clips: !youtube_connect failed:", repr(error))
        await ctx.send("Something went wrong. Please try `!youtube_connect` again.")

    @bot.command(name="clips_welcome")
    async def clips_welcome(ctx):
        if not is_admin(ctx):
            await ctx.send("Only a server administrator can post the clips welcome message.")
            return
        if not announcer.store.get("channel_id"):
            await ctx.send("Please connect YouTube first with `!youtube_connect`.")
            return
        try:
            message = await announcer.post_welcome(ctx.author.id)
        except discord.HTTPException as exc:
            print("YouTube clips: welcome post failed:", repr(exc))
            await ctx.send("I couldn't post in the clips channel. Please check I'm allowed to.")
            return
        await ctx.send(
            f"✅ The welcome message is up: {message.jump_url}\n"
            "I'll send editor requests to you in a direct message."
        )

    @bot.command(name="youtube_status")
    async def youtube_status(ctx):
        store = announcer.store
        if not store.get("refresh_token"):
            text = "YouTube isn't connected yet. An admin can type `!youtube_connect`."
        elif store.get("expired"):
            text = "⚠️ My YouTube sign-in stopped working. An admin can type `!youtube_connect`."
        else:
            title = discord.utils.escape_markdown(store.get("channel_title"))
            text = (
                f"✅ Watching **{title}** every {POLL_MINUTES} minutes and posting in "
                f"<#{store.get('discord_channel_id')}>."
            )
            if announcer.last_error:
                text += "\n⚠️ The last check failed. I'll keep trying."
        await ctx.send(text, allowed_mentions=discord.AllowedMentions.none())

    return announcer
