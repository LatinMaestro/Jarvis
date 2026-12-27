"""Checks the parts that only exist on Windows, using a stand-in program named Discord.exe and a virtual sound card."""

import os
import queue
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from jarvis_clipper import call, config, speech

STAND_IN = """
import sys, time, wave
import numpy as np, sounddevice as sd
wasapi = next(a for a in sd.query_hostapis() if "WASAPI" in a["name"])
extra = sd.WasapiSettings(auto_convert=True)
if "record" in sys.argv:
    mic = sd.InputStream(samplerate=48000, channels=1, device=wasapi["default_input_device"], extra_settings=extra)
    mic.start()
if "play" in sys.argv:
    with wave.open("tests/request.wav") as f:
        rate = f.getframerate()
        sound = np.frombuffer(f.readframes(f.getnframes()), np.int16).astype(np.float32) / 32768
    sound = np.concatenate([np.zeros(rate * 3, np.float32), sound, np.zeros(rate * 6, np.float32)])
    out = sd.OutputStream(samplerate=rate, channels=1, device=wasapi["default_output_device"], extra_settings=extra)
    out.start()
print("ready", flush=True)
if "play" in sys.argv:
    out.write(sound[:, None])
time.sleep(60)
"""


@unittest.skipUnless(sys.platform == "win32", "needs Windows")
class WindowsSoundTests(unittest.TestCase):
    def setUp(self):
        import sounddevice

        try:
            sounddevice.query_devices(kind="input")
        except (sounddevice.PortAudioError, ValueError):
            if os.environ.get("NEEDS_SOUND"):
                raise
            self.skipTest("this PC has no sound card")
        if speech.discord_pid():
            self.skipTest("the real Discord is running")

    def discord(self, *does):
        real = Path(getattr(sys, "_base_executable", sys.executable))
        fake = real.with_name("Discord.exe")
        if not fake.exists():
            shutil.copy(real, fake)
        process = subprocess.Popen([fake, "-c", STAND_IN, *does], stdout=subprocess.PIPE, text=True,
                                   env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})

        def stop():
            process.kill()
            process.wait()
            process.stdout.close()

        self.addCleanup(stop)
        self.assertEqual(process.stdout.readline().strip(), "ready")
        time.sleep(1)
        return stop

    def test_sees_when_discord_uses_the_mic(self):
        self.assertEqual(call.discord_audio(), (False, False))
        leave = self.discord("record")
        self.assertEqual(call.discord_audio(), (True, False))
        leave()
        time.sleep(1)
        self.assertEqual(call.discord_audio(), (False, False))

    def test_sees_when_discord_only_plays_sound(self):
        self.discord("play")
        self.assertEqual(call.discord_audio(), (False, True))

    def test_hears_a_request_from_discord_and_from_the_mic(self):
        jobs, detector = queue.Queue(), speech.Detector()
        listeners = {name: speech.Listener(name, detector, config.Config().sensitivity_threshold, jobs)
                     for name in ("call", "mic")}
        for listener in listeners.values():
            listener.start()
        mic, discord = speech.Mic(listeners["mic"]), speech.DiscordCall(listeners["call"])
        mic.check()  # The virtual sound card feeds whatever is played back in as the mic.
        self.assertFalse(discord.check())
        self.discord("play")
        self.assertTrue(discord.check())
        heard = []
        for _ in range(2):
            try:
                heard.append(jobs.get(timeout=20)[0])
            except queue.Empty:
                break
        self.assertEqual(sorted(heard), ["call", "mic"])
        mic.check()


if __name__ == "__main__":
    unittest.main()
