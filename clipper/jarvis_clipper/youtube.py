"""Upload videos to the league's YouTube channel as unlisted, and add them to one unlisted playlist."""

import json
import logging
import time

import requests

from .config import ROOT

log = logging.getLogger(__name__)

TOKEN_PATH = ROOT / "youtube_token.json"
PLAYLIST_NAME = "Jarvis Clips"
_SCOPES = ["https://www.googleapis.com/auth/youtube"]
_API = "https://www.googleapis.com/youtube/v3/"
_UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
_LONGEST_UNVERIFIED = 15 * 60
_TRIES = 6


class YouTubeError(Exception):
    pass


class ConnectionProblem(YouTubeError):
    pass


def is_linked():
    return TOKEN_PATH.exists()


def link():
    """Ask the user to sign in, then find or create the playlist. Returns (channel name, playlist link)."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    files = sorted(ROOT.glob("client_secret*.json"))
    if not files:
        raise YouTubeError(f"Put the client_secret file from Google in {ROOT}, then run this again. See SETUP.md, part 3.")
    credentials = InstalledAppFlow.from_client_secrets_file(files[-1], _SCOPES).run_local_server(port=0)
    client = Client(credentials, None)
    channels = client.call("GET", "channels", part="snippet", mine="true").get("items")
    if not channels:
        raise YouTubeError("That Google account has no YouTube channel yet. Create one, then run this again.")
    playlist = client.find_or_create_playlist()
    TOKEN_PATH.write_text(json.dumps({"credentials": json.loads(credentials.to_json()), "playlist": playlist}))
    return channels[0]["snippet"]["title"], playlist_url(playlist)


def load():
    from google.oauth2.credentials import Credentials

    data = json.loads(TOKEN_PATH.read_text())
    return Client(Credentials.from_authorized_user_info(data["credentials"], _SCOPES), data["playlist"])


def playlist_url(playlist):
    return f"https://www.youtube.com/playlist?list={playlist}"


class Client:
    def __init__(self, credentials, playlist):
        from google.auth.transport.requests import AuthorizedSession

        self._session = AuthorizedSession(credentials)
        self._playlist = playlist

    def _send(self, method, url, **options):
        from google.auth.exceptions import GoogleAuthError, RefreshError

        try:
            response = self._session.request(method, url, **options)
        except RefreshError as error:
            raise YouTubeError("YouTube sign-in has expired. Run youtube.bat again.") from error
        except (GoogleAuthError, requests.RequestException) as error:
            raise ConnectionProblem(f"No connection to YouTube ({type(error).__name__}).") from error
        if response.status_code >= 500:
            raise ConnectionProblem(f"YouTube is having trouble (error {response.status_code}).")
        if not response.ok:
            try:
                reason = response.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                reason = f"error {response.status_code}"
            raise YouTubeError(f"YouTube refused: {reason}")
        return response

    def call(self, method, resource, body=None, **params):
        return self._send(method, _API + resource, params=params, json=body, timeout=30).json()

    def find_or_create_playlist(self):
        page = {}
        while True:
            found = self.call("GET", "playlists", part="snippet", mine="true", maxResults=50, **page)
            for item in found.get("items", []):
                if item["snippet"]["title"] == PLAYLIST_NAME:
                    return item["id"]
            if "nextPageToken" not in found:
                break
            page = {"pageToken": found["nextPageToken"]}
        body = {"snippet": {"title": PLAYLIST_NAME}, "status": {"privacyStatus": "unlisted"}}
        return self.call("POST", "playlists", body, part="snippet,status")["id"]

    def upload(self, path, title):
        """Upload a video and return its link."""
        body = {
            "snippet": {"title": title, "categoryId": "20"},  # 20 is Gaming.
            # YouTube makes uploads public unless told otherwise.
            "status": {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False},
        }
        video = self._send_file(path, body)
        link = f"https://youtu.be/{video['id']}"
        privacy = video["status"]["privacyStatus"]
        if privacy != "unlisted":
            raise YouTubeError(f"YouTube made {link} {privacy}, not unlisted. Change it in YouTube Studio.")
        try:
            self.call(
                "POST", "playlistItems", part="snippet",
                body={"snippet": {"playlistId": self._playlist,
                                  "resourceId": {"kind": "youtube#video", "videoId": video["id"]}}},
            )
        except YouTubeError as error:
            log.warning("The video is up but could not be added to the playlist. %s", error)
        return link

    def check_length(self, seconds):
        """YouTube rejects videos over 15 minutes until the channel's phone number is confirmed."""
        if seconds < _LONGEST_UNVERIFIED:
            return
        channel = self.call("GET", "channels", part="status", mine="true")["items"][0]
        if channel["status"].get("longUploadsStatus") != "allowed":
            raise YouTubeError(
                "This video is over 15 minutes, which YouTube only allows once the channel has confirmed a phone number. "
                "Signed in as the league account, do that at https://www.youtube.com/verify and then run this again."
            )

    def _send_file(self, path, body):
        """Upload in one go, and carry on from the same place if the connection drops."""
        size = path.stat().st_size
        started = self._send(
            "POST", _UPLOAD, params={"uploadType": "resumable", "part": "snippet,status"}, json=body, timeout=30,
            headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
        )
        address = started.headers["Location"]
        for attempt in range(_TRIES):
            try:
                sent = 0
                if attempt:
                    reply = self._send("PUT", address, timeout=30, allow_redirects=False,
                                       headers={"Content-Length": "0", "Content-Range": f"bytes */{size}"})
                    if reply.status_code != 308:
                        return reply.json()
                    # YouTube answers with the bytes it has, such as "bytes=0-524287", or nothing if it has none.
                    sent = int(reply.headers.get("Range", "bytes=0--1").split("-", 1)[1]) + 1
                with open(path, "rb") as handle:
                    handle.seek(sent)
                    return self._send(
                        "PUT", address, data=handle, timeout=(30, 600), allow_redirects=False,
                        headers={"Content-Type": "video/mp4", "Content-Length": str(size - sent),
                                 "Content-Range": f"bytes {sent}-{size - 1}/{size}"},
                    ).json()
            except ConnectionProblem as error:
                if attempt == _TRIES - 1:
                    raise
                log.warning("%s Carrying on in a moment.", error)
                time.sleep(5 * 2**attempt)
