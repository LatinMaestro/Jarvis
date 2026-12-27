"""Hear the Discord call and the mic, and recognise clip requests. Everything runs on this PC."""

import logging
import queue
import tarfile
import threading
import time
import urllib.request
from collections import deque

import numpy as np

from .config import MODELS_DIR
from .phrases import parse_request

log = logging.getLogger(__name__)

RATE = 16000
WINDOW = 512  # Samples per voice-detector step (32 ms).
END_SILENCE = 0.4
MAX_SEGMENT = 8.0
OVERLAP = 3.0
_RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"


def download_models(name):
    MODELS_DIR.mkdir(exist_ok=True)
    vad = MODELS_DIR / "silero_vad.onnx"
    if not vad.exists():
        _download("silero_vad.onnx", vad)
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


def voice_detector():
    import sherpa_onnx

    config = sherpa_onnx.VadModelConfig()
    config.silero_vad.model = str(MODELS_DIR / "silero_vad.onnx")
    config.silero_vad.min_silence_duration = 0.1
    config.sample_rate = RATE
    vad = sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=30)

    def is_speech(window):
        vad.accept_waveform(window)
        speaking = vad.is_speech_detected()
        while not vad.empty():
            vad.pop()
        return speaking

    return is_speech


class Segmenter:
    """Split a stream of audio into utterances. Calls `on_segment(samples, was_cut_short)`."""

    def __init__(self, is_speech, on_segment):
        self._is_speech = is_speech
        self._on_segment = on_segment
        self._pending = np.zeros(0, np.float32)
        self._before = deque(maxlen=int(0.5 * RATE / WINDOW))
        self._current = []
        self._silence = 0.0

    def feed(self, samples):
        self._pending = np.concatenate([self._pending, samples])
        while len(self._pending) >= WINDOW:
            window, self._pending = self._pending[:WINDOW], self._pending[WINDOW:]
            self._step(window)

    def _step(self, window):
        speaking = self._is_speech(window)
        if not self._current:
            if not speaking:
                self._before.append(window)
                return
            self._current = list(self._before)
            self._before.clear()
        self._current.append(window)
        self._silence = 0.0 if speaking else self._silence + WINDOW / RATE
        if self._silence >= END_SILENCE:
            self._on_segment(np.concatenate(self._current), False)
            self._current = []
            self._silence = 0.0
        elif len(self._current) * WINDOW >= MAX_SEGMENT * RATE:
            # Nobody has paused. Hand this over, but keep the end so a request is never split in two.
            self._on_segment(np.concatenate(self._current), True)
            self._current = self._current[-int(OVERLAP * RATE / WINDOW):]


def request_in(text, cut_short, default_seconds, max_seconds):
    if cut_short:
        # The last few words are heard again in the next segment, when the whole sentence is there.
        text = " ".join(text.split()[:-6])
    return parse_request(text, default_seconds, max_seconds)


class Listener:
    """Runs one audio source. Recognition for all sources shares one queue and one thread."""

    def __init__(self, name, jobs):
        self.name = name
        self._chunks = queue.Queue(maxsize=500)
        self._jobs = jobs
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True, name=f"listen-{self.name}").start()

    def stop(self):
        self._stop.set()

    def push(self, samples):
        """Called from the audio thread, so it must never block."""
        try:
            self._chunks.put_nowait(samples)
        except queue.Full:
            pass

    def _run(self):
        segmenter = Segmenter(voice_detector(), self._segment)
        while not self._stop.is_set():
            try:
                segmenter.feed(self._chunks.get(timeout=0.2))
            except queue.Empty:
                # Windows sends nothing at all while the call is silent, so fill the gap.
                segmenter.feed(np.zeros(int(0.2 * RATE), np.float32))

    def _segment(self, samples, cut_short):
        spoken_at = time.monotonic() - (0 if cut_short else END_SILENCE)
        try:
            self._jobs.put_nowait((self.name, samples, cut_short, spoken_at))
        except queue.Full:
            log.warning("Speech recognition is falling behind. Try speech_model = \"base.en\" in config.toml.")


def recognise_forever(recogniser, jobs, config, on_request):
    while True:
        source, samples, cut_short, spoken_at = jobs.get()
        try:
            text = recogniser.text(samples)
            seconds = request_in(text, cut_short, config.default_seconds, config.max_seconds)
            if seconds:
                log.info("Heard a clip request: last %s seconds", seconds)
                on_request(seconds, spoken_at)
        except Exception:
            log.exception("Speech recognition failed on one sentence")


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

    names = {"discord.exe", "discordptb.exe", "discordcanary.exe"}
    for process in psutil.process_iter(["name"]):
        try:
            if (process.info["name"] or "").lower() in names:
                parent = process.parent()
                if parent is None or parent.name().lower() not in names:
                    return process.pid
        except psutil.Error:
            continue
    return None


def open_mic(listener):
    import sounddevice

    def callback(data, _frames, _time, _status):
        listener.push(data[:, 0].copy())

    # "auto_convert" lets Windows change the rate, since most mics do not offer 16 kHz.
    settings = sounddevice.WasapiSettings(auto_convert=True)
    device = next(api["default_input_device"] for api in sounddevice.query_hostapis() if "WASAPI" in api["name"])
    stream = sounddevice.InputStream(
        samplerate=RATE, channels=1, dtype="float32", device=device, callback=callback, extra_settings=settings
    )
    stream.start()
    return stream
