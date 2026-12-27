"""Commands: setup, youtube, run, check, test-clip, post-commands."""

import argparse
import logging
import logging.handlers
import queue
import sys
import threading
import time
from pathlib import Path

from . import config as settings
from . import discord_post, obs, video, youtube
from .config import ConfigError

log = logging.getLogger("jarvis_clipper")
COMMANDS_FILE = settings.ROOT / "COMMANDS.md"
EXPECTED = (ConfigError, obs.ObsError, video.VideoError, discord_post.DiscordError,
            youtube.YouTubeError)
# How long after the last word the clip ends, and the spare recording kept for slow recognition.
TAIL_SECONDS = 0.5
SPARE_SECONDS = 30


class Clipper:
    """Takes clip requests, saves each clip straight away, and publishes them one at a time."""

    def __init__(self, config, client, channel=None):
        self._config = config
        self._obs = client
        self._youtube = channel
        self._requests = queue.Queue()
        self._saved = queue.Queue()
        self._last_spoken = float("-inf")
        self._lock = threading.Lock()

    def request(self, seconds, spoken_at):
        """Accept a request unless one was accepted moments ago, as several people often ask for the same clip."""
        with self._lock:
            if abs(spoken_at - self._last_spoken) < self._config.cooldown_seconds:
                return False
            self._last_spoken = spoken_at
        beep()
        self._requests.put((seconds, spoken_at))
        return True

    def start(self):
        # Publishing is separate, because a slow upload must not delay saving the next clip:
        # OBS only remembers the last couple of minutes.
        threading.Thread(target=self._work, args=(self._requests, self._save_next), daemon=True).start()
        threading.Thread(target=self._work, args=(self._saved, self.publish), daemon=True).start()

    @staticmethod
    def _work(jobs, do):
        while True:
            job = jobs.get()
            try:
                do(*job)
            except EXPECTED as error:
                log.error("Clip problem: %s", error)
            except Exception:
                log.exception("Clip problem")

    def _save_next(self, seconds, spoken_at):
        self._saved.put(self.save(seconds, spoken_at))

    def save(self, seconds, spoken_at):
        """Save the clip in full quality. Returns (path, length)."""
        time.sleep(max(0.0, spoken_at + TAIL_SECONDS - time.monotonic()))
        self._obs.ensure_recording()
        lag = time.monotonic() - spoken_at - TAIL_SECONDS
        replay = Path(self._obs.save_replay())
        start, length = video.cut_window(video.duration(replay), seconds, lag)
        folder = Path(self._config.clips_folder)
        folder.mkdir(parents=True, exist_ok=True)
        clip = folder / time.strftime("Rivals %Y-%m-%d %H-%M-%S.mp4")
        video.full_quality(replay, start, length, clip)
        replay.unlink()  # OBS wrote this file for us a moment ago, and the clip is now saved.
        return clip, length

    def publish(self, clip, length):
        text = f"🎬 Last {round(length)} seconds · <t:{int(time.time())}:f>"
        message = None
        try:
            message = self._post(clip, length, text)
            log.info("Posted to Discord.")
        except EXPECTED as error:
            # Still worth uploading to YouTube.
            log.error("%s The clip is saved at %s", error, clip)
        if self._youtube:
            link = self._youtube.upload(clip, clip.stem)
            log.info("Uploaded to YouTube: %s", link)
            # The angle brackets stop Discord showing a second player under the clip.
            if message:
                discord_post.edit(self._config.webhook_url, message, f"{text}\nFull quality: <{link}>")
            else:
                discord_post.post(self._config.webhook_url, f"{text}\n{link}")
                message = True
        if message and not self._config.keep_full_quality:
            clip.unlink()

    def _post(self, clip, length, text):
        # A full-quality cut can only begin on certain frames, so it may start early. Its end is exact.
        start = max(0.0, video.duration(clip) - length)
        limit = self._config.upload_limit_mb
        small = clip.with_name(f"{clip.stem} (Discord).mp4")
        try:
            video.for_discord(clip, start, length, small, limit)
            try:
                return discord_post.post(self._config.webhook_url, text, small)
            except discord_post.TooLarge:
                log.warning("Discord's limit is lower than upload_limit_mb. Trying again at half the size.")
                video.for_discord(clip, start, length, small, limit / 2)
                return discord_post.post(self._config.webhook_url, text, small)
        finally:
            small.unlink(missing_ok=True)


def beep():
    if sys.platform == "win32":
        import winsound

        threading.Thread(target=winsound.Beep, args=(880, 150), daemon=True).start()


def connect():
    client = obs.Obs(*settings.obs_connection())
    client.connect()
    return client


