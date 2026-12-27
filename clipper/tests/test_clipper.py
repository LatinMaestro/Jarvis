import json
import tempfile
import threading
import unittest
import wave
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

from jarvis_clipper import call, config, discord_post, night, obs, speech, video, youtube
from jarvis_clipper.__main__ import COMMANDS_FILE, Clipper, FullRecording, Request
from jarvis_clipper.phrases import describe, requested_length, wants_audio_only

HOOK = "https://discord.com/api/webhooks/123/abc-DEF_1"


class LengthTests(unittest.TestCase):
    def test_lengths(self):
        for text, seconds in {
            "Jarvis, clip that.": 30,
            "Jarvis, clip the last 15 seconds.": 15,
            "Jarvis, clip the last forty-five seconds": 45,
            "Jarvis, clip the last minute": 60,
            "Jarvis, clip the last 1 minute": 60,
            "Jarvis, clip the last half a minute": 30,
            "Jarvis, clip the last minute and a half": 90,
            "Jarvis, clip the last two minutes": 120,
            "Jarvis, clip the last two and a half minutes": 150,
            "Jarvis, clip the last couple of mins": 120,
            "Jarvis, clip the last 3 minutes": 180,
            "Jarvis, clip the last 10 minutes": 180,
            "Service tip for last 20": 20,
            "Thirty seconds left, hold them off. Jarvis, clip that": 30,
            "Two minutes to go. Jarvis, clip that": 30,
            "": 30,
        }.items():
            self.assertEqual(requested_length(text), seconds, text)

    def test_audio_only(self):
        for text, audio in {
            "Jarvis, clip the audio.": True,
            "Jarvis, clip audio of the last 2 minutes": True,
            "Jarvis, clip the last minute of audio": True,
            "Jarvis, clip that": False,
            "My audio is broken. Jarvis, clip that": False,
        }.items():
            self.assertEqual(wants_audio_only(text), audio, text)
        self.assertEqual(requested_length("Jarvis, clip the audio of the last 2 minutes"), 120)

    def test_describes_lengths(self):
        self.assertEqual([describe(n) for n in (30, 60, 90, 180)], ["30 seconds", "minute", "90 seconds", "3 minutes"])

    def test_every_sample_command_works(self):
        lines = COMMANDS_FILE.read_text(encoding="utf-8").splitlines()
        samples = [line.split('"')[1] for line in lines if line.startswith("> ")]
        self.assertEqual([requested_length(sample) for sample in samples], [30, 15, 60, 120, 180, 30, 60])
        self.assertLess(sum(len(line) + 1 for line in lines), 2000)  # Discord's message limit.


class SpotterTests(unittest.TestCase):
    def requests(self, *scores, sound=0.1):
        """Feed one half-second step for each score."""
        scores, found = list(scores), []
        spotter = speech.Spotter(lambda window: scores.pop(0), 0.6, lambda samples, delay: found.append((len(samples), delay)))
        for _ in range(len(scores) + 6):
            if not scores:
                scores.append(0.0)
            for _ in range(5):
                spotter.feed(np.full(1600, sound, np.float32))
        return found

    def test_needs_two_looks_in_a_row(self):
        self.assertEqual(self.requests(0.99, 0.1, 0.99, 0.1), [])

    def test_reports_a_request_once_after_waiting_for_the_length(self):
        self.assertEqual(self.requests(0.99, 0.99), [(7 * speech.RATE, speech.AFTER)])

    def test_skips_silence(self):
        self.assertEqual(self.requests(0.99, 0.99, sound=0.0), [])

    def test_the_real_detector(self):
        for name, expected in (("request.wav", 1), ("chat.wav", 0)):
            with wave.open(str(Path(__file__).with_name(name))) as file:
                sound = np.frombuffer(file.readframes(file.getnframes()), np.int16).astype(np.float32) / 32768
            found = []
            spotter = speech.Spotter(speech.Detector().score, config.Config().sensitivity_threshold, lambda *a: found.append(a))
            spotter.feed(np.concatenate([sound, np.zeros(4 * speech.RATE, np.float32)]))
            self.assertEqual(len(found), expected, name)

    def test_resampling(self):
        stereo = np.repeat(np.sin(np.arange(4800) * 2 * np.pi * 440 / 48000).astype(np.float32), 2)
        mono = speech.to_mono_16k(stereo.tobytes())
        self.assertEqual((len(mono), mono.dtype), (1600, np.float32))
        self.assertGreater(mono.max(), 0.95)


