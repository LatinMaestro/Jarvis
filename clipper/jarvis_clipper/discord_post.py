"""Post to the clips channel through a webhook. No bot account is involved."""

import json
import time

import requests


class DiscordError(Exception):
    pass


class TooLarge(DiscordError):
    pass


def post(webhook_url, text, file=None):
    """Post a message and return its id."""
    payload = {"content": text, "username": "Jarvis Clips", "allowed_mentions": {"parse": []}}
    for attempt in range(4):
        try:
            if file:
                with open(file, "rb") as handle:
                    response = requests.post(
                        webhook_url, params={"wait": "true"}, data={"payload_json": json.dumps(payload)},
                        files={"files[0]": (file.name, handle, "video/mp4")}, timeout=300,
                    )
            else:
                response = requests.post(webhook_url, params={"wait": "true"}, json=payload, timeout=30)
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


def edit(webhook_url, message_id, text):
    try:
        response = requests.patch(f"{webhook_url}/messages/{message_id}", json={"content": text}, timeout=30)
    except requests.RequestException as error:
        raise DiscordError(f"Could not add the YouTube link: no connection ({type(error).__name__}).") from None
    if not response.ok:
        raise DiscordError(f"Could not add the YouTube link: error {response.status_code}.")
