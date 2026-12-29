"""Find every "Jarvis, clip that", or grab, record, save and so on, in a finished recording, and cut out the moment before each one."""

import math
import os
import re
import subprocess
import sys
import tempfile
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import onnxruntime

HERE = Path(__file__).parent
LAST_CLIPS = HERE / "last-clips.txt"  # Tells the other buttons which folders the last run made.
RATE = 16000
WINDOW = 4 * RATE  # The sound the detector looks at.
STEP = RATE // 2
AFTER = 3 * RATE  # What is said after "Jarvis, clip" can hold the length: "the last two minutes".
BLOCK = 300 * RATE
QUIET = 0.003
SPOT_THRESHOLD = 0.2  # From here on, something may be a request, so the reader has a listen too.
# Both models then decide together. The detector counts for more, because the reader knows "clip" best of all the words.
# The limit is on the low side, because a false clip is easier to delete than a missed one is to find.
READER_WEIGHT = 0.5
REQUEST_LIMIT = -0.5
READS = range(-1, 5)  # The looks around a possible request that the reader listens to.
REACH = AFTER + READS[-1] * STEP
USUAL_SECONDS = 30
EXTRA_SECONDS = 1  # Lets the person finish talking.
# The lengths the reader can tell apart, in seconds. None means that nobody said a length.
LENGTHS = (None, 10, 15, 20, 25, 30, 40, 45, 50, 60, 90, 120, 150, 180)

Request = namedtuple("Request", "time seconds audio")
Clip = namedtuple("Clip", "start end audio")


class Problem(Exception):
    """Something the person can understand and act on."""


def ffmpeg(*args):
    return [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", *map(str, args)]


def probe(recording):
    """Return (length in seconds, number of sound tracks)."""
    about = subprocess.run(ffmpeg("-i", recording), capture_output=True, text=True, encoding="utf-8",
                           errors="replace").stderr
    length = re.search(r"Duration: (\d+):(\d+):([\d.]+)", about)
    if not length:
        raise Problem("This file could not be read as a video. If OBS is still recording, stop it first.")
    tracks = len(re.findall(r"Stream #0:\d+.*: Audio:", about))
    if not tracks:
        raise Problem("This video has no sound, so there is nothing to listen to.")
    hours, minutes, seconds = length.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds), tracks


