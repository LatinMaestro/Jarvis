"""Turn what the speech recogniser heard into a clip length."""

import re

DEFAULT_SECONDS = 30
MIN_SECONDS = 10
MAX_SECONDS = 120

# Spellings the recogniser produces for "clip".
_CLIP = {
    "clip", "clips", "clipped", "clipping", "clipper", "click", "clicked", "cliff", "klip", "flip", "flipped", "slip",
    "clit", "script", "crypt",
}
# Only these may sit between "Jarvis" and "clip", so "Jarvis didn't clip that" is ignored.
_FILLER = {
    "please", "can", "could", "would", "will", "you", "hey", "yo", "oi", "mate", "bro", "just", "quick", "quickly",
    "go", "and", "uh", "um", "er", "ah", "to", "now", "ok", "okay",
}

_UNITS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


# Ordinary words that would otherwise pass as "Jarvis".
_NOT_WAKE = {"divers", "diver's", "dives", "drivers", "driver's", "drives", "gives", "doves"}


def _sounds_like_jarvis(word):
    """True for "Jarvis" and its usual mishearings, such as Jevis, Dervis or Travis.

    It reduces the word to its consonants, treating j/g/d and v/b/f/w as the same sound.
    """
    if word in _NOT_WAKE:
        return False
    word = re.sub(r"^tr", "j", word.replace("'", ""))
    if not word or word[0] not in "jgd":
        return False
    rest = re.sub(r"[aeiouyr]", "", word[1:]).translate(str.maketrans("bfwzc", "vvvss"))
    return re.fullmatch(r"v+s+", rest) is not None


def _after_wake(words, i):
    """If "Jarvis" is heard at `i`, return the index after it. It is sometimes split in two ("drove us")."""
    if _sounds_like_jarvis(words[i]):
        return i + 1
    if i + 1 < len(words) and words[i + 1] in {"is", "us", "as", "his", "this"} and _sounds_like_jarvis(words[i] + "s"):
        return i + 2
    return None


def _words(text):
    text = text.lower().replace("\u2019", "'").replace("-", " ")
    # "Jarvis clip" said quickly is regularly transcribed as "JavaScript".
    text = text.replace("javascript", "jarvis clip")
    return re.findall(r"[a-z']+|\d+", text)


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
    """Find a length such as "last thirty seconds" or "last minute and a half"."""
    text = " ".join(words)
    if re.search(r"\bhalf (a |of a )?minute\b", text):
        return 30
    if re.search(r"\b(a|one|1|last) minute and a half\b|\b(one|1) and a half minutes?\b", text):
        return 90
    for i in range(len(words)):
        value, used = _number(words[i:])
        if value is None:
            continue
        unit = words[i + used] if i + used < len(words) else ""
        if unit.startswith("min"):
            return value * 60
        # "clip the last 30" means seconds. A number with no "last" and no unit is ordinary speech.
        if unit.startswith("sec") or (i > 0 and words[i - 1] in {"last", "past"}):
            return value
    if re.search(r"\b(last|past|a|whole) minute\b", text):
        return 60
    return None


def parse_request(text, default_seconds=DEFAULT_SECONDS, max_seconds=MAX_SECONDS):
    """Return the clip length in seconds, or None if `text` is not a clip request."""
    words = _words(text)
    for i in range(len(words)):
        j = _after_wake(words, i)
        if j is None:
            continue
        while j < len(words) and words[j] in _FILLER:
            j += 1
        if j >= len(words):
            continue
        rest = words[j + 1 : j + 13]
        length = _length(rest)
        # "clip" is a short word and is often misheard. "Jarvis could the last 30 seconds" still counts.
        misheard = rest[:2] == ["the", "last"] and length is not None
        if words[j] in _CLIP or misheard:
            return max(MIN_SECONDS, min(length or default_seconds, max_seconds))
    return None
