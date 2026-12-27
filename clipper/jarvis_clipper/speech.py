"""Hear the Discord call and the mic, and recognise clip requests. Everything runs on this PC."""

import logging
import queue
import tarfile
import threading
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np

from . import night
from .call import DISCORD
from .config import MODELS_DIR
from .phrases import requested_length, wants_audio_only

log = logging.getLogger(__name__)

RATE = 16000
DETECTOR_PATH = Path(__file__).with_name("jarvis_clip.onnx")
WINDOW = 4.0  # Seconds of sound the detector looks at.
STEP = 0.5
AFTER = 3.0  # Keep listening this long after "Jarvis, clip", to catch "the audio of the last two minutes".
QUIET = 0.003
VOICES_FOLDER = "Request voices"
_RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"


def download_models(name):
    MODELS_DIR.mkdir(exist_ok=True)
    if not (MODELS_DIR / f"sherpa-onnx-whisper-{name}" / f"{name}-tokens.txt").exists():
        archive = MODELS_DIR / "speech.tar.bz2"
        _download(f"sherpa-onnx-whisper-{name}.tar.bz2", archive)
        with tarfile.open(archive) as tar:
            # Skip the large uncompressed copies and the samples.
            wanted = [m for m in tar.getmembers() if m.name.endswith((".int8.onnx", "tokens.txt"))]
            tar.extractall(MODELS_DIR, members=wanted, filter="data")
        archive.unlink()


def _download(name, target):
    print(f"Downloading {name}. This happens once.")
    partial = target.with_suffix(".part")
    urllib.request.urlretrieve(_RELEASES + name, partial)
    partial.replace(target)


class Recogniser:
    def __init__(self, name):
        import sherpa_onnx

        folder = MODELS_DIR / f"sherpa-onnx-whisper-{name}"
        self._model = sherpa_onnx.OfflineRecognizer.from_whisper(
            str(folder / f"{name}-encoder.int8.onnx"),
            str(folder / f"{name}-decoder.int8.onnx"),
            str(folder / f"{name}-tokens.txt"),
            num_threads=2,
        )

    def text(self, samples):
        stream = self._model.create_stream()
        stream.accept_waveform(RATE, samples)
        self._model.decode_stream(stream)
        return stream.result.text.strip()


class Detector:
    """Spots "Jarvis, clip" in a few seconds of sound.

    It was trained for this one phrase over other voices and game noise, so it copes with a busy call far better
    than transcribing everything and searching the text.
    """

    def __init__(self):
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 1
        self._session = onnxruntime.InferenceSession(str(DETECTOR_PATH), options, ["CPUExecutionProvider"])

    def score(self, window):
        """Return how sure it is, from 0 to 1, that the phrase is somewhere in `window`."""
        return float(self._session.run(None, {"audio": window[None]})[0][0])


class Spotter:
    """Runs the detector over a stream of audio. Calls `on_request(samples, delay)` once for each request.

    `samples` is the sound around the request, and `delay` is how long ago the request was spotted.
    """

    def __init__(self, score, threshold, on_request):
        self._score = score
        self._threshold = threshold
        self._on_request = on_request
        self._recent = np.zeros(int((WINDOW + AFTER) * RATE), np.float32)
        self._new = 0
        self._previous = 0.0
        self._wait = None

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
            if self._wait >= AFTER:
                self._on_request(self._recent.copy(), self._wait)
                self._wait = None
                self._previous = 0.0
                # Forget the phrase, so it is not spotted a second time.
                self._recent[:] = 0
            return
        window = self._recent[-int(WINDOW * RATE) :]
        score = self._score(window) if np.abs(window).max() > QUIET else 0.0
        # Two looks in a row must agree, which removes most false alarms.
        if min(score, self._previous) > self._threshold:
            self._wait = 0.0
        self._previous = score


class Listener:
    """Runs one audio source. All sources share one queue for working out the clip length."""

    def __init__(self, name, detector, threshold, jobs):
        self.name = name
        self._threshold = threshold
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
        spotter = Spotter(self._detector.score, self._threshold, self._heard)
        while True:
            try:
                spotter.feed(self._chunks.get(timeout=0.2))
            except queue.Empty:
                # Windows sends nothing at all while the call is silent, so fill the gap.
                spotter.feed(np.zeros(int(0.2 * RATE), np.float32))

    def _heard(self, samples, delay):
        self._jobs.put((self.name, samples, time.monotonic() - delay))


def handle_requests(recogniser, jobs, config, on_request):
    while True:
        source, samples, spoken_at = jobs.get()
        try:
            text = recogniser.text(samples)
        except Exception:
            log.exception("Could not work out the clip length, so using the usual one")
            text = ""
        seconds = requested_length(text, config.default_seconds, config.max_seconds)
        audio = wants_audio_only(text)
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
