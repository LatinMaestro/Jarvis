"""Keep each night's clips together and join them into one video at the end."""

import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import video

# A night runs until 8am, so a session that goes past midnight stays in one folder.
_NIGHT_ENDS_HOUR = 8
_CLIP_NAME = "Rivals %Y-%m-%d %H-%M-%S"
_RECORD = "night-video.json"
_REQUESTS = "requests.jsonl"


def folder_for(root, moment):
    """The folder of the night that `moment` (seconds since 1970) belongs to."""
    night = datetime.fromtimestamp(moment) - timedelta(hours=_NIGHT_ENDS_HOUR)
    return Path(root) / f"{night:%Y-%m-%d}"


def clip_name(end, audio=False):
    # A different start to the name keeps audio clips out of the night's video.
    name = "Voices" + _CLIP_NAME.removeprefix("Rivals") + ".mp3" if audio else _CLIP_NAME + ".mp4"
    return time.strftime(name, time.localtime(end))


def save_clip(source, start, length, clip):
    """Cut a clip out of an OBS recording. An .mp3 gets only the voices."""
    cut = video.voices_only if clip.suffix == ".mp3" else video.full_quality
    cut(source, start, length, clip)


def clips_in(folder):
    return sorted(folder.glob("Rivals ????-??-?? ??-??-??.mp4"))


def latest(root):
    """The most recent night with clips, or None."""
    nights = [f for f in Path(root).glob("*")
              if re.fullmatch(r"\d{4}-\d\d-\d\d", f.name) and (clips_in(f) or _missing(f))]
    return max(nights, default=None)


def note_request(clip, seconds, recording, end):
    """Write down where in the full recording a clip is, in case saving it live fails."""
    _note(clip, {"seconds": seconds, "recording": str(recording), "end": end})


def note_saved(clip):
    """The clip exists, so if it is missing later, someone deleted it on purpose."""
    _note(clip, {"saved": True})


def note_shared(clip):
    """The clip was made in a Discord call, so it may be shared there."""
    _note(clip, {"shared": True})


def is_shared(folder):
    """Whether any of the night's clips were made in a Discord call."""
    names = {clip.name for clip in clips_in(folder)}
    return any(note.get("shared") for name, note in _notes(folder).items() if name in names)


def _note(clip, facts):
    with open(clip.parent / _REQUESTS, "a", encoding="utf-8") as file:
        file.write(json.dumps({"clip": clip.name, **facts}) + "\n")


def _notes(folder):
    """Return {clip name: everything written down about it}."""
    try:
        lines = (folder / _REQUESTS).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    requests = {}
    for line in lines:
        note = json.loads(line)
        requests.setdefault(note["clip"], {}).update(note)
    return requests


def _missing(folder):
    """The notes of requests that never became a clip."""
    return {name: note for name, note in _notes(folder).items() if "end" in note and not note.get("saved")}


def rescue_missing(folder, say=print):
    """Cut any clip that could not be saved live out of the full recording."""
    for name, note in _missing(folder).items():
        start = max(0.0, note["end"] - note["seconds"])
        try:
            save_clip(note["recording"], start, note["end"] - start, folder / name)
            video.duration(folder / name)
        except video.VideoError as error:
            (folder / name).unlink(missing_ok=True)
            say(f"Could not rescue {name} from the full recording. {error}")
        else:
            note_saved(folder / name)
            say(f"Rescued {name} from the full recording.")


def title(folder):
    night = datetime.strptime(folder.name, "%Y-%m-%d")
    return f"Rivals league night, {night.day} {night:%B %Y}"


def without_repeats(clips):
    """Return (clip, start, length) for each clip, leaving out footage that the clip before it already showed.

    `clips` is a list of (path, length). Each name says when the clip ends.
    """
    parts = []
    shown_until = float("-inf")
    for path, length in clips:
        end = datetime.strptime(path.stem, _CLIP_NAME).timestamp()
        start = min(length, max(0.0, shown_until - (end - length)))
        shown_until = max(shown_until, end)
        if length - start >= 1:
            parts.append((path, start, length - start))
    return parts


def make_video(folder, say=print):
    """Join the night's clips in order. Returns the video's path, reusing it if nothing has changed."""
    clips = clips_in(folder)
    names = [clip.name for clip in clips]
    target = folder / f"Full night {folder.name}.mp4"
    if target.exists() and _read(folder).get("clips") == names:
        return target
    readable = []
    for clip in clips:
        try:
            readable.append((clip, video.duration(clip)))
        except video.VideoError:
            say(f"Leaving out {clip.name}, because it cannot be read.")
    parts = without_repeats(readable)
    if not parts:
        raise video.VideoError("None of the night's clips can be read.")
    video.join(parts, target, lambda number: say(f"Preparing clip {number} of {len(parts)}..."))
    _write(folder, {"clips": names})
    return target


def uploaded_link(folder):
    """The YouTube link, if this night's current video is already up."""
    record = _read(folder)
    return record.get("link") if record.get("clips") == [clip.name for clip in clips_in(folder)] else None


def remember_link(folder, link):
    _write(folder, {**_read(folder), "link": link})


def _read(folder):
    try:
        return json.loads((folder / _RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(folder, record):
    (folder / _RECORD).write_text(json.dumps(record, indent=1), encoding="utf-8")
