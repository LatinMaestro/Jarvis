import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

from jarvis_clipper import config, discord_post, speech, video, youtube
from jarvis_clipper.__main__ import COMMANDS_FILE, Clipper
from jarvis_clipper.phrases import parse_request

HOOK = "https://discord.com/api/webhooks/123/abc-DEF_1"


class PhraseTests(unittest.TestCase):
    def test_requests(self):
        for text, seconds in {
            "Jarvis, clip that.": 30,
            "Jarvis clip this": 30,
            "Hey Jarvis, can you clip that please?": 30,
            "Jarvis, clip the last 15 seconds.": 15,
            "Jarvis, clip the last thirty seconds": 30,
            "Jarvis, clip the last minute": 60,
            "Jarvis, clip the last 1 minute": 60,
            "Jarvis, clip the last two minutes": 120,
            "Jarvis, clip the last 10 minutes": 120,
            "Oh my god what a play, Jarvis, clip that!": 30,
            "JavaScript that": 30,
        }.items():
            self.assertEqual(parse_request(text), seconds, text)

    def test_ordinary_talk(self):
        for text in (
            "", "Clip that", "Jarvis", "Jarvis is broken again", "Jarvis didn't clip that",
            "Did you see that clip?", "He drives off the cliff", "Someone clip that for me",
        ):
            self.assertIsNone(parse_request(text), text)

    def test_every_sample_command_works(self):
        lines = COMMANDS_FILE.read_text(encoding="utf-8").splitlines()
        samples = [line.split('"')[1] for line in lines if line.startswith("> ")]
        self.assertEqual([parse_request(sample) for sample in samples], [30, 15, 60, 120])
        self.assertLess(sum(len(line) + 1 for line in lines), 2000)  # Discord's message limit.

    def test_request_near_the_cut_waits_for_the_next_segment(self):
        heard = "that was a great fight Jarvis clip the last"
        self.assertIsNone(speech.request_in(heard, True, 30, 120))
        self.assertEqual(speech.request_in(heard + " minute", False, 30, 120), 60)


class SegmenterTests(unittest.TestCase):
    def segments(self, *parts):
        """Each part is (seconds, is_speech)."""
        found = []
        segmenter = speech.Segmenter(lambda window: window.max() > 0.5, lambda s, cut: found.append((len(s) / 16000, cut)))
        for seconds, loud in parts:
            samples = np.full(int(seconds * 16000), 1.0 if loud else 0.0, np.float32)
            for i in range(0, len(samples), 700):
                segmenter.feed(samples[i:i + 700])
        return found

    def test_splits_at_a_pause(self):
        found = self.segments((1, False), (2, True), (1, False), (1, True), (1, False))
        self.assertEqual([cut for _, cut in found], [False, False])
        self.assertAlmostEqual(found[0][0], 2.9, delta=0.15)

    def test_nonstop_talk_is_cut_with_overlap(self):
        found = self.segments((12, True), (1, False))
        self.assertEqual([cut for _, cut in found], [True, False])
        self.assertGreater(sum(length for length, _ in found), 14.5)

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
    def test_the_same_request_heard_twice_counts_once(self):
        clipper = Clipper(config.Config(), None)
        self.assertTrue(clipper.request(30, 100))
        self.assertFalse(clipper.request(30, 101))
        self.assertTrue(clipper.request(30, 120))


if __name__ == "__main__":
    unittest.main()
