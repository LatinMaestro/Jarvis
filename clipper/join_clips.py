"""Join the clips of a night into one video."""

import re
import subprocess
import sys
import tempfile
from pathlib import Path

from make_clips import LAST_CLIPS, Problem, clip_time, clock, ffmpeg, probe, show

JOINED = "Full night.mp4"


def picture(clip):
    """Describe the kind of video in a clip. Only clips of the same kind can be joined without losing quality."""
    about = subprocess.run(ffmpeg("-i", clip), capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    video = re.search(r"Video: (\w+ \([^)]*\)).*?, (\d+x\d+).*?([\d.]+) fps", about)
    return video.groups() if video else None


def order(clip):
    """By time in the recording. The numbers are not in order once clips were added by hand."""
    return clip_time(clip) or 0, clip.name


def join_clips(folders):
    """Join the clips in these folders, in order. Returns the new video, which goes in the first folder."""
    clips = [clip for folder in folders for clip in sorted(folder.glob("Clip *.mp4"), key=order)]
    if not clips:
        raise Problem("There are no clips in that folder.")
    if len({picture(clip) for clip in clips}) > 1:
        raise Problem("The OBS video settings changed between these recordings, so their clips do not fit together. "
                      "Drag one clips folder at a time onto Join clips.")
    print(f"\nJoining {len(clips)} clips...")
    target = folders[0] / JOINED
    with tempfile.TemporaryDirectory(dir=folders[0], prefix="joining-") as work:
        listing = Path(work, "clips.txt")
        listing.write_text("".join("file '{}'\n".format(clip.resolve().as_posix().replace("'", r"'\''")) for clip in clips),
                           encoding="utf-8")
        unfinished = Path(work, JOINED)
        result = subprocess.run(
            ffmpeg("-f", "concat", "-safe", "0", "-i", listing, "-c", "copy", "-movflags", "+faststart", unfinished),
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode:
            raise Problem(f"The clips could not be joined. {result.stderr[-300:]}")
        unfinished.replace(target)
    print(f"  Saved as: {target}")
    print(f"  {clock(probe(target)[0])} long, {target.stat().st_size / 1024 / 1024:.0f} MB")
    return target


def chosen_folders(names):
    """The folders dragged onto it, or the ones that Make clips made last."""
    if not names:
        try:
            names = LAST_CLIPS.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            raise Problem('Open "Make clips" first, or drag a folder of clips onto "Join clips".') from None
    folders = [Path(name).resolve() for name in names]
    for folder in folders:
        if not folder.is_dir():
            raise Problem(f"This is not a folder of clips: {folder}")
    return sorted(folders)


def main():
    try:
        show(join_clips(chosen_folders(sys.argv[1:])).parent)
    except (Problem, OSError) as error:
        print(f"\n  {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
