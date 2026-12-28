"""Save the sound of a recording as small files, so that the listening can be tuned to the group's real voices."""

import subprocess
import sys
from pathlib import Path

from make_clips import RATE, Problem, choose_recordings, clock, ffmpeg, probe, show

PART_SECONDS = 3600  # An hour is about 21 MB, which is small enough to upload.
KBPS = 48


def save_voices(recording):
    """Write the sound to a folder next to the recording, in parts of up to an hour. Returns the folder."""
    length, tracks = probe(recording)
    print(f"\n{recording.name} ({clock(length)})")
    print("  Saving the sound. This can take a few minutes for a long night...")
    folder = recording.with_name(f"{recording.stem} voices")
    folder.mkdir(exist_ok=True)
    for old in folder.glob("Voices part *.mp3"):
        old.unlink()
    every = "".join(f"[0:a:{n}]" for n in range(tracks))
    result = subprocess.run(
        ffmpeg("-i", recording, "-filter_complex", f"{every}amix=inputs={tracks}:normalize=0,alimiter=limit=0.95[out]",
               "-map", "[out]", "-ac", "1", "-ar", RATE, "-c:a", "libmp3lame", "-b:a", f"{KBPS}k",
               "-f", "segment", "-segment_time", PART_SECONDS, "-segment_start_number", "1", "-reset_timestamps", "1",
               folder / "Voices part %d.mp3"),
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise Problem(f"The sound could not be saved. {result.stderr[-300:]}")
    for part in sorted(folder.glob("Voices part *.mp3")):
        print(f"  {part.name} ({part.stat().st_size / 1024 / 1024:.0f} MB)")
    print(f"  Saved in: {folder}")
    print("  Nothing has been sent anywhere. Upload the files yourself if you want to share them.")
    return folder


def main():
    failed = False
    for name in sys.argv[1:] or choose_recordings():
        try:
            show(save_voices(Path(name).resolve()))
        except (Problem, OSError) as error:
            print(f"\n  {Path(name).name}: {error}")
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
