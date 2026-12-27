"""Commands: setup, youtube, run, night, check, test-clip, post-commands."""

import argparse
import logging
import logging.handlers
import queue
import shutil
import sys
import threading
import time
from pathlib import Path

from . import config as settings
from . import call, discord_post, night, obs, video, youtube
from .config import ConfigError
from .phrases import describe

log = logging.getLogger("jarvis_clipper")
COMMANDS_FILE = settings.ROOT / "COMMANDS.md"
EXPECTED = (ConfigError, obs.ObsError, video.VideoError, discord_post.DiscordError,
            youtube.YouTubeError)
# How long after the last word the clip ends, and the spare recording kept for slow recognition.
TAIL_SECONDS = 0.5
SPARE_SECONDS = 30
LOW_DISK_GB = 100
SAME_MOMENT_SECONDS = 5
KEPT_BACK = {
    call.NO: "You are not in a Discord call, so this clip stays in the night's folder.",
    call.MAYBE: "Not sure whether you are in a Discord call, so this clip stays in the night's folder.",
}
CALL_STATUS = {
    call.YES: "You are in a Discord call. Clips go to the clips channel.",
    call.NO: "You are not in a Discord call. Clips stay in the night's folder.",
}


class Request:
    """One accepted request, and the message about it in the clips channel."""

    def __init__(self, seconds, spoken_at, audio, share=True):
        self.seconds = seconds
        self.spoken_at = spoken_at
        self.audio = audio
        self.share = share  # False keeps it off Discord, for when the user is playing alone.
        self.can_rescue = False
        self.message = None
        self.answered = threading.Event()  # Set once we know whether the message was posted.

    def __str__(self):
        return ("the voices from " if self.audio else "") + f"the last {describe(self.seconds)}"


class Clipper:
    """Takes clip requests, confirms them, saves each clip straight away, and posts them one at a time."""

    def __init__(self, config, client, was_in_call=lambda spoken_at, source: call.YES):
        self._config = config
        self._was_in_call = was_in_call
        self._obs = client
        self._notices = queue.Queue()
        self._requests = queue.Queue()
        self._saved = queue.Queue()
        self._last = {}  # The last request accepted, for video and for audio.
        self._repeat_noted = None
        self._lock = threading.Lock()

    def request(self, seconds, spoken_at, audio=False, source="mic"):
        """Accept a request unless one was accepted moments ago, as several people often ask for the same clip.

        A longer clip is still accepted, such as "the last 2 minutes" straight after "clip that".
        """
        in_call = self._was_in_call(spoken_at, source)
        share = in_call == call.YES
        with self._lock:
            last = self._last.get(audio)
            if last and abs(spoken_at - last.spoken_at) < self._config.cooldown_seconds and seconds <= last.seconds:
                # People asking at the same moment do not each need an answer.
                if share and spoken_at - last.spoken_at > SAME_MOMENT_SECONDS and self._repeat_noted is not last:
                    self._repeat_noted = last
                    self._notices.put((None, "👍 Already got that one."))
                return False
            request = self._last[audio] = Request(seconds, spoken_at, audio, share)
        beep()
        self._requests.put((request,))
        if not share:
            log.info(KEPT_BACK[in_call])
            return True
        self._notices.put((request, f"👂 Heard you. Clipping {request}..."))
        return True

    def start(self):
        # Each step has its own thread, because a slow connection must not delay saving the next clip:
        # OBS only remembers the last few minutes.
        for jobs, do in ((self._notices, self._notify), (self._requests, self._save_next), (self._saved, self.publish)):
            threading.Thread(target=self._work, args=(jobs, do), daemon=True).start()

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

    def _notify(self, request, text):
        try:
            if self._config.confirm_in_discord:
                message = discord_post.post(self._config.webhook_url, text)
                if request:
                    request.message = message
        finally:
            if request:
                request.answered.set()

    def _save_next(self, request):
        try:
            clip, length = self.save(request)
        except Exception:
            self._tell(request, "⚠️ That one could not be saved live. " + (
                "It will be cut from the full recording at the end of the night." if request.can_rescue
                else "Please ask again."))
            raise
        self._saved.put((request, clip, length))

    def save(self, request):
        """Save the clip in full quality. Returns (path, length)."""
        end_at = request.spoken_at + TAIL_SECONDS
        time.sleep(max(0.0, end_at - time.monotonic()))

        def lag():
            return time.monotonic() - end_at

        end = time.time() - lag()
        folder = night.folder_for(self._config.clips_folder, end)
        folder.mkdir(parents=True, exist_ok=True)
        clip = folder / night.clip_name(end, request.audio)
        if request.share:
            night.note_shared(clip)
        position = self._obs.recording_position()
        if position:
            night.note_request(clip, request.seconds, position[0], position[1] - lag())
            request.can_rescue = True
        self._obs.ensure_replay()
        late = lag()
        replay = Path(self._obs.save_replay())
        start, length = video.cut_window(video.duration(replay), request.seconds, late)
        night.save_clip(replay, start, length, clip)
        night.note_saved(clip)
        replay.unlink()  # OBS wrote this file for us a moment ago, and the clip is now saved.
        return clip, length

    def publish(self, request, clip, length):
        log.info("Saved %s", clip)
        if not request.share:
            return
        when = f"<t:{int(time.time())}:f>"
        if not self._config.post_clips_to_discord:
            self._tell(request, f"✅ Saved {request} · {when}")
            return
        title = f"{'🎙️ Voices from the last' if request.audio else '🎬 Last'} {describe(round(length))} · {when}"
        try:
            self._post(request, clip, length, title)
        except EXPECTED as error:
            log.error("%s The clip is saved at %s", error, clip)
            self._tell(request, f"✅ Saved {request}, but it could not be posted here · {when}")
        else:
            log.info("Posted to Discord.")

    def _tell(self, request, text):
        """Update the message that confirmed this request."""
        if not request.share:
            return
        request.answered.wait(60)
        if request.message:
            try:
                discord_post.edit(self._config.webhook_url, request.message, text)
            except discord_post.DiscordError as error:
                log.warning("%s", error)

    def _post(self, request, clip, length, text):
        if request.audio:
            self._send_file(request, text, clip)
            return
        # A full-quality cut can only begin on certain frames, so it may start early. Its end is exact.
        start = max(0.0, video.duration(clip) - length)
        limit = self._config.upload_limit_mb
        small = clip.with_name(f"{clip.stem} (Discord).mp4")
        try:
            video.for_discord(clip, start, length, small, limit)
            try:
                self._send_file(request, text, small)
            except discord_post.TooLarge:
                log.warning("Discord's limit is lower than upload_limit_mb. Trying again at half the size.")
                video.for_discord(clip, start, length, small, limit / 2)
                self._send_file(request, text, small)
        finally:
            small.unlink(missing_ok=True)

    def _send_file(self, request, text, file):
        """Add the clip to the message that confirmed the request, or post a new one."""
        request.answered.wait(60)
        if request.message:
            try:
                discord_post.edit(self._config.webhook_url, request.message, text, file)
                return
            except discord_post.TooLarge:
                raise
            except discord_post.DiscordError as error:
                log.warning("%s Posting the clip as a new message.", error)
        discord_post.post(self._config.webhook_url, text, file)


