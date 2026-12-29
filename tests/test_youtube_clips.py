import contextlib
import io
import sqlite3
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import discord
from aiohttp import web
from discord.ext import commands

from jarvis import youtube_clips as yc


CLIENT_ID = "1234567890-" + "a" * 32 + ".apps.googleusercontent.com"


class FakeGoogle:
    """A local stand-in for Google's token and YouTube endpoints."""

    def __init__(self):
        self.videos = {}  # id -> [title, privacy, uploadStatus]
        self.hidden_from_playlist = set()
        self.token_error = None
        self.search_fails = False
        self.token_forms = []
        self.channel_id = "UC1"

    async def __aenter__(self):
        app = web.Application()
        app.router.add_post("/token", self.token)
        app.router.add_get("/{resource}", self.api)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        self.patches = [
            mock.patch.object(yc, "TOKEN_URL", f"{base}/token"),
            mock.patch.object(yc, "API_BASE", base),
        ]
        for patch in self.patches:
            patch.start()
        return self

    async def __aexit__(self, *_exc):
        for patch in self.patches:
            patch.stop()
        await self.runner.cleanup()

    def add(self, video_id, privacy="unlisted", upload="processed", title=None):
        self.videos[video_id] = [title or f"Title {video_id}", privacy, upload]

    async def token(self, request):
        self.token_forms.append(dict(await request.post()))
        if self.token_error:
            return web.json_response({"error": self.token_error}, status=400)
        return web.json_response(
            {"access_token": "access", "refresh_token": "refresh", "expires_in": 3600}
        )

    async def api(self, request):
        if request.headers.get("Authorization") != "Bearer access":
            return web.json_response({"error": {"message": "bad token"}}, status=401)
        resource = request.match_info["resource"]
        newest_first = list(reversed(self.videos))
        if resource == "channels":
            items = [{
                "id": self.channel_id,
                "snippet": {"title": "Test Channel"},
                "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}},
            }]
            return web.json_response({"items": items})
        if resource == "videos":
            wanted = request.query["id"].split(",")
            assert len(wanted) <= 50
            order = list(self.videos)
            return web.json_response({"items": [
                {
                    "id": i,
                    "snippet": {
                        "title": self.videos[i][0],
                        "publishedAt": f"2026-01-01T00:00:{order.index(i):04d}Z",
                    },
                    "status": {
                        "privacyStatus": self.videos[i][1],
                        "uploadStatus": self.videos[i][2],
                    },
                }
                for i in wanted if i in self.videos
            ]})
        if resource == "search":
            if self.search_fails:
                return web.json_response({"error": {"message": "quota"}}, status=403)
            read = lambda i: {"id": {"videoId": i}}
        else:
            newest_first = [i for i in newest_first if i not in self.hidden_from_playlist]
            read = lambda i: {"contentDetails": {"videoId": i}}
        start = int(request.query.get("pageToken", 0))
        body = {"items": [read(i) for i in newest_first[start:start + 50]]}
        if start + 50 < len(newest_first):
            body["nextPageToken"] = str(start + 50)
        return web.json_response(body)


def not_found():
    return discord.NotFound(SimpleNamespace(status=404, reason="gone"), "gone")


class FakeMessage:
    def __init__(self, message_id, content):
        self.id = message_id
        self.content = content
        self.jump_url = f"https://discord.test/{message_id}"
        self.pinned = False

    async def edit(self, content, view):
        self.content = content

    async def pin(self):
        self.pinned = True


class FakeChannel:
    def __init__(self):
        self.sent = []
        self.fail = False
        self.messages = {}

    async def fetch_message(self, message_id):
        if message_id not in self.messages:
            raise not_found()
        return self.messages[message_id]

    async def send(self, text, **_kwargs):
        if self.fail:
            raise RuntimeError("discord is down")
        self.sent.append(text)
        message = FakeMessage(len(self.sent), text)
        self.messages[message.id] = message
        return message


class AnnouncerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.google = await self.enterAsyncContext(FakeGoogle())
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.channel = FakeChannel()
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.announcer = self.new_announcer()
        self.announcer.store.set(client_id=CLIENT_ID, client_secret="secret")

    def new_announcer(self):
        self.admin = FakeChannel()
        self.views = []
        bot = SimpleNamespace(
            get_channel=lambda _id: self.channel,
            get_user=lambda user_id: self.admin if user_id == 7 else None,
            add_view=self.views.append,
        )
        return yc.Announcer(bot, self.conn)

    async def connect(self):
        return await self.announcer.connect("code", "verifier", 42)

    async def tick(self):
        """Run one check and return what it posted."""
        self.channel.sent.clear()
        await self.announcer.tick()
        return [text.rsplit("/", 1)[-1] for text in self.channel.sent]

    async def test_unlisted_and_public_uploads_are_posted_once_oldest_first(self):
        self.google.add("old")
        message = await self.connect()
        self.assertIn("1 videos already there, 1 of them unlisted", message)
        self.assertEqual(await self.tick(), [])
        self.google.add("new1", "unlisted", title="Triple *kill*")
        self.google.add("new2", "public")
        self.assertEqual(await self.tick(), ["new1", "new2"])
        self.assertIn(r"Triple \*kill\*", self.channel.sent[0])
        self.assertIn("https://youtu.be/new1", self.channel.sent[0])
        self.assertEqual(await self.tick(), [])

    async def test_private_and_processing_videos_wait(self):
        self.google.add("draft_before", "private")
        await self.connect()
        self.google.add("draft_after", "private")
        self.google.add("busy", "unlisted", "uploaded")
        self.google.add("broken", "unlisted", "failed")
        self.assertEqual(await self.tick(), [])
        self.google.videos["draft_before"][1] = "unlisted"
        self.google.videos["draft_after"][1] = "public"
        self.google.videos["busy"][2] = "processed"
        self.assertEqual(await self.tick(), ["draft_before", "draft_after", "busy"])

    async def test_old_videos_past_the_first_page_are_never_announced(self):
        for number in range(120):
            self.google.add(f"old{number}")
        await self.connect()
        for number in range(60, 120):
            del self.google.videos[f"old{number}"]
        self.assertEqual(await self.tick(), [])

    async def test_restart_keeps_the_connection_and_history(self):
        await self.connect()
        self.google.add("a")
        self.assertEqual(await self.tick(), ["a"])
        self.announcer = self.new_announcer()
        self.google.add("b")
        self.assertEqual(await self.tick(), ["b"])
        self.assertEqual(self.google.token_forms[-1]["grant_type"], "refresh_token")

    async def test_search_backstop_finds_videos_missing_from_the_playlist(self):
        await self.connect()
        self.google.add("hidden")
        self.google.hidden_from_playlist.add("hidden")
        self.assertEqual(await self.tick(), ["hidden"])

    async def test_search_failure_does_not_stop_posting(self):
        await self.connect()
        self.google.search_fails = True
        self.google.add("a")
        self.assertEqual(await self.tick(), ["a"])

    async def test_failed_discord_post_is_retried(self):
        await self.connect()
        self.google.add("a")
        self.channel.fail = True
        self.assertEqual(await self.tick(), [])
        self.assertTrue(self.announcer.last_error)
        self.channel.fail = False
        self.assertEqual(await self.tick(), ["a"])
        self.assertIsNone(self.announcer.last_error)

    async def test_expired_sign_in_warns_once_and_catches_up_after_reconnecting(self):
        await self.connect()
        self.announcer = self.new_announcer()
        self.google.token_error = "invalid_grant"
        await self.tick()
        self.assertEqual(len(self.channel.sent), 1)
        self.assertIn("!youtube_connect", self.channel.sent[0])
        await self.tick()
        self.assertEqual(self.channel.sent, [])
        self.google.token_error = None
        self.google.add("missed")
        await self.connect()
        self.assertEqual(await self.tick(), ["missed"])

    async def test_failed_reconnect_keeps_the_working_connection(self):
        await self.connect()
        self.google.token_error = "invalid_grant"
        with self.assertRaises(yc.SignInExpired):
            await self.connect()
        self.google.add("a")
        self.assertEqual(await self.tick(), ["a"])

    async def test_revoked_access_token_is_refreshed(self):
        await self.connect()
        self.announcer.youtube._access_token = "stale"
        self.google.add("a")
        self.assertEqual(await self.tick(), ["a"])

    async def test_different_youtube_channel_starts_fresh(self):
        await self.connect()
        self.google.channel_id = "UC2"
        self.google.add("their_old_video")
        await self.connect()
        self.assertEqual(await self.tick(), [])

    async def test_welcome_is_posted_pinned_and_updated_in_place(self):
        await self.connect()
        first = await self.announcer.post_welcome(7)
        self.assertIn("https://www.youtube.com/channel/UC1", first.content)
        self.assertTrue(first.pinned)
        self.assertIs(await self.announcer.post_welcome(7), first)
        self.assertEqual(len(self.channel.sent), 1)
        self.channel.messages.clear()
        await self.announcer.post_welcome(7)
        self.assertEqual(len(self.channel.sent), 2)

    async def submit_email(self, email):
        replies = []

        async def reply(text=None, **kwargs):
            if text:
                self.assertTrue(kwargs["ephemeral"])
                replies.append(text)

        interaction = SimpleNamespace(
            user=SimpleNamespace(display_name="Sam", mention="<@9>"),
            response=SimpleNamespace(send_message=reply, defer=reply),
            followup=SimpleNamespace(send=reply),
        )
        modal = yc.EditorRequestModal(self.announcer)
        modal.email._value = email
        await modal.on_submit(interaction)
        return replies

    async def test_editor_email_goes_only_to_the_admin(self):
        await self.connect()
        await self.announcer.post_welcome(7)
        self.channel.sent.clear()
        self.assertIn("✅", (await self.submit_email(" sam@example.com "))[0])
        self.assertIn("sam@example.com", self.admin.sent[0])
        self.assertIn("studio.youtube.com/channel/UC1", self.admin.sent[0])
        self.assertEqual(self.channel.sent, [])
        self.assertNotIn("sam@example.com", "\n".join(self.conn.iterdump()))

    async def test_bad_email_is_refused(self):
        await self.connect()
        await self.announcer.post_welcome(7)
        self.assertIn("doesn't look like", (await self.submit_email("sam at example"))[0])
        self.assertEqual(self.admin.sent, [])

    async def test_loop_starts_and_views_build_within_discord_limits(self):
        self.announcer.start()
        self.announcer.start()
        self.assertTrue(self.announcer.loop.is_running())
        self.assertTrue(self.views[0].is_persistent())
        self.announcer.loop.cancel()
        view = yc.SignInView(self.announcer, 42)
        url = next(item.url for item in view.children if item.url)
        self.assertLessEqual(len(url), 512)
        yc.ConnectView(self.announcer, 1, 42)
        for modal in (
            yc.KeysModal(self.announcer, 42),
            yc.AddressModal(self.announcer, 42, "state", "verifier"),
            yc.EditorRequestModal(self.announcer),
        ):
            for item in modal.to_dict()["components"]:
                self.assertLessEqual(len(item["components"][0]["label"]), 45)


