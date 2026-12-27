"""Upload clips to the league's YouTube channel as unlisted videos and add them to one unlisted playlist."""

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
        for attempt in range(3):
            try:
                video = self._upload_once(path, body)
                break
            except ConnectionProblem:
                if attempt == 2:
                    raise
                time.sleep(10 * (attempt + 1))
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

    def _upload_once(self, path, body):
        size = path.stat().st_size
        started = self._send(
            "POST", _UPLOAD, params={"uploadType": "resumable", "part": "snippet,status"}, json=body, timeout=30,
            headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
        )
        with open(path, "rb") as handle:
            return self._send(
                "PUT", started.headers["Location"], data=handle, timeout=(30, 600),
                headers={"Content-Type": "video/mp4", "Content-Length": str(size)},
            ).json()