def cmd_setup():
    from . import speech

    try:
        config = settings.load()
        print("Found your existing settings and kept them. To change them, edit config.toml.")
    except ConfigError:
        print("Paste the webhook link for your clips channel, then press Enter.")
        print("(Discord: clips channel > Edit Channel > Integrations > Webhooks > New Webhook > Copy Webhook URL)")
        config = settings.Config(webhook_url=input("> ").strip())
        settings.check_webhook(config.webhook_url)
        settings.save(config)
    speech.download_models(config.speech_model)
    client = connect()
    print("Setting up OBS. Your existing OBS profiles and scenes are not changed.")
    Path(config.clips_folder).mkdir(parents=True, exist_ok=True)
    obs.set_up(client, config.max_seconds + SPARE_SECONDS, video.best_encoder()[1], config.clips_folder)
    client.ensure_recording()
    print("\nDone. In OBS you should see your game, and the Rivals sound, Discord call and mic bars moving.")
    print("If Rivals or Discord was closed just now, open both and run setup.bat again.")
    print("Then run start.bat.")


def cmd_youtube():
    print("Your browser will open. Sign in with the league's Google account and allow access.")
    name, playlist = youtube.link()
    print(f"\nLinked to the YouTube channel: {name}")
    print(f"Playlist to pin in the clips channel: {playlist}")
    print("New clips will be uploaded as unlisted. Restart the clipper if it is running.")


def load_youtube():
    return youtube.load() if youtube.is_linked() else None


def cmd_check():
    from . import speech

    config = settings.load()
    ready = True
    checks = [
        ("OBS is recording", lambda: connect().ensure_recording()),
        ("Video encoder", lambda: video.best_encoder()[0]),
        ("Speech recognition", lambda: (speech.Detector(), speech.Recogniser(config.speech_model)) and None),
    ]
    for name, check in checks:
        try:
            print(f"OK       {name}: {check() or 'ready'}")
        except Exception as error:
            ready = False
            print(f"PROBLEM  {name}: {error}")
    if speech.discord_pid() is None:
        ready = False
        print("PROBLEM  Discord: the desktop app is not running")
    else:
        print("OK       Discord: running")
    return 0 if ready else 1


def cmd_test_clip():
    config = settings.load()
    client = connect()
    client.ensure_recording()
    print("Recording 15 seconds, then posting them to the clips channel.")
    time.sleep(15)
    clipper = Clipper(config, client, load_youtube())
    clipper.publish(*clipper.save(10, time.monotonic()))


def cmd_post_commands():
    config = settings.load()
    discord_post.post(config.webhook_url, COMMANDS_FILE.read_text(encoding="utf-8"))
    print("Posted the commands to the clips channel.")


def cmd_run():
    from . import speech

    config = settings.load()
    client = connect()
    client.ensure_recording()
    channel = load_youtube()
    clipper = Clipper(config, client, channel)
    clipper.start()

    lower_priority()
    print("Loading speech recognition...")
    recogniser = speech.Recogniser(config.speech_model)
    detector = speech.Detector()
    jobs = queue.Queue()
    threading.Thread(
        target=speech.handle_requests, args=(recogniser, jobs, config, clipper.request), daemon=True
    ).start()

    call_listener = speech.Listener("call", detector, config.sensitivity_threshold, jobs)
    call_listener.start()
    call = speech.DiscordCall(call_listener)
    if config.listen_to_my_mic:
        mic_listener = speech.Listener("mic", detector, config.sensitivity_threshold, jobs)
        mic_listener.start()
        try:
            mic = speech.open_mic(mic_listener)  # noqa: F841 - keeps the mic open
        except Exception as error:
            log.warning("Cannot open your mic, so only the others can ask for clips: %s", error)

    print(f"YouTube uploads: {'on' if channel else 'off (run youtube.bat to link the channel)'}")
    print('\nReady. Anyone in the call can say "Jarvis, clip that".')
    print("Press Enter here to clip the last 30 seconds yourself. Close this window to stop.\n")
    threading.Thread(target=clip_on_enter, args=(clipper, config), daemon=True).start()
    problems = {}
    while True:
        for name, check in (("Discord", lambda: call.check() or "Discord is not running"),
                            ("OBS", client.ensure_recording)):
            try:
                result = check()
                problem = result if isinstance(result, str) else None
            except Exception as error:
                problem = str(error)
            if problem and problems.get(name) != problem:
                log.warning("%s: %s I will keep trying.", name, problem.rstrip(".") + ".")
            elif not problem and problems.get(name):
                log.info("%s is working again.", name)
            problems[name] = problem
        time.sleep(10)


def clip_on_enter(clipper, config):
    for _ in sys.stdin:
        clipper.request(config.default_seconds, time.monotonic())


def lower_priority():
    if sys.platform == "win32":
        import psutil

        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)


def main():
    commands = {
        "setup": cmd_setup, "youtube": cmd_youtube, "run": cmd_run, "check": cmd_check,
        "test-clip": cmd_test_clip, "post-commands": cmd_post_commands,
    }
    parser = argparse.ArgumentParser(prog="jarvis_clipper")
    parser.add_argument("command", choices=commands)
    args = parser.parse_args()

    # What people say is never logged, only the requests that were recognised.
    log_file = logging.handlers.RotatingFileHandler(
        settings.ROOT / "clipper.log", maxBytes=500_000, backupCount=1, encoding="utf-8"
    )
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(), log_file],
    )
    logging.getLogger("proctap").setLevel(logging.WARNING)
    try:
        return commands[args.command]() or 0
    except EXPECTED as error:
        print(f"\n{error}")
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
