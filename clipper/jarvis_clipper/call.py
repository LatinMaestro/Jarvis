"""Work out whether this PC's user is in a Discord call, so clips from playing alone stay off Discord.

Windows knows which apps are using a microphone. Discord uses one only while you are in a call (or testing your mic in
its settings), so that is the sign to look for. Discord may let go of the mic while you are muted, so if it is still
playing sound, the answer is "maybe".
"""

import collections
import logging
import threading
import time

log = logging.getLogger(__name__)

DISCORD = {"discord.exe", "discordptb.exe", "discordcanary.exe"}
YES, MAYBE, NO = "yes", "maybe", "no"
LOOK_EVERY = 1.0
# A request counts as made in the call if you were in it at any moment from this long before to this long after.
BEFORE, AFTER = 3.0, 1.5
# Notification sounds and short videos end sooner than this. The sound of a call does not.
LONG_SOUND = 60.0

_PLAYING, _RECORDING = 0, 1  # Windows' EDataFlow.
_ACTIVE = 1  # The same value means a device is plugged in, and that an app's sound is running.


class CallWatch:
    """Keeps an eye on Discord in the background, and remembers the last minute."""

    def __init__(self, look=None):
        self._look = look or discord_audio
        self._seen = collections.deque(maxlen=60)  # (time, state or None if Windows would not say)
        self._sound_since = None
        self._failed = False

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="call-watch").start()

    def _run(self):
        while True:
            self.look(time.monotonic())
            time.sleep(LOOK_EVERY)

    def look(self, now):
        try:
            recording, playing = self._look()
        except Exception as error:
            if not self._failed:
                log.warning("Cannot tell whether you are in a Discord call, so clips stay in the folder: %s", error)
            self._failed = True
            self._sound_since = None
            self._seen.append((now, None))
            return
        self._failed = False
        self._sound_since = (self._sound_since or now) if playing else None
        self._seen.append((now, YES if recording else MAYBE if playing else NO))

    def now(self):
        """The latest state: YES, MAYBE, NO, or None if it is not known."""
        return self._seen[-1][1] if self._seen else None

    def was_in_call(self, moment, source="mic"):
        """Return YES, MAYBE or NO for a request heard at `moment`, from the "mic" or from the "call"."""
        states = {state for at, state in tuple(self._seen) if moment - BEFORE <= at <= moment + AFTER}
        if YES in states:
            return YES
        since = self._sound_since
        if source == "call" and MAYBE in states and since is not None and moment - since >= LONG_SOUND:
            return YES  # You are muted, and someone else in the call asked.
        # Hearing a request from Discord when it seems to be silent makes no sense, so do not trust that.
        return NO if states == {NO} and source != "call" else MAYBE


def discord_audio():
    """Return (is Discord using a mic, is Discord playing sound), across every audio device."""
    import comtypes
    from pycaw.api.audiopolicy import IAudioSessionControl2, IAudioSessionManager2
    from pycaw.utils import AudioUtilities

    comtypes.CoInitialize()  # Needed once in each thread. Repeating it is harmless.
    devices = AudioUtilities.GetDeviceEnumerator()

    def running(direction):
        found = devices.EnumAudioEndpoints(direction, _ACTIVE)
        for number in range(found.GetCount()):
            activated = found.Item(number).Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None)
            sessions = activated.QueryInterface(IAudioSessionManager2).GetSessionEnumerator()
            for index in range(sessions.GetCount()):
                session = sessions.GetSession(index).QueryInterface(IAudioSessionControl2)
                if session.GetState() == _ACTIVE and is_discord(session.GetProcessId()):
                    return True
        return False

    return running(_RECORDING), running(_PLAYING)


def is_discord(pid):
    import psutil

    try:
        return psutil.Process(pid).name().lower() in DISCORD
    except psutil.Error:
        return False