class VideoTests(unittest.TestCase):
    def test_cut_window(self):
        self.assertEqual(video.cut_window(150, 30, 5), (115, 30))
        self.assertEqual(video.cut_window(20, 30, 0), (0, 20))
        self.assertEqual(video.cut_window(150, 30, -1), (120, 30))

    def test_bitrate_fits(self):
        for seconds in (10, 30, 60, 120):
            kbps, _, _ = video.bitrate_plan(seconds, 20)
            self.assertLess((kbps + video.AUDIO_KBPS) * 1000 / 8 * seconds, 20 * 1024 * 1024)

    def test_makes_a_clip_under_the_limit(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(video, "best_encoder", lambda: ("libx264", "x264")):
            source, target = Path(folder, "a.mkv"), Path(folder, "b.mp4")
            made = video._ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=12", "-f", "lavfi", "-i", "sine=d=12",
                                 "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", source)
            self.assertEqual(made.returncode, 0, made.stderr[-500:])
            video.for_discord(source, 2, 10, target, 1)
            self.assertLessEqual(target.stat().st_size, 1024 * 1024)
            self.assertAlmostEqual(video.duration(target), 10, delta=0.2)


class DiscordTests(unittest.TestCase):
    def serve(self, *statuses):
        statuses, seen = list(statuses), []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(statuses.pop(0))
                self.send_header("Retry-After", "0.01")
                self.send_header("Content-Length", "11")
                self.end_headers()
                self.wfile.write(b'{"id": "9"}')

            do_PATCH = do_POST

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/hook", seen

    def test_retries_when_rate_limited(self):
        url, seen = self.serve(429, 200)
        self.assertEqual(discord_post.post(url, "hello"), "9")
        self.assertEqual(json.loads(seen[1])["allowed_mentions"], {"parse": []})

    def test_adds_a_file_to_an_earlier_message(self):
        url, seen = self.serve(200)
        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder, "a.mp3")
            clip.write_bytes(b"sound")
            discord_post.edit(url, "9", "done", clip)
        self.assertIn(b"audio/mpeg", seen[0])
        self.assertIn(b"sound", seen[0])

    def test_too_large(self):
        url, _ = self.serve(413)
        with self.assertRaises(discord_post.TooLarge):
            discord_post.post(url, "hello")

    def test_errors_never_show_the_webhook(self):
        with mock.patch("time.sleep"), self.assertRaises(discord_post.DiscordError) as caught:
            discord_post.post("http://127.0.0.1:1/secret", "hello")
        self.assertNotIn("secret", str(caught.exception))


class ConfigTests(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "config.toml")
            saved = config.Config(webhook_url=HOOK, clips_folder="C:\\Users\\Zoë\\Videos")
            config.save(saved, path)
            self.assertEqual(config.load(path), saved)

    def test_rejects_other_links(self):
        for url in ("", "https://discord.com/channels/1/2", "https://evil.example/api/webhooks/1/a"):
            with self.assertRaises(config.ConfigError):
                config.check_webhook(url)


