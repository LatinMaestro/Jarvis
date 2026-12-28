"""Makes a small recording like the ones from OBS, and checks the clips that come out of it."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import join_clips
import make_clips
import save_voices
from make_clips import Clip, Request

HERE = Path(__file__).parent
FADE = 200  # The picture goes from black to white over this many seconds, so its brightness tells the time.


def run(*args):
    result = subprocess.run(make_clips.ffmpeg(*args), capture_output=True)
    if result.returncode:
        raise AssertionError(result.stderr[-1000:].decode(errors="replace"))
    return result.stdout


def record(target, second_track=False):
    """150 seconds with "Jarvis, clip that" at 50 and "clip the audio of the last 2 minutes" at 130, over talk."""
    sound = (
        "[1:a]volume=0.3[talk];[2:a]adelay=50000:all=1[one];[3:a]adelay=130000:all=1[two];"
        "[talk][one][two]amix=inputs=3:duration=first:normalize=0,aresample=48000,aformat=channel_layouts=stereo"
    )
    maps = ["-map", "0:v", "-map", "[mix]"]
    if second_track:  # The requests are only on the second track, as when the game has the first one.
        sound += "[mix];[4:a]anull[game]"
        maps = ["-map", "0:v", "-map", "[game]", "-map", "[mix]"]
    else:
        sound += "[mix]"
    run("-f", "lavfi", "-i", f"color=white:s=640x360:r=30:d=150,fade=t=in:st=0:d={FADE}",
        "-stream_loop", "-1", "-i", HERE / "chat.wav", "-i", HERE / "request.wav",
        "-i", HERE / "request-audio-2-minutes.wav", "-f", "lavfi", "-i", "anoisesrc=a=0.02:r=48000:d=150",
        "-filter_complex", sound, *maps, "-t", "150", "-c:v", "libx264", "-preset", "ultrafast", "-g", "120",
        "-c:a", "aac", target)


def brightness(video, *seek):
    return np.frombuffer(run(*seek, "-i", video, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"), np.uint8).mean()


class MakeClips(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_whole_run(self):
        recording = self.folder / "2026-12-28 20-00-00 (Rivals & boys).mkv"
        record(recording)
        before = recording.read_bytes()
        clips = make_clips.make_clips(recording)
        self.assertEqual(recording.read_bytes(), before)
        # The 2-minute request reaches back over the first one, so both are in one clip.
        (sound,), (video,) = clips.glob("*.mp3"), clips.glob("*.mp4")
        self.assertRegex(video.name, r"^Clip 01 at 0h02m1\ds\.mp4$")
        self.assertAlmostEqual(make_clips.probe(sound)[0], make_clips.probe(video)[0], delta=5)

    def test_clip_shows_the_right_moment_in_sync(self):
        recording = self.folder / "game.mp4"
        record(recording)
        length, tracks = make_clips.probe(recording)
        request = make_clips.find_requests(recording, length, tracks)[0]
        self.assertEqual((request.seconds, request.audio), (30, False))
        self.assertAlmostEqual(request.time, 54, delta=1.5)
        (clip,) = make_clips.plan_clips([request], length)
        target = self.folder / "clip.mp4"
        make_clips.cut(recording, clip, target)
        clip_length, _ = make_clips.probe(target)
        # The video can only be cut every 4 seconds, so it may start up to that much early.
        self.assertGreaterEqual(clip_length, 30)
        self.assertLessEqual(clip_length, 36)
        first, last = brightness(recording, "-ss", clip.start), brightness(recording, "-ss", clip.end - 0.1)
        self.assertLessEqual(brightness(target), first + 1)
        self.assertGreaterEqual(brightness(target), first - 6)
        self.assertAlmostEqual(brightness(target, "-sseof", "-0.1"), last, delta=1)
        # The same words are heard at the end of the clip, so sound and picture still line up.
        again = make_clips.find_requests(target, clip_length, 1)[0]
        self.assertAlmostEqual(clip_length - again.time, clip.end - request.time, delta=0.8)

    def test_join(self):
        recording = self.folder / "Pat's night.mkv"
        record(recording)
        clips = self.folder / "Pat's night clips"
        clips.mkdir()
        lengths = []
        for number, start in enumerate((101, 13, 57), 1):  # Out of order, to see that the names decide the order.
            target = clips / f"Clip {number:02} at 0h00m00s.mp4"
            make_clips.cut(recording, Clip(start, start + 20, False), target)
            lengths.append(make_clips.probe(target)[0])
        joined = join_clips.join_clips([clips])
        self.assertAlmostEqual(make_clips.probe(joined)[0], sum(lengths), delta=0.3)
        # The end of the first and second clip show the right moments of the night.
        for end, moment in ((lengths[0], 121), (lengths[0] + lengths[1], 33)):
            self.assertAlmostEqual(brightness(joined, "-ss", end - 0.5), brightness(recording, "-ss", moment - 0.5), delta=1)
        # Joining again leaves the first joined video out of the new one.
        join_clips.join_clips([clips])
        self.assertAlmostEqual(make_clips.probe(joined)[0], sum(lengths), delta=0.3)
        self.assertEqual(len(list(clips.iterdir())), 4)

    def test_join_without_clips(self):
        with self.assertRaises(make_clips.Problem):
            join_clips.join_clips([self.folder])

    def test_listens_to_every_track(self):
        recording = self.folder / "tracks.mkv"
        record(recording, second_track=True)
        length, tracks = make_clips.probe(recording)
        self.assertEqual(tracks, 2)
        found = make_clips.find_requests(recording, length, tracks)
        self.assertEqual([(r.seconds, r.audio) for r in found], [(30, False), (120, True)])

    def test_save_voices(self):
        recording = self.folder / "night.mkv"
        record(recording, second_track=True)
        with mock.patch.object(save_voices, "PART_SECONDS", 60):
            folder = save_voices.save_voices(recording)
        parts = sorted(folder.iterdir())
        self.assertEqual([part.name for part in parts], [f"Voices part {n}.mp3" for n in (1, 2, 3)])
        self.assertAlmostEqual(sum(make_clips.probe(part)[0] for part in parts), 150, delta=1)
        self.assertLess(parts[0].stat().st_size, 400_000)
        # The sound is still good enough to hear the request that was on the second track.
        found = make_clips.find_requests(parts[0], 60, 1)
        self.assertEqual([(r.seconds, r.audio) for r in found], [(30, False)])

    def test_other_words(self):
        """It hears "Jarvis, save that", but does not react to "Travis, grab that"."""
        recording = self.folder / "words.wav"
        run("-i", HERE / "request-save.wav", "-i", HERE / "not-a-request.wav", "-filter_complex",
            "[0:a]adelay=40000[one];[1:a]adelay=20000[two];[one][two]amix=inputs=2:normalize=0,apad=whole_dur=60", recording)
        found = make_clips.find_requests(recording, 60, 1)
        self.assertEqual([(r.seconds, r.audio) for r in found], [(30, False)])
        self.assertAlmostEqual(found[0].time, 41.5, delta=1.5)

    def test_unreadable_file(self):
        broken = self.folder / "broken.mkv"
        broken.write_bytes(b"not a video")
        with self.assertRaises(make_clips.Problem):
            make_clips.make_clips(broken)


class PlanClips(unittest.TestCase):
    def test_separate_moments(self):
        clips = make_clips.plan_clips([Request(100, 30, False), Request(200, 60, True)], 300)
        self.assertEqual(clips, [Clip(70, 101, False), Clip(140, 201, True)])

    def test_same_moment_becomes_one_clip(self):
        clips = make_clips.plan_clips([Request(100, 30, False), Request(103, 60, False), Request(110, 15, True)], 300)
        self.assertEqual(clips, [Clip(43, 111, True)])

    def test_stays_inside_the_recording(self):
        self.assertEqual(make_clips.plan_clips([Request(10, 30, False)], 10.5), [Clip(0, 10.5, False)])


if __name__ == "__main__":
    unittest.main()