class SignInTests(unittest.TestCase):
    def test_sign_in_link_is_read_only_and_lasting(self):
        url, state, verifier = yc.new_sign_in(CLIENT_ID)
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["scope"], [yc.SCOPE])
        self.assertEqual(query["access_type"], ["offline"])
        self.assertEqual(query["state"], [state])
        self.assertNotIn(verifier, url)

    def test_code_is_read_from_the_pasted_address(self):
        for prefix in ("http://127.0.0.1:53682/", "127.0.0.1:53682/", " 127.0.0.1:53682"):
            address = f"{prefix}?state=abc&code=4%2F0Xy&scope=youtube "
            self.assertEqual(yc.code_from_address(address, "abc"), "4/0Xy")

    def test_wrong_addresses_are_explained(self):
        for address in (
            "hello",
            "http://127.0.0.1:53682/?state=old&code=x",
            "http://127.0.0.1:53682/?state=abc&error=access_denied",
        ):
            with self.assertRaises(ValueError):
                yc.code_from_address(address, "abc")


class FakeGuild:
    def __init__(self, names, allowed=True):
        self.text_channels = [SimpleNamespace(name=n) for n in names]
        self.allowed = allowed
        self.created = []

    async def create_text_channel(self, name, topic):
        self.created.append(name)
        return SimpleNamespace(name=name)


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_clips_channel_is_created_only_when_missing(self):
        guild = FakeGuild(["general"])
        self.assertEqual((await yc.find_or_create_channel(guild)).name, "clips")
        self.assertEqual(guild.created, ["clips"])
        guild = FakeGuild(["general", "clips"])
        self.assertIs(await yc.find_or_create_channel(guild), guild.text_channels[1])
        self.assertEqual(guild.created, [])

    async def test_only_administrators_can_connect(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        yc.setup(bot, conn)
        sent = []

        async def send(text, **_kwargs):
            sent.append(text)

        ctx = SimpleNamespace(
            guild=FakeGuild([]),
            author=SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False)),
            send=send,
        )
        await bot.get_command("youtube_connect").callback(ctx)
        self.assertIn("Only a server administrator", sent[0])
        self.assertEqual(ctx.guild.created, [])


if __name__ == "__main__":
    unittest.main()