class YouTubeTests(unittest.TestCase):
    def client(self, *replies, privacy="unlisted"):
        """A client whose file uploads get `replies` in turn, ending with success."""
        client = youtube.Client.__new__(youtube.Client)
        client._playlist = "PL1"
        client.sent = []
        done = mock.Mock(status_code=200, headers={"Location": "https://upload.example/1"})
        done.json.return_value = {"id": "abc", "status": {"privacyStatus": privacy}}
        replies = list(replies)

        def send(method, url, **options):
            data = options.get("data")
            client.sent.append((method, options.get("json"), data and data.read()))
            reply = replies.pop(0) if method == "PUT" and replies else done
            if isinstance(reply, Exception):
                raise reply
            return reply

        client._send = send
        return client

    def test_uploads_as_unlisted_and_adds_to_the_playlist(self):
        client = self.client()
        self.assertEqual(client.upload(Path(__file__), "Clip"), "https://youtu.be/abc")
        self.assertEqual(client.sent[0][1]["status"]["privacyStatus"], "unlisted")
        self.assertEqual(client.sent[2][1]["snippet"]["playlistId"], "PL1")

    def test_complains_if_youtube_does_not_make_it_unlisted(self):
        with self.assertRaisesRegex(youtube.YouTubeError, "public, not unlisted"):
            self.client(privacy="public").upload(Path(__file__), "Clip")

    def test_carries_on_after_a_dropped_connection(self):
        dropped = youtube.ConnectionProblem("gone")
        client = self.client(dropped, mock.Mock(status_code=308, headers={"Range": "bytes=0-99"}))
        with mock.patch.object(youtube.time, "sleep"):
            client.upload(Path(__file__), "Clip")
        self.assertEqual(client.sent[3][2], Path(__file__).read_bytes()[100:])

    def test_long_videos_need_a_confirmed_phone_number(self):
        client = self.client()
        client.call = lambda *args, **options: {"items": [{"status": {"longUploadsStatus": "eligible"}}]}
        client.check_length(14 * 60)
        with self.assertRaisesRegex(youtube.YouTubeError, "youtube.com/verify"):
            client.check_length(16 * 60)


class NightTests(unittest.TestCase):
    def test_a_night_does_not_split_at_midnight(self):
        for moment, name in (("2026-12-27 21:00", "2026-12-27"), ("2026-12-28 02:00", "2026-12-27"),
                             ("2026-12-28 12:00", "2026-12-28")):
            seconds = datetime.fromisoformat(moment).timestamp()
            self.assertEqual(night.folder_for("clips", seconds).name, name)

    def test_leaves_out_repeated_footage(self):
        clips = [(Path(f"Rivals 2026-12-27 {name}.mp4"), length) for name, length in
                 (("21-00-00", 30), ("21-00-40", 60), ("21-00-45", 5), ("23-59-50", 30), ("00-10-00", 30))]
        clips[-1] = (Path("Rivals 2026-12-28 00-10-00.mp4"), 30)
        parts = [(path.stem[-8:], start, length) for path, start, length in night.without_repeats(clips)]
        self.assertEqual(parts, [("21-00-00", 0, 30), ("21-00-40", 20, 40), ("21-00-45", 0, 5),
                                 ("23-59-50", 0, 30), ("00-10-00", 0, 30)])

    def test_makes_one_video_and_remakes_it_only_when_clips_change(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(video, "best_encoder", lambda: ("libx264", "x264")):
            folder = Path(root, "2026-12-27")
            folder.mkdir()

            def clip(name, size):
                made = video._ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={size}:r=30:d=4", "-f", "lavfi", "-i", "sine=d=4",
                                     "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", folder / name)
                self.assertEqual(made.returncode, 0, made.stderr[-500:])

            clip("Rivals 2026-12-27 21-00-00.mp4", "640x360")
            clip("Rivals 2026-12-27 21-00-02.mp4", "320x240")  # Shares 2 seconds with the first.
            (folder / "Rivals 2026-12-27 22-00-00.mp4").write_bytes(b"broken")
            self.assertEqual(night.latest(root), folder)
            path = night.make_video(folder, say=lambda text: None)
            self.assertAlmostEqual(video.duration(path), 6, delta=0.2)
            night.remember_link(folder, "https://youtu.be/abc")
            self.assertEqual(night.uploaded_link(folder), "https://youtu.be/abc")
            made_at = path.stat().st_mtime_ns
            self.assertEqual(night.make_video(folder).stat().st_mtime_ns, made_at)
            clip("Rivals 2026-12-27 23-00-00.mp4", "640x360")
            self.assertIsNone(night.uploaded_link(folder))


    def test_rescues_a_clip_from_the_full_recording(self):
        with tempfile.TemporaryDirectory() as root:
            recording, folder = Path(root, "full.mkv"), Path(root, "2026-12-27")
            folder.mkdir()
            made = video._ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=40", "-f", "lavfi", "-i", "sine=d=40",
                                 "-c:v", "libx264", "-preset", "ultrafast", "-g", "10", "-c:a", "aac", recording)
            self.assertEqual(made.returncode, 0, made.stderr[-500:])
            lost, deleted = (folder / f"Rivals 2026-12-27 21-0{n}-00.mp4" for n in (1, 2))
            night.note_request(lost, 10, recording, 35.0)
            night.note_request(deleted, 10, recording, 20.0)
            night.note_saved(deleted)
            self.assertEqual(night.latest(root), folder)
            night.rescue_missing(folder, say=lambda text: None)
            self.assertEqual(night.clips_in(folder), [lost])
            self.assertAlmostEqual(video.duration(lost), 10, delta=1.1)