def read_sound(recording, tracks):
    """Yield the sound in blocks shaped (samples, tracks), with time 0 at the start of the video."""
    each = "".join(
        f"[0:a:{n}]aresample={RATE}:async=1:first_pts=0,aformat=channel_layouts=mono[t{n}];" for n in range(tracks))
    merged = "".join(f"[t{n}]" for n in range(tracks)) + (f"amerge=inputs={tracks}[out]" if tracks > 1 else "anull[out]")
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            ffmpeg("-v", "error", "-i", recording, "-filter_complex", each + merged, "-map", "[out]", "-f", "s16le", "-"),
            stdout=subprocess.PIPE, stderr=errors)
        with process:
            while data := process.stdout.read(BLOCK * tracks * 2):
                samples = np.frombuffer(data[: len(data) // (2 * tracks) * 2 * tracks], "<i2")
                yield samples.reshape(-1, tracks)
        if process.returncode:
            errors.seek(0)
            raise Problem(f"The sound could not be read. {errors.read()[-300:].decode(errors='replace')}")


def load_model(name):
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1  # Many windows are looked at side by side instead.
    return onnxruntime.InferenceSession(str(HERE / name), options, ["CPUExecutionProvider"])


class Finder:
    """Finds the requests in one sound track."""

    def __init__(self, detector, reader, pool):
        self._detector = detector
        self._reader = reader
        self._pool = pool
        self._sound = np.zeros(WINDOW + REACH, np.float32)  # Silence before the start, so that every window is full.
        self._offset = -len(self._sound)  # Where `_sound` starts in the recording.
        self._scores = [0.0]
        self._next = 0  # Skip windows that end before this, because they hold a request that was already found.

    def feed(self, samples, last=False):
        """Return the requests in the next piece of sound."""
        extra = np.zeros(REACH + STEP if last else 0, np.float32)
        self._sound = np.concatenate([self._sound, samples.astype(np.float32) / 32768, extra])
        first = WINDOW + REACH
        ends = range(first, len(self._sound) - REACH + 1, STEP)
        scores = self._scores[-1:] + list(self._pool.map(self._score, ends))
        # Two looks in a row must agree, which removes most false alarms.
        both = [min(pair) for pair in zip(scores, scores[1:])]
        found = []
        for i, end in enumerate(ends):
            if both[i] <= SPOT_THRESHOLD or self._offset + end < self._next:
                continue
            reads = list(self._pool.map(self._read, (end + look * STEP for look in READS)))
            sure = np.mean(sorted(read[0] for read in reads)[-3:])
            if logit(max(both[i : i + 3])) + READER_WEIGHT * logit(sure) >= REQUEST_LIMIT:
                _, seconds, audio = reads[READS.index(0)]
                self._next = self._offset + end + WINDOW
                found.append(Request((self._offset + end) / RATE, seconds, audio))
        self._scores = scores
        keep = ends.start + len(ends) * STEP - first
        self._sound = self._sound[keep:]
        self._offset += keep
        return found

    def _score(self, end):
        window = self._sound[end - WINDOW : end]
        if np.abs(window).max() < QUIET:
            return 0.0
        return float(self._detector.run(None, {"audio": window[None]})[0][0])

    def _read(self, end):
        window = self._sound[end - WINDOW : end + AFTER]
        lengths, audio, sure = self._reader.run(None, {"audio": window[None]})
        return float(sure[0]), choose_length(lengths[0]), bool(audio[0] > 0.5)


def logit(chance):
    """Put a chance on a scale where evidence adds up: 0 is fifty-fifty, and there is no top or bottom."""
    chance = min(max(chance, 0.004), 0.996)
    return math.log(chance / (1 - chance))


def choose_length(chances):
    """Pick a length from how likely each one is. If torn, prefer the longer, so the clip still has the moment in it."""
    if chances[0] > 0.5:
        return USUAL_SECONDS
    total = 0.0
    for length, chance in zip(LENGTHS[1:], chances[1:]):
        total += chance
        if total >= 0.7 * chances[1:].sum():
            break
    return length


def find_requests(recording, length, tracks, progress=lambda share: None):
    workers = max(1, (os.cpu_count() or 2) - 1)
    detector, reader = load_model("jarvis_clip.onnx"), load_model("jarvis_length.onnx")
    requests = []
    done = 0
    with ThreadPoolExecutor(workers) as pool:
        finders = [Finder(detector, reader, pool) for _ in range(tracks)]
        for block in read_sound(recording, tracks):
            done += len(block)
            for finder, samples in zip(finders, block.T):
                requests += finder.feed(samples)
            progress(min(1.0, done / RATE / length))
        for finder in finders:
            requests += finder.feed(np.zeros(0, np.int16), last=True)
    return sorted(requests)


def plan_clips(requests, length):
    """Turn requests into clips. Requests about the same moment become one clip that covers them all."""
    clips = []
    for request in sorted(requests, key=lambda r: r.time - r.seconds):
        start = max(0.0, request.time - request.seconds)
        end = min(length, request.time + EXTRA_SECONDS)
        if clips and start < clips[-1].end:
            before = clips.pop()
            clips.append(Clip(before.start, max(before.end, end), before.audio or request.audio))
        else:
            clips.append(Clip(start, end, request.audio))
    return clips


def clock(seconds):
    return f"{int(seconds) // 3600}h{int(seconds) // 60 % 60:02}m{int(seconds) % 60:02}s"


def clip_name(number, end):
    return f"Clip {number:02} at {clock(end)}"


def clip_time(clip):
    """The time in the recording where a clip ends, in seconds, from its name."""
    found = re.search(r" at (\d+)h(\d+)m(\d+)s", clip.stem)
    return int(found[1]) * 3600 + int(found[2]) * 60 + int(found[3]) if found else None


def clips_folder(recording):
    return recording.with_name(f"{recording.stem} clips")


def remember(folders, add=False):
    """Note which folders of clips are the latest, for the other buttons."""
    if add and LAST_CLIPS.exists() and str(folders[0]) in LAST_CLIPS.read_text(encoding="utf-8").splitlines():
        return
    LAST_CLIPS.write_text("\n".join(map(str, folders)), encoding="utf-8")


def cut_point(recording, moment):
    """Return the last time up to `moment` where the video can be cut without encoding it again."""
    first = subprocess.run(
        ffmpeg("-v", "error", "-noaccurate_seek", "-ss", f"{moment:.3f}", "-i", recording, "-map", "0:v:0", "-c", "copy",
               "-copyts", "-frames:v", "1", "-f", "framecrc", "-"),
        capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    unit = re.search(r"#tb 0: (\d+)/(\d+)", first)
    frame = re.search(r"^0, *-?\d+, *(-?\d+),", first, re.MULTILINE)
    if not unit or not frame:
        raise Problem(f"The video could not be read at {clock(moment)}.")
    return min(moment, max(0.0, int(frame[1]) * int(unit[1]) / int(unit[2])))


def cut(recording, clip, target):
    """Copy the clip out without losing quality. It starts a few seconds early, where the video allows a cut."""
    start = cut_point(recording, clip.start)
    video = ["-map", "0:v:0", "-c:v", "copy"] if target.suffix == ".mp4" else ["-vn"]
    sound = ["-c:a", "aac", "-b:a", "192k"] if target.suffix == ".mp4" else ["-c:a", "libmp3lame", "-b:a", "192k"]
    result = subprocess.run(
        ffmpeg("-ss", f"{start + 0.002:.3f}", "-i", recording, "-t", f"{clip.end - start:.3f}",
               *video, "-map", "0:a:0", *sound, "-movflags", "+faststart", target),
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise Problem(f"Could not save {target.name}. {result.stderr[-300:]}")


def make_clips(recording):
    """Make all the clips of one recording. Returns the folder they are in, or None if there are none."""
    length, tracks = probe(recording)
    print(f"\n{recording.name} ({clock(length)})")

    def progress(share):
        print(f"\r  Listening... {share:.0%}", end="", flush=True)

    progress(0)
    clips = plan_clips(find_requests(recording, length, tracks, progress), length)
    print()
    if not clips:
        print('  Nobody said "Jarvis, clip that" in this one, as far as I can hear.')
        print('  To make a clip yourself, drag this recording onto "Fix clips".')
        return None
    folder = clips_folder(recording)
    folder.mkdir(exist_ok=True)
    for number, clip in enumerate(clips, 1):
        name = clip_name(number, clip.end)
        cut(recording, clip, folder / f"{name}.mp4")
        if clip.audio:
            cut(recording, clip, folder / f"{name}.mp3")
        print(f"  {name} ({clip.end - clip.start:.0f} seconds{', and its sound' if clip.audio else ''})")
    print(f"  Saved in: {folder}")
    return folder


def choose_recordings():
    """Show the normal Windows window for opening files."""
    script = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8;"
        "$d = New-Object System.Windows.Forms.OpenFileDialog;"
        "$d.Title = 'Choose a recording'; $d.Multiselect = $true;"
        "$d.InitialDirectory = [Environment]::GetFolderPath('MyVideos');"
        "$d.Filter = 'Recordings|*.mkv;*.mp4;*.mov;*.flv;*.ts;*.m4v|All files|*.*';"
        "$owner = New-Object System.Windows.Forms.Form -Property @{TopMost = $true};"
        "if ($d.ShowDialog($owner) -eq 'OK') { $d.FileNames }"
    )
    chosen = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script], capture_output=True, encoding="utf-8")
    return chosen.stdout.splitlines()


def show(folder):
    if sys.platform == "win32" and not os.environ.get("CI"):
        os.startfile(folder)


def main():
    recordings = [Path(name) for name in sys.argv[1:] or choose_recordings()]
    if not recordings:
        print("No recording was chosen.")
    failed = False
    folders = []
    for recording in recordings:
        try:
            folder = make_clips(recording.resolve())
            if folder:
                folders.append(folder)
                show(folder)
        except (Problem, OSError) as error:
            print(f"\n  {recording.name}: {error}")
            failed = True
    if folders:
        remember(folders)
        print('\nDelete any clips you do not want. To make one longer, or add one that is missing, open "Fix clips".')
        print('Then open "Join clips" to make one video of them.')
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
