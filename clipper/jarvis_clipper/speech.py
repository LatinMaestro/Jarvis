"""Hear the Discord call and the mic, and recognise clip requests. Everything runs on this PC."""

import logging
import queue
import threading
import time
import wave
from pathlib import Path

import numpy as np

from . import night
from .call import DISCORD

log = logging.getLogger(__name__)

RATE = 16000
DETECTOR_PATH = Path(__file__).with_name("jarvis_clip.onnx")
READER_PATH = Path(__file__).with_name("jarvis_length.onnx")
WINDOW = 4.0  # Seconds of sound the detector looks at.
STEP = 0.5
AFTER = 3.0  # Keep listening this long after "Jarvis, clip", to catch "the audio of the last two minutes".
PEAK = 1.0  # The detector is surest within this long after it first notices the phrase.
QUIET = 0.003
# The detector looks at everything, so it lets unclear requests through, and the reader then rejects the false ones.
SPOT_THRESHOLD = 0.2
VOICES_FOLDER = "Request voices"
# The lengths it can tell apart, in seconds. None means that nobody said a length.
LENGTHS = (None, 10, 15, 20, 25, 30, 40, 45, 50, 60, 90, 120, 150, 180)


def _load(path):
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1
    return onnxruntime.InferenceSession(str(path), options, ["CPUExecutionProvider"])


class Detector:
    """Spots "Jarvis, clip" in a few seconds of sound.

    It was trained for this one phrase over other voices and game noise, so it copes with a busy call far better
    than transcribing everything and searching the text.
    """

    def __init__(self):
        self._session = _load(DETECTOR_PATH)

    def score(self, window):
        """Return how sure it is, from 0 to 1, that the phrase is somewhere in `window`."""
        return float(self._session.run(None, {"audio": window[None]})[0][0])


class Reader:
    """Double-checks a request, and works out how long a clip to make and whether they want just the voices.

    It was trained on requests with other people talking over them. Transcribing the sound mostly gave the words of
    whoever was loudest.
    """

    def __init__(self):
        self._session = _load(READER_PATH)

    def read(self, samples):
        """Return (how sure it is that this is a request, seconds or None if nobody said a length, voices only?)."""
        lengths, audio, sure = self._session.run(None, {"audio": samples[None]})
        return float(sure[0]), choose_length(lengths[0]), bool(audio[0] > 0.5)


def choose_length(chances):
    """Pick a length from how likely each one is. If torn, prefer the longer, so the clip still has the moment in it."""
    if chances[0] > 0.5:
        return None
    total = 0.0
    for length, chance in zip(LENGTHS[1:], chances[1:]):
        total += chance
        if total >= 0.7 * chances[1:].sum():
            break
    return length


class Spotter:
    """Runs the detector over a stream of audio. Calls `on_request(samples, delay, score)` once for each request.

    `samples` is the sound around the request, `delay` is how long ago it was spotted, and `score` is how sure the
    detector was.
    """

    def __init__(self, score, threshold, on_request):
        self._score = score
        self._threshold = threshold
        self._on_request = on_request
        self._recent = np.zeros(int((WINDOW + AFTER) * RATE), np.float32)
        self._new = 0
        self._previous = 0.0
        self._wait = None
        self._spotted = 0.0

    def feed(self, samples):
        step = int(STEP * RATE)
        for i in range(0, len(samples), step):
            piece = samples[i : i + step]
            self._recent = np.concatenate([self._recent[len(piece) :], piece])
            self._new += len(piece)
            if self._new >= step:
                self._new -= step
                self._step()

    def _step(self):
        if self._wait is not None:
            self._wait += STEP
            if self._wait <= PEAK:
                self._spotted = max(self._spotted, self._look())
            if self._wait >= AFTER:
                self._on_request(self._recent.copy(), self._wait, self._spotted)
                self._wait = None
                self._previous = 0.0
                # Forget the phrase, so it is not spotted a second time, but keep what was said since.
                self._recent[: -int((AFTER - STEP) * RATE)] = 0
            return
        self._spotted = self._look()
        if self._spotted > self._threshold:
            self._wait = 0.0

    def _look(self):
        window = self._recent[-int(WINDOW * RATE) :]
        score = self._score(window) if np.abs(window).max() > QUIET else 0.0
        # Two looks in a row must agree, which removes most false alarms.
        both, self._previous = min(score, self._previous), score
        return both


