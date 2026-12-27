"""Wording shared by messages."""


def describe(seconds):
    """Say a length the way people do, such as "minute" or "2 minutes", to follow "the last"."""
    if seconds == 60:
        return "minute"
    return f"{seconds // 60} minutes" if seconds % 60 == 0 else f"{seconds} seconds"
