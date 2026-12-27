"""Work out what kind of clip to make, and how long, from what the speech recogniser heard."""

import re

MIN_SECONDS = 10

_UNITS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


def _number(words):
    """Read the number at the start of `words`. Returns (value or None, words used)."""
    if not words:
        return None, 0
    first = words[0]
    if first.isdigit():
        return int(first), 1
    if first in _TENS:
        if len(words) > 1 and _UNITS.get(words[1], 10) < 10:
            return _TENS[first] + _UNITS[words[1]], 2
        return _TENS[first], 1
    if first in _UNITS:
        return _UNITS[first], 1
    return None, 0


def _length(words):
    """Read a length such as "thirty seconds" or "minute and a half" at the start of `words`."""
    text = " ".join(words)
    if re.match(r"half (a |of a )?minute\b", text):
        return 30
    if re.match(r"((a|one|1) )?minute and a half\b|(one|1) and a half minutes?\b", text):
        return 90
    if re.match(r"((a|whole|full) )*minute\b", text):
        return 60
    if re.match(r"(a )?couple (of )?min", text):
        return 120
    if re.match(r"(two|2) (and a half min|minutes and a half\b)", text):
        return 150
    value, used = _number(words)
    if value is None:
        return None
    unit = words[used] if used < len(words) else ""
    # "The last 30" means seconds.
    return value * 60 if unit.startswith("min") else value


def requested_length(text, default_seconds=30, max_seconds=180):
    """Return the clip length asked for in `text`, which may mix several voices.

    Only a length after "last" counts, because "thirty seconds left" is ordinary talk in a match.
    """
    words = re.findall(r"[a-z']+|\d+", text.lower().replace("-", " "))
    for i, word in enumerate(words):
        if word in {"last", "past"}:
            length = _length(words[i + 1 : i + 6])
            if length:
                return max(MIN_SECONDS, min(length, max_seconds))
    return default_seconds


def wants_audio_only(text):
    """Return whether `text` asks for just the voices, as in "clip the audio of the last minute"."""
    return re.search(r"\bclip\w*\b.*\baudio\b", text.lower()) is not None


def describe(seconds):
    """Say a length the way people do, such as "minute" or "2 minutes", to follow "the last"."""
    if seconds == 60:
        return "minute"
    return f"{seconds // 60} minutes" if seconds % 60 == 0 else f"{seconds} seconds"