class FullRecordingTests(unittest.TestCase):
    def test_starts_once_and_again_after_obs_restarts(self):
        client = mock.Mock()
        client.replay_active.return_value = True
        client.recording.return_value = False
        session = FullRecording(client)
        self.assertIsNone(session.check())
        self.assertIn("Start Recording", session.check())
        self.assertEqual(client.start_full_recording.call_count, 1)
        client.recording.side_effect = obs.ObsError("closed")
        self.assertIsNone(session.check())
        client.recording.side_effect = None
        self.assertIsNone(session.check())
        self.assertEqual(client.start_full_recording.call_count, 2)


class VoiceTests(unittest.TestCase):
    def test_keeps_the_voice_of_a_request(self):
        with tempfile.TemporaryDirectory() as root:
            speech.save_voice(np.full(16000, 0.5, np.float32), "call", 30, root)
            [path] = Path(root, speech.VOICES_FOLDER).glob("*/* call 30s.wav")
            with wave.open(str(path)) as file:
                self.assertEqual((file.getframerate(), file.getnframes()), (16000, 16000))
            self.assertIsNone(night.latest(root))


class CallTests(unittest.TestCase):
    """Each letter is one second: r = Discord uses the mic, p = only plays sound, - = neither, x = Windows says nothing."""

    def answer(self, seconds, moment, source="mic"):
        looks = iter(seconds)

        def look():
            now = next(looks)
            if now == "x":
                raise OSError("no")
            return now == "r", now in "rp"

        watch = call.CallWatch(look)
        with mock.patch.object(call.log, "warning"):
            for second in range(len(seconds)):
                watch.look(100 + second)
        return watch.was_in_call(100 + moment, source)

    def test_in_a_call(self):
        self.assertEqual(self.answer("rrrrrr", 3), call.YES)

    def test_playing_alone(self):
        self.assertEqual(self.answer("------", 3), call.NO)

    def test_leaving_just_after_asking_still_counts(self):
        self.assertEqual(self.answer("rrrr------", 5), call.YES)

    def test_joining_and_leaving(self):
        self.assertEqual(self.answer("-----rrrrr", 2), call.NO)
        self.assertEqual(self.answer("-----rrrrr", 8), call.YES)
        self.assertEqual(self.answer("rrrrr-----", 8.5), call.NO)

    def test_a_discord_sound_while_alone_is_not_a_call(self):
        self.assertEqual(self.answer("--pp--", 3), call.MAYBE)
        self.assertEqual(self.answer("--pp--", 3, "call"), call.MAYBE)

    def test_muted_while_someone_else_asks(self):
        self.assertEqual(self.answer("p" * 90, 85, "call"), call.YES)
        self.assertEqual(self.answer("p" * 90, 85), call.MAYBE)

    def test_unknown_is_never_yes(self):
        self.assertEqual(self.answer("xxxxxx", 3), call.MAYBE)
        self.assertEqual(self.answer("", 3), call.MAYBE)
        self.assertEqual(self.answer("x" * 90, 85, "call"), call.MAYBE)


