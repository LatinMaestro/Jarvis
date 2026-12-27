"""Post to the clips channel through a webhook. No bot account is involved."""

import json
import re
import time

import requests


class DiscordError(Exception):
    pass


class TooLarge(DiscordError):
    pass


def post(webhook_url, text, file=None):
    """Post a message and return its id."""
    return _send("POST", webhook_url, text, file)


def edit(webhook_url, message_id, text, file=None):
    """Change a message posted earlier, and add a file to it if there is one."""
    _send("PATCH", f"{webhook_url}/messages/{message_id}", text, file)


def _send(method, url, text, file):
    url = re.sub(r"/api/(v\d+/)?webhooks/", "/api/v10/webhooks/", url)
    payload = {"content": text, "allowed_mentions": {"parse": []}}
    if method == "POST":
        payload["username"] = "Jarvis Clips"
    for attempt in range(4):
        try:
            if file:
                kind = "audio/mpeg" if file.suffix == ".mp3" else "video/mp4"
                with open(file, "rb") as handle:
                    response = requests.request(
                        method, url, params={"wait": "true"}, data={"payload_json": json.dumps(payload)},
                        files={"files[0]": (file.name, handle, kind)}, timeout=300,
                    )
            else:
                response = requests.request(method, url, params={"wait": "true"}, json=payload, timeout=30)
        except requests.RequestException as error:
            # The error text can contain the webhook link, which is a secret.
            problem = f"no connection ({type(error).__name__})"
        else:
            if response.ok:
                return response.json()["id"]
            if response.status_code == 413:
                raise TooLarge("Discord says the clip is too large.")
            if response.status_code in (401, 403, 404):
                raise DiscordError("Discord rejected the webhook. Make a new one and run setup.bat again.")
            problem = f"error {response.status_code}"
            if response.status_code == 429:
                time.sleep(min(float(response.headers.get("Retry-After", 5)), 60))
                continue
            if response.status_code < 500:
                break
        if attempt < 3:
            time.sleep(2 ** attempt)
    raise DiscordError(f"Could not post to Discord: {problem}.")
