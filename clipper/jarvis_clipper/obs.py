"""A small client for OBS's built-in WebSocket server, plus the one-time OBS setup."""

import base64
import hashlib
import json
import threading
import time
import uuid
from pathlib import Path

import websocket

PROFILE = "Jarvis Clips"
SCENE = "Marvel Rivals"
_REPLAY_EVENTS = 1 << 6  # "Outputs" event group, which includes ReplayBufferSaved.


class ObsError(Exception):
    pass


class ObsRefused(ObsError):
    """OBS understood the request but would not do it."""


class Obs:
    def __init__(self, port, password, host="127.0.0.1"):
        self._url = f"ws://{host}:{port}"
        self._password = password
        self._ws = None
        self._lock = threading.RLock()

    def connect(self):
        try:
            self._ws = websocket.create_connection(self._url, timeout=10)
            hello = self._receive()["d"]
            identify = {"rpcVersion": 1, "eventSubscriptions": _REPLAY_EVENTS}
            if "authentication" in hello:
                salt, challenge = hello["authentication"]["salt"], hello["authentication"]["challenge"]
                secret = _digest(self._password + salt)
                identify["authentication"] = _digest(secret + challenge)
            self._ws.send(json.dumps({"op": 1, "d": identify}))
            self._receive()
        except (OSError, websocket.WebSocketException) as error:
            self.close()
            raise ObsError("Cannot reach OBS. Is it open?") from error

    def close(self):
        if self._ws:
            self._ws.close()
        self._ws = None

    def _receive(self):
        message = self._ws.recv()
        if not message:
            raise websocket.WebSocketConnectionClosedException("OBS closed the connection")
        return json.loads(message)

    def call(self, request, data=None, wait_for_event=None):
        """Send a request. With `wait_for_event`, return that event's data instead of the response."""
        with self._lock:
            if self._ws is None:
                self.connect()
            request_id = uuid.uuid4().hex
            response = event = None
            try:
                self._ws.send(
                    json.dumps(
                        {"op": 6, "d": {"requestType": request, "requestId": request_id, "requestData": data or {}}}
                    )
                )
                deadline = time.monotonic() + 15
                while response is None or (wait_for_event and event is None):
                    if time.monotonic() > deadline:
                        raise ObsError(f"OBS did not finish {request} in time.")
                    message = self._receive()
                    body = message["d"]
                    if message["op"] == 7 and body["requestId"] == request_id:
                        status = body["requestStatus"]
                        if not status["result"]:
                            raise ObsRefused(f"OBS refused {request}: {status.get('comment', status['code'])}")
                        response = body.get("responseData") or {}
                    elif message["op"] == 5 and body["eventType"] == wait_for_event:
                        event = body.get("eventData") or {}
            except (OSError, websocket.WebSocketException) as error:
                self.close()
                raise ObsError("Lost the connection to OBS.") from error
            return event if wait_for_event else response

    def replay_active(self):
        try:
            return self.call("GetReplayBufferStatus")["outputActive"]
        except ObsRefused:
            return False  # The current profile has no replay buffer.

    def recording(self):
        return self.call("GetRecordStatus")["outputActive"]

    def start_full_recording(self):
        """Record the whole session to one file. Leaves a recording that is already running alone."""
        if self.recording():
            return
        self.call("StartRecord")
        for _ in range(40):
            if self.recording():
                return
            time.sleep(0.25)
        raise ObsError("OBS could not start recording. Check for an error message in OBS.")

    def stop_full_recording(self):
        """Stop recording and return the finished file's path."""
        return self.call("StopRecord")["outputPath"]

    def recording_position(self):
        """Return (file, seconds into it) for this moment of the full recording, or None if it is not running."""
        status = self.call("GetRecordStatus")
        if not status["outputActive"]:
            return None
        folder = Path(self.call("GetRecordDirectory")["recordDirectory"])
        files = [file for file in folder.glob("*.mkv") if not file.name.startswith("Replay")]
        if not files:
            return None
        # OBS names files after the time they started, so the newest sorts last.
        return max(files), status["outputDuration"] / 1000

    def ensure_replay(self):
        """Make sure our profile is active and the replay buffer is running. Safe to call repeatedly."""
        if self.replay_active():
            return
        if self.recording() and self.call("GetProfileList")["currentProfileName"] != PROFILE:
            raise ObsError("OBS is already recording with another profile. Stop that recording and it will switch over.")
        for kind, current in (("SceneCollection", "sceneCollection"), ("Profile", "profile")):
            listing = self.call(f"Get{kind}List")
            if PROFILE not in listing[f"{current}s"]:
                raise ObsError("OBS is not set up for clips yet. Run setup.bat.")
            if listing[f"current{kind}Name"] != PROFILE:
                self.call(f"SetCurrent{kind}", {f"{current}Name": PROFILE})
                time.sleep(2)
        self.call("StartReplayBuffer")
        for _ in range(20):
            if self.replay_active():
                return
            time.sleep(0.25)
        raise ObsError("OBS could not start its replay buffer. Check for an error message in OBS.")

    def save_replay(self):
        """Write the replay buffer to disk and return the file's path."""
        return self.call("SaveReplayBuffer", wait_for_event="ReplayBufferSaved")["savedReplayPath"]