class PlayingAloneTests(unittest.TestCase):
    def test_nothing_reaches_discord(self):
        for state in (call.NO, call.MAYBE):
            clipper = Clipper(config.Config(webhook_url=HOOK), None, lambda moment, source: state)
            with (mock.patch.object(discord_post, "post") as post, mock.patch.object(discord_post, "edit") as edit,
                  self.assertLogs("jarvis_clipper", "INFO")):
                self.assertTrue(clipper.request(30, 100))
                self.assertFalse(clipper.request(30, 110))
                self.assertTrue(clipper._notices.empty())
                [request] = clipper._requests.get_nowait()
                clipper.publish(request, Path("Rivals.mp4"), 30)
                with mock.patch.object(clipper, "save", side_effect=obs.ObsError("closed")), self.assertRaises(obs.ObsError):
                    clipper._save_next(request)
            post.assert_not_called()
            edit.assert_not_called()

    def test_the_night_link_is_only_posted_if_a_clip_came_from_a_call(self):
        with tempfile.TemporaryDirectory() as root:
            alone, shared = (Path(root, f"Rivals 2026-12-27 21-0{n}-00.mp4") for n in (1, 2))
            alone.touch()
            night.note_request(alone, 30, "full.mkv", 60)
            self.assertFalse(night.is_shared(Path(root)))
            night.note_shared(shared)
            self.assertFalse(night.is_shared(Path(root)))  # That clip was deleted.
            shared.touch()
            self.assertTrue(night.is_shared(Path(root)))


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.clipper = Clipper(config.Config(webhook_url=HOOK), None)
        self.request = Request(120, 0, audio=False)
        self.request.answered.set()
        self.request.message = "9"
        for name in ("post", "edit"):
            patch = mock.patch.object(discord_post, name)
            setattr(self, name, patch.start())
            self.addCleanup(patch.stop)

    def test_confirms_straight_away(self):
        self.post.return_value = "7"
        self.clipper._notify(self.request, "👂 Heard you.")
        self.assertEqual(self.request.message, "7")

    def test_adds_the_clip_to_the_confirmation(self):
        self.request.audio = True
        self.clipper.publish(self.request, Path("Voices.mp3"), 120)
        self.assertIn("Voices from the last 2 minutes", self.edit.call_args.args[2])
        self.assertEqual(self.edit.call_args.args[3], Path("Voices.mp3"))
        self.post.assert_not_called()

    def test_posts_a_new_message_if_the_confirmation_is_gone(self):
        self.request.audio = True
        self.edit.side_effect = discord_post.DiscordError("gone")
        with self.assertLogs("jarvis_clipper", "WARNING"):
            self.clipper.publish(self.request, Path("Voices.mp3"), 120)
        self.assertEqual(self.post.call_args.args[2], Path("Voices.mp3"))

    def test_confirms_the_save_when_clips_are_not_posted(self):
        self.clipper._config.post_clips_to_discord = False
        self.clipper.publish(self.request, Path("Rivals.mp4"), 120)
        self.assertIn("Saved the last 2 minutes", self.edit.call_args.args[2])

    def test_says_when_a_clip_could_not_be_saved(self):
        self.request.can_rescue = True
        with mock.patch.object(self.clipper, "save", side_effect=obs.ObsError("closed")), self.assertRaises(obs.ObsError):
            self.clipper._save_next(self.request)
        self.assertIn("end of the night", self.edit.call_args.args[2])


class RequestTests(unittest.TestCase):
    def test_repeats_count_once_and_do_not_extend_the_wait(self):
        clipper = Clipper(config.Config(), None)
        heard = [clipper.request(30, at) for at in (100, 105, 129, 131)]
        self.assertEqual(heard, [True, False, False, True])

    def test_a_longer_request_is_not_ignored(self):
        clipper = Clipper(config.Config(), None)
        heard = [clipper.request(seconds, at) for seconds, at in ((30, 100), (120, 105), (60, 110), (30, 134), (30, 136))]
        self.assertEqual(heard, [True, True, False, False, True])

    def test_audio_and_video_requests_do_not_block_each_other(self):
        clipper = Clipper(config.Config(), None)
        self.assertTrue(clipper.request(30, 100))
        self.assertTrue(clipper.request(30, 102, audio=True))
        self.assertFalse(clipper.request(30, 104, audio=True))

    def test_a_late_repeat_gets_one_answer(self):
        clipper = Clipper(config.Config(), None)
        for at in (100, 102, 110, 112):
            clipper.request(30, at)
        notices = [clipper._notices.get_nowait()[1] for _ in range(clipper._notices.qsize())]
        self.assertEqual(notices, ["👂 Heard you. Clipping the last 30 seconds...", "👍 Already got that one."])


if __name__ == "__main__":
    unittest.main()