def beep():
    if sys.platform == "win32":
        import winsound

        threading.Thread(target=winsound.Beep, args=(880, 150), daemon=True).start()


def connect():
    client = obs.Obs(*settings.obs_connection())
    client.connect()
    return client


def recordings_folder(config):
    return Path(config.clips_folder) / "Full recordings"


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
    recordings = recordings_folder(config)
    recordings.mkdir(parents=True, exist_ok=True)
    obs.set_up(client, config.max_seconds + SPARE_SECONDS, video.best_encoder()[1], str(recordings))
    client.ensure_replay()
    print("\nDone. In OBS you should see your game, and the Rivals sound, Discord call and mic bars moving.")
    print("If Rivals or Discord was closed just now, open both and run setup.bat again.")
    print("Then run start.bat.")


def cmd_youtube():
    print("Your browser will open. Sign in with the league's Google account and allow access.")
    name, playlist = youtube.link()
    print(f"\nLinked to the YouTube channel: {name}")
    print(f"Playlist to pin in the clips channel: {playlist}")
    print("At the end of a night, run end-of-night.bat to upload that night's clips as one unlisted video.")


def stop_obs():
    """Finish the full recording if OBS is still making one."""
    try:
        client = connect()
        if not client.recording():
            return
    except (ConfigError, obs.ObsError):
        return  # OBS is closed, so nothing is recording.
    input("OBS is still recording. Press Enter to stop it and make the night's video, or close this window.")
    client.stop_full_recording()
    time.sleep(3)


def cmd_night():
    config = settings.load()
    stop_obs()
    folder = night.latest(config.clips_folder)
    if not folder:
        print(f"There are no clips yet in {config.clips_folder}.")
        return
    night.rescue_missing(folder)
    count = len(night.clips_in(folder))
    if not count:
        print(f"There are no clips from the night of {folder.name}.")
        return
    clips = f"{count} clip{'s' if count != 1 else ''}"
    print(f"Night of {folder.name}: {clips}.")
    link = night.uploaded_link(folder)
    if link:
        print(f"This night's video is already on YouTube: {link}")
        return
    path = night.make_video(folder)
    print(f"The video is saved at {path}")
    if not youtube.is_linked():
        print("It was not uploaded, because YouTube is not linked yet. Run youtube.bat, then run this again.")
        return
    channel = youtube.load()
    channel.check_length(video.duration(path))
    print(f"Uploading {path.stat().st_size / 1e6:,.0f} MB to YouTube. Leave this window open until it says Done.")
    link = channel.upload(path, night.title(folder))
    night.remember_link(folder, link)
    print(f"Uploaded: {link}")
    if not night.is_shared(folder):
        print("Done. The link was not posted, because you were not in a Discord call for any of these clips.")
        return
    discord_post.post(config.webhook_url, f"🎬 **{night.title(folder)}**: {clips} in one video\n{link}")
    print("Done. The link is in the clips channel.")