def _digest(text):
    return base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def set_up(obs, buffer_seconds, encoder, folder, use_mic=True):
    """Create a separate OBS profile and scene collection. The user's existing ones are left alone."""
    for status in ("GetStreamStatus", "GetRecordStatus"):
        if obs.call(status)["outputActive"]:
            raise ObsError("OBS is streaming or recording. Stop that first, then run setup again.")
    if obs.replay_active():
        obs.call("StopReplayBuffer")
        time.sleep(2)

    profiles = obs.call("GetProfileList")
    if PROFILE not in profiles["profiles"]:
        obs.call("CreateProfile", {"profileName": PROFILE})
    elif profiles["currentProfileName"] != PROFILE:
        obs.call("SetCurrentProfile", {"profileName": PROFILE})
    time.sleep(2)
    settings = {
        ("Output", "Mode"): "Simple",
        ("SimpleOutput", "FilePath"): folder,
        ("SimpleOutput", "RecQuality"): "Small",
        ("SimpleOutput", "RecEncoder"): encoder,
        ("SimpleOutput", "RecFormat2"): "mkv",
        ("SimpleOutput", "RecRB"): "true",
        ("SimpleOutput", "RecRBTime"): str(buffer_seconds),
        ("SimpleOutput", "RecRBSize"): "2048",
        ("SimpleOutput", "RecRBPrefix"): "Replay",
        ("SimpleOutput", "RecTracks"): "3",  # Tracks 1 and 2, as a bit for each.
        ("Output", "FilenameFormatting"): "%CCYY-%MM-%DD %hh-%mm-%ss",
    }
    for (category, name), value in settings.items():
        obs.call(
            "SetProfileParameter",
            {"parameterCategory": category, "parameterName": name, "parameterValue": value},
        )
    obs.call(
        "SetVideoSettings",
        {"baseWidth": 1920, "baseHeight": 1080, "outputWidth": 1920, "outputHeight": 1080,
         "fpsNumerator": 60, "fpsDenominator": 1},
    )
    # OBS only builds its outputs from these settings when the profile is loaded, so leave it and come back.
    other = next((name for name in obs.call("GetProfileList")["profiles"] if name != PROFILE), None)
    if other is None:
        raise ObsError("OBS needs one more profile besides Jarvis Clips. Add one in OBS under Profile > New.")
    for name in (other, PROFILE):
        obs.call("SetCurrentProfile", {"profileName": name})
        time.sleep(2)

    collections = obs.call("GetSceneCollectionList")
    if PROFILE not in collections["sceneCollections"]:
        obs.call("CreateSceneCollection", {"sceneCollectionName": PROFILE})
    elif collections["currentSceneCollectionName"] != PROFILE:
        obs.call("SetCurrentSceneCollection", {"sceneCollectionName": PROFILE})
    time.sleep(2)
    if SCENE not in [scene["sceneName"] for scene in obs.call("GetSceneList")["scenes"]]:
        obs.call("CreateScene", {"sceneName": SCENE})
    obs.call("SetCurrentProgramScene", {"sceneName": SCENE})

    # Desktop audio would record the game and the call a second time.
    special = obs.call("GetSpecialInputs")
    for name in (special.get("desktop1"), special.get("desktop2")):
        if name:
            obs.call("SetInputMute", {"inputName": name, "inputMuted": True})
    if special.get("mic1"):
        obs.call("SetInputMute", {"inputName": special["mic1"], "inputMuted": not use_mic})

    add_windows_inputs(obs, need_mic=use_mic and not special.get("mic1"))
    separate_voices(obs)


