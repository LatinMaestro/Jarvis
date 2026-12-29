"""Make a clip longer, or make one from a time that the person types, before the clips are joined."""

import re
import sys
from pathlib import Path

from make_clips import (LAST_CLIPS, Clip, Problem, choose_recordings, clip_name, clip_time, clips_folder, clock, cut, probe,
                        remember)

VIDEOS = (".mkv", ".mp4", ".mov", ".flv", ".ts", ".m4v")
SECONDS = {"h": 3600, "m": 60, "s": 1}


def parse_time(text, alone=None):
    """Read "46:41", "1:05:13", "46m 41s" or "1 min" as seconds. A number on its own is in `alone` units, if given."""
    text = text.strip().lower()
    if re.fullmatch(r"\d+(:\d{1,2}){1,2}", text):
        total = 0
        for part in text.split(":"):
            total = total * 60 + int(part)
        return total
    if re.fullmatch(r"\d+", text):
        return int(text) * SECONDS[alone] if alone else None
    if re.fullmatch(r"(\d+\s*(h|m|s)[a-z]*[\s,]*)+", text):
        return sum(int(number) * SECONDS[unit] for number, unit in re.findall(r"(\d+)\s*(h|m|s)", text))
    return None


def find_recording(folder):
    """The recording that a folder of clips was made from, which is next to it."""
    stem = folder.name.removesuffix(" clips")
    for suffix in VIDEOS:
        recording = folder.with_name(stem + suffix)
        if stem != folder.name and recording.is_file():
            return recording
    raise Problem(f"The recording for these clips is not next to their folder any more: {folder}")


def list_clips(folder):
    return sorted((clip for clip in folder.glob("Clip *.mp4") if clip_time(clip) is not None), key=clip_time)


def replace_clip(recording, clip, target):
    """Cut a clip, and only put it in place of an old one once it is finished."""
    unfinished = target.with_name(f"Unfinished {target.name}")
    try:
        cut(recording, clip, unfinished)
        unfinished.replace(target)
    except PermissionError:
        raise Problem(f"{target.name} is open in another program. Close it and try again.") from None
    finally:
        unfinished.unlink(missing_ok=True)


def lengthen(recording, video, before, after):
    """Add seconds to the start and end of a clip, by cutting it from the recording again. Returns the new clip."""
    end = clip_time(video)
    # The time in the name leaves out the part of a second, so go one second further to keep all of the old clip.
    clip = Clip(max(0, end - probe(video)[0] - before), min(probe(recording)[0], end + after + 1), False)
    target = video.with_name(video.name.replace(clock(end), clock(min(end + after, clip.end))))
    for old in (video, video.with_suffix(".mp3")):
        if old.exists():
            replace_clip(recording, clip, old)
            old.rename(target.with_suffix(old.suffix))
    return target


def add_clip(recording, end, seconds):
    """Make a clip of the seconds before a time in the recording. Returns the new clip."""
    length, _ = probe(recording)
    if not 0 < end <= length:
        raise Problem(f"The recording is {clock(length)} long, so it has no {clock(end)}.")
    folder = clips_folder(recording)
    folder.mkdir(exist_ok=True)
    numbers = [int(found[1]) for clip in folder.glob("Clip *") if (found := re.match(r"Clip (\d+)", clip.name))]
    target = folder / f"{clip_name(max(numbers, default=0) + 1, end)}.mp4"
    replace_clip(recording, Clip(max(0, end - seconds), end, False), target)
    return target


def ask(question, read, usual=None):
    """Ask until the answer makes sense. Returns `usual` if the person only presses Enter."""
    while True:
        text = input(question).strip()
        if not text:
            return usual
        answer = read(text)
        if answer is not None:
            return answer
        print("  Sorry, I did not get that. Please try again.")


def choice(count):
    return lambda text: int(text) if text.isdecimal() and 1 <= int(text) <= count else None


def ask_to_lengthen(recording):
    clips = list_clips(clips_folder(recording))
    if not clips:
        print("  There are no clips yet.")
        return
    print()
    for number, clip in enumerate(clips, 1):
        print(f"  {number}. {clip.stem} ({probe(clip)[0]:.0f} seconds)")
    number = ask("\nWhich one? Type its number from this list, or press Enter to go back: ", choice(len(clips)))
    if number is None:
        return
    before = ask("How many seconds to add before it starts? (Enter for 15): ", lambda text: parse_time(text, "s"), 15)
    after = ask("How many seconds to add after it ends? (Enter for 0): ", lambda text: parse_time(text, "s"), 0)
    clip = lengthen(recording, clips[number - 1], before, after)
    print(f"  Done. {clip.stem} is now {probe(clip)[0]:.0f} seconds.")


def ask_to_add(recording):
    end = ask("\nWhere should the clip end? Type the time in the recording, like 46:41 or 1:05:13: ", parse_time)
    if end is None:
        return
    seconds = ask("How far back should it go? Like 30 or 1 min (Enter for 30 seconds): ",
                  lambda text: parse_time(text, "s") or None, 30)
    clip = add_clip(recording, end, seconds)
    remember([clip.parent], add=True)
    print(f"  Done. Made {clip.stem} ({probe(clip)[0]:.0f} seconds).")


def pick_recording(names):
    """The recording that was dragged on, or whose clips were made last, or that the person picks."""
    if not names and LAST_CLIPS.exists():
        names = [name for name in LAST_CLIPS.read_text(encoding="utf-8").splitlines() if Path(name).is_dir()]
    names = names or choose_recordings()
    if not names:
        raise Problem("No recording was chosen.")
    recordings = [find_recording(path) if path.is_dir() else path for path in (Path(name).resolve() for name in names)]
    if len(recordings) == 1:
        return recordings[0]
    print()
    for number, recording in enumerate(recordings, 1):
        print(f"  {number}. {recording.name}")
    return recordings[ask("\nWhich recording? Type its number (Enter for 1): ", choice(len(recordings)), 1) - 1]


def main():
    try:
        recording = pick_recording(sys.argv[1:])
        while True:
            print(f"\n{recording.name} ({clock(probe(recording)[0])})")
            print("  1. Make a clip longer")
            print("  2. Make a new clip from a time in the recording")
            print("  3. Pick a different recording")
            task = ask("\nType 1, 2 or 3, or press Enter when you are finished: ", choice(3))
            if task is None:
                break
            try:
                if task == 3:
                    recording = pick_recording(choose_recordings() or [recording])
                else:
                    (ask_to_lengthen, ask_to_add)[task - 1](recording)
            except (Problem, OSError) as error:
                print(f"\n  {error}")
    except EOFError:
        pass
    except (Problem, OSError) as error:
        print(f"\n  {error}")
        return 1
    print('\nOpen "Join clips" to make one video of the clips. If you already did, open it again to include the changes.')
    return 0


if __name__ == "__main__":
    sys.exit(main())