def cmd_check():
    from . import speech

    config = settings.load()
    ready = True
    checks = [
        ("OBS is recording", lambda: connect().ensure_replay()),
        ("Video encoder", lambda: video.best_encoder()[0]),
        ("Speech recognition", lambda: (speech.Detector(), speech.Recogniser(config.speech_model)) and None),
    ]
    for name, check in checks:
        try:
            print(f"OK       {name}: {check() or 'ready'}")
        except Exception as error:
            ready = False
            print(f"PROBLEM  {name}: {error}")
    print("OK       Discord: " + ("running" if speech.discord_pid() else "closed, so clips would stay in the folder"))
    return 0 if ready else 1


def cmd_test_clip():
    config = settings.load()
    client = connect()
    client.ensure_replay()
    print("Recording 15 seconds, then making a 10-second clip.")
    time.sleep(15)
    clipper = Clipper(config, client)
    test = Request(10, time.monotonic(), audio=False)
    test.answered.set()
    clip, length = clipper.save(test)
    clipper.publish(test, clip, length)
    clip.unlink()  # Keep the test out of the night's video.


def cmd_post_commands():
    config = settings.load()
    discord_post.post(config.webhook_url, COMMANDS_FILE.read_text(encoding="utf-8"))
    print("Posted the commands to the clips channel.")


def cmd_run():
    from . import speech

    config = settings.load()
    client = connect()
    client.ensure_replay()
    watch = call.CallWatch()
    watch.start()
    clipper = Clipper(config, client, watch.was_in_call)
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
    discord = speech.DiscordCall(call_listener)
    mic = None
    if config.listen_to_my_mic:
        mic_listener = speech.Listener("mic", detector, config.sensitivity_threshold, jobs)
        mic_listener.start()
        mic = speech.Mic(mic_listener)

    print('\nReady. You, or anyone in the call, can say "Jarvis, clip that".')
    print("Press Enter here to clip the last 30 seconds yourself. Close this window to stop.")
    print("At the end of the night, run end-of-night.bat to join the clips into one YouTube video.\n")
    threading.Thread(target=clip_on_enter, args=(clipper, config), daemon=True).start()
    session = FullRecording(client) if config.record_whole_session else None
    warn_if_disk_is_low(config)
    problems = {}
    status = None
    while True:
        for name, check in (("Your mic", mic.check if mic else None), ("Discord", discord.check),
                            ("OBS", client.ensure_replay), ("Full recording", session.check if session else None)):
            if not check:
                continue
            try:
                result = check()
                problem = result if isinstance(result, str) else None
            except Exception as error:
                problem = str(error)
            if problem and problems.get(name) != problem:
                log.warning("%s: %s", name, problem.rstrip(".") + ".")
            elif not problem and problems.get(name):
                log.info("%s is working again.", name)
            problems[name] = problem
        if watch.now() in CALL_STATUS and watch.now() != status:
            status = watch.now()
            log.info(CALL_STATUS[status])
        time.sleep(10)


class FullRecording:
    """Starts OBS's recording of the whole session, and notices if it stops."""

    def __init__(self, client):
        self._client = client
        self._started = False

    def check(self):
        """Return a problem, or None."""
        try:
            if self._client.recording():
                self._started = True
                return None
        except obs.ObsError:
            self._started = False  # OBS closed or crashed, so start again when it is back.
            return None  # The replay check already reports this.
        if not self._client.replay_active():
            return None  # OBS is not on our profile yet. The replay check reports why.
        if self._started:
            # Someone pressed Stop, or the disk is full. Restarting would fight with the user.
            return "OBS stopped recording the whole session. Live clips still work. Press Start Recording in OBS to carry on."
        self._client.start_full_recording()
        self._started = True
        log.info("OBS is recording the whole session.")
        return None


def warn_if_disk_is_low(config):
    free = shutil.disk_usage(config.clips_folder).free / 1e9
    if free < LOW_DISK_GB:
        log.warning("Only %.0f GB is free on the drive with your recordings. A night can need 50 to 100 GB. "
                    "Delete old files from %s.", free, recordings_folder(config))


def clip_on_enter(clipper, config):
    for _ in sys.stdin:
        clipper.request(config.default_seconds, time.monotonic())


def lower_priority():
    if sys.platform == "win32":
        import psutil

        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)


def main():
    commands = {
        "setup": cmd_setup, "youtube": cmd_youtube, "run": cmd_run, "night": cmd_night, "check": cmd_check,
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
