"""Settings, read from config.toml beside this folder. That file holds the webhook link, so it is never committed."""

import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.toml"
MODELS_DIR = ROOT / "models"


class ConfigError(Exception):
    """A problem the user can fix. The message says how."""


@dataclass
class Config:
    webhook_url: str = ""
    default_seconds: int = 30
    max_seconds: int = 180
    # Free servers allow 20 MB a file. Raise this if the server is boosted.
    upload_limit_mb: float = 20
    # Works out the clip length. "small.en" is more accurate, "base.en" is lighter.
    speech_model: str = "small.en"
    # How sure it must be that someone said "Jarvis, clip", from 0 to 1. Higher means fewer false clips but more misses.
    sensitivity_threshold: float = 0.5
    # After a request is accepted, further requests within this time count as the same moment.
    cooldown_seconds: float = 30
    clips_folder: str = str(Path.home() / "Videos" / "Jarvis Clips")
    # Post each clip in the clips channel as soon as it is made.
    post_clips_to_discord: bool = True
    # Post "Heard you" in the clips channel as soon as a request is caught.
    confirm_in_discord: bool = True
    # Have OBS record the whole session as well, and use that to rescue any clip that could not be saved live.
    record_whole_session: bool = True
    listen_to_my_mic: bool = True
    # Keep the few seconds of voice around each request on this PC, to improve the detector later.
    save_request_voices: bool = True


def load(path=CONFIG_PATH):
    if not path.exists():
        raise ConfigError("Not set up yet. Run setup.bat first.")
    try:
        # Notepad can save with a byte order mark, which TOML does not allow.
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"config.toml has a typo: {error}") from error
    known = {field.name for field in fields(Config)}
    config = Config(**{key: value for key, value in data.items() if key in known})
    check_webhook(config.webhook_url)
    if config.speech_model not in ("small.en", "base.en"):
        raise ConfigError('speech_model in config.toml must be "small.en" or "base.en".')
    return config


def save(config, path=CONFIG_PATH):
    # JSON strings, numbers and booleans are also valid TOML.
    lines = [f"{field.name} = {json.dumps(getattr(config, field.name))}" for field in fields(Config)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def check_webhook(url):
    if not re.fullmatch(r"https://(\w+\.)?discord(app)?\.com/api/(v\d+/)?webhooks/\d+/[\w-]+", url):
        raise ConfigError("That is not a Discord webhook link. Copy it again from the clips channel's settings.")


def obs_connection():
    """Read OBS's own WebSocket settings, so the password never has to be typed in."""
    if sys.platform == "win32":
        base = Path(os.environ["APPDATA"])
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    path = base / "obs-studio" / "plugin_config" / "obs-websocket" / "config.json"
    if not path.exists():
        raise ConfigError("OBS settings not found. Install or update OBS (version 31 or newer), open it once, then try again.")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not data.get("server_enabled"):
        raise ConfigError(
            "Turn on OBS remote control: in OBS open Tools > WebSocket Server Settings, "
            'tick "Enable WebSocket server" and press OK.'
        )
    password = data.get("server_password", "") if data.get("auth_required", True) else ""
    return data.get("server_port", 4455), password