class Listener:
    """Runs one audio source. All sources share one queue for working out the clip length."""

    def __init__(self, name, detector, jobs):
        self.name = name
        self._detector = detector
        self._chunks = queue.Queue(maxsize=500)
        self._jobs = jobs

    def start(self):
        threading.Thread(target=self._run, daemon=True, name=f"listen-{self.name}").start()

    def push(self, samples):
        """Called from the audio thread, so it must never block."""
        try:
            self._chunks.put_nowait(samples)
        except queue.Full:
            pass

    def _run(self):
        spotter = Spotter(self._detector.score, SPOT_THRESHOLD, self._heard)
        while True:
            try:
                spotter.feed(self._chunks.get(timeout=0.2))
            except queue.Empty:
                # Windows sends nothing at all while the call is silent, so fill the gap.
                spotter.feed(np.zeros(int(0.2 * RATE), np.float32))

    def _heard(self, samples, delay, score):
        self._jobs.put((self.name, samples, time.monotonic() - delay, score))


def agree(first, second):
    """Combine how sure two models are. Both being fairly sure counts for more than either alone."""
    yes, no = first * second, (1 - first) * (1 - second)
    return yes / (yes + no) if yes + no else 0.5


def handle_requests(reader, jobs, config, on_request):
    while True:
        source, samples, spoken_at, spotted = jobs.get()
        try:
            sure, seconds, audio = reader.read(samples)
            sure = agree(spotted, sure)
        except Exception:
            log.exception("Could not double-check a request, so making the usual clip")
            sure, seconds, audio = 1.0, None, False
        if sure < config.sensitivity_threshold:
            continue
        seconds = min(seconds or config.default_seconds, config.max_seconds)
        if on_request(seconds, spoken_at, audio, source):
            log.info("Heard a request: last %s seconds%s", seconds, ", voices only" if audio else "")
        if config.save_request_voices:
            try:
                save_voice(samples, source, seconds, config.clips_folder)
            except OSError as error:
                log.warning("Could not keep the voice of that request: %s", error)


def save_voice(samples, source, seconds, clips_folder):
    """Keep the few seconds around a request, so the detector can be tuned to the group's voices later."""
    now = time.time()
    folder = night.folder_for(Path(clips_folder) / VOICES_FOLDER, now)
    folder.mkdir(parents=True, exist_ok=True)
    name = time.strftime(f"%H-%M-%S {source} {seconds}s.wav", time.localtime(now))
    with wave.open(str(folder / name), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())


def to_mono_16k(data):
    """Convert 48 kHz stereo float audio to 16 kHz mono, averaging each group of three samples."""
    stereo = np.frombuffer(data, np.float32)
    mono = stereo[: len(stereo) // 6 * 6].reshape(-1, 2).mean(axis=1)
    return mono.reshape(-1, 3).mean(axis=1).astype(np.float32)


class DiscordCall:
    """Discord's own sound only, so the game does not drown out voices. Follows Discord if it restarts."""

    def __init__(self, listener):
        self._listener = listener
        self._capture = None
        self._pid = None

    def check(self):
        pid = discord_pid()
        if pid == self._pid:
            return pid is not None
        if self._capture:
            self._capture.close()
            self._capture = None
        self._pid = None
        if pid is None:
            return False
        import proctap

        capture = proctap.ProcessAudioCapture(pid, on_data=self._on_data, resample_quality="fast")
        capture.start()
        self._capture, self._pid = capture, pid
        log.info("Listening to the Discord call")
        return True

    def _on_data(self, data, _frames):
        self._listener.push(to_mono_16k(data))


def discord_pid():
    """The top Discord process. Windows then includes the sound of its child processes."""
    import psutil

    for process in psutil.process_iter(["name"]):
        try:
            if (process.info["name"] or "").lower() in DISCORD:
                parent = process.parent()
                if parent is None or parent.name().lower() not in DISCORD:
                    return process.pid
        except psutil.Error:
            continue
    return None


class Mic:
    """The PC's default microphone. Reopens if it is unplugged or was not there at the start."""

    def __init__(self, listener):
        self._listener = listener
        self._stream = None
        self._last_sound = 0.0

    def check(self):
        """Open the mic if needed. Raises if there is none."""
        import sounddevice

        if self._stream and self._stream.active and time.monotonic() - self._last_sound < 5:
            return
        if self._stream:
            self._stream.close()
            self._stream = None
        # The list of devices is only read once, so a mic plugged in later needs a fresh one.
        sounddevice._terminate()
        sounddevice._initialize()
        # "auto_convert" lets Windows change the rate, since most mics do not offer 16 kHz.
        settings = sounddevice.WasapiSettings(auto_convert=True)
        device = next(api["default_input_device"] for api in sounddevice.query_hostapis() if "WASAPI" in api["name"])
        if device < 0:
            raise OSError("Windows has no microphone set as the default")
        self._stream = sounddevice.InputStream(
            samplerate=RATE, channels=1, dtype="float32", device=device, callback=self._on_sound, extra_settings=settings
        )
        self._last_sound = time.monotonic()
        self._stream.start()

    def _on_sound(self, data, _frames, _time, _status):
        self._last_sound = time.monotonic()
        self._listener.push(data[:, 0].copy())