def separate_voices(obs):
    """Put everything on track 1, and only the call and the mic on track 2, so voices can be clipped without the game."""
    for source in obs.call("GetInputList")["inputs"]:
        name = source["inputName"]
        tracks = {str(number): number == 1 or (number == 2 and name != "Rivals sound") for number in range(1, 7)}
        try:
            obs.call("SetInputAudioTracks", {"inputName": name, "inputAudioTracks": tracks})
        except ObsRefused:
            pass  # This source has no sound.


# OBS names a window "title:class:program". Priority 2 matches on the program, whatever the title says.
_GAME_WINDOW = "Marvel Rivals:UnrealWindow:Marvel-Win64-Shipping.exe"
_DISCORD_WINDOW = "Discord:Chrome_WidgetWin_1:Discord.exe"


def add_windows_inputs(obs, need_mic):
    _input(obs, "Rivals picture", "game_capture", {"capture_mode": "window", "window": _GAME_WINDOW, "priority": 2})
    _input(obs, "Rivals sound", "wasapi_process_output_capture", {"window": _GAME_WINDOW, "priority": 2})
    _input(obs, "Discord call", "wasapi_process_output_capture", {"window": _DISCORD_WINDOW, "priority": 2})
    if need_mic:
        _input(obs, "My mic", "wasapi_input_capture", {"device_id": "default"})

    # If the game or Discord is open, use the exact window OBS sees rather than the usual name.
    for name, wanted in (("Rivals picture", "marvel"), ("Rivals sound", "marvel"), ("Discord call", "discord.exe")):
        items = obs.call("GetInputPropertiesListPropertyItems", {"inputName": name, "propertyName": "window"})
        for item in items["propertyItems"]:
            value = str(item["itemValue"])
            program = value.rsplit(":", 1)[-1].lower()
            if wanted in program and "launcher" not in program:
                obs.call("SetInputSettings", {"inputName": name, "inputSettings": {"window": value}})
                break

    # Fit the game to the canvas, whatever resolution it runs at.
    item = obs.call("GetSceneItemId", {"sceneName": SCENE, "sourceName": "Rivals picture"})["sceneItemId"]
    obs.call(
        "SetSceneItemTransform",
        {"sceneName": SCENE, "sceneItemId": item,
         "sceneItemTransform": {"boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsWidth": 1920, "boundsHeight": 1080,
                                "positionX": 0, "positionY": 0}},
    )


def _input(obs, name, kind, settings):
    existing = [item["inputName"] for item in obs.call("GetInputList")["inputs"]]
    if name in existing:
        obs.call("SetInputSettings", {"inputName": name, "inputSettings": settings})
    else:
        obs.call(
            "CreateInput",
            {"sceneName": SCENE, "inputName": name, "inputKind": kind, "inputSettings": settings},
        )
