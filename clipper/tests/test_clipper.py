import json
import tempfile
import threading
import unittest
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

from jarvis_clipper import config, discord_post, speech, video, youtube
from jarvis_clipper.__main__ import COMMANDS_FILE, Clipper
from jarvis_clipper.phrases import requested_length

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
            "Jarvis, clip the last 10 minutes": 120,
            "Service tip for last 20": 20,
            "Thirty seconds left, hold them off. Jarvis, clip that": 30,
            "Two minutes to go. Jarvis, clip that": 30,
            "": 30,
        }.items():
            self.assertEqual(requested_length(text), seconds, text)

    def test_every_sample_command_works(self):
        lines = COMMANDS_FILE.read_text(encoding="utf-8").splitlines()
        samples = [line.split('"')[1] for line in lines if line.startswith("> ")]
        self.assertEqual([requested_length(sample) for sample in samples], [30, 15, 60, 120])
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
        self.assertEqual(self.requests(0.99, 0.99), [(6 * speech.RATE, speech.AFTER)])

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
    def client(self, privacy="unlisted"):
        client = youtube.Client.__new__(youtube.Client)
        client._playlist = "PL1"
        client.sent = []

        def send(method, url, **options):
            client.sent.append((method, url, options.get("json")))
            if method == "PUT":
                options["data"].read()
            reply = mock.Mock(headers={"Location": "https://upload.example/1"})
            reply.json.return_value = {"id": "abc", "status": {"privacyStatus": privacy}}
            return reply

        client._send = send
        return client

    def test_uploads_as_unlisted_and_adds_to_the_playlist(self):
        client = self.client()
        self.assertEqual(client.upload(Path(__file__), "Clip"), "https://youtu.be/abc")
        self.assertEqual(client.sent[0][2]["status"]["privacyStatus"], "unlisted")
        self.assertEqual(client.sent[2][2]["snippet"]["playlistId"], "PL1")

    def test_complains_if_youtube_does_not_make_it_unlisted(self):
        with self.assertRaisesRegex(youtube.YouTubeError, "public, not unlisted"):
            self.client("public").upload(Path(__file__), "Clip")


class PublishTests(unittest.TestCase):
    def publish(self, post):
        channel = mock.Mock()
        channel.upload.return_value = "https://youtu.be/abc"
        clipper = Clipper(config.Config(webhook_url=HOOK), None, channel)
        with mock.patch.object(clipper, "_post", post), mock.patch.object(discord_post, "edit") as edit, \
                mock.patch.object(discord_post, "post") as fallback:
            clipper.publish(Path("Rivals.mp4"), 30)
        return edit, fallback

    def test_adds_the_youtube_link_to_the_discord_post(self):
        edit, _ = self.publish(mock.Mock(return_value="9"))
        self.assertEqual(edit.call_args.args[1], "9")
        self.assertIn("https://youtu.be/abc", edit.call_args.args[2])

    def test_posts_the_link_if_the_file_could_not_be_posted(self):
        _, fallback = self.publish(mock.Mock(side_effect=discord_post.DiscordError("no")))
        self.assertIn("https://youtu.be/abc", fallback.call_args.args[1])


class RequestTests(unittest.TestCase):
    def test_repeats_count_once_and_do_not_extend_the_wait(self):
        clipper = Clipper(config.Config(), None)
        heard = [clipper.request(30, at) for at in (100, 105, 129, 131)]
        self.assertEqual(heard, [True, False, False, True])


if __name__ == "__main__":
    unittest.main()
