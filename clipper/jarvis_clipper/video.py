"""Cut the clip out of the replay file and shrink it to fit Discord's upload limit."""

import re
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

import imageio_ffmpeg

AUDIO_KBPS = 128
NIGHT_KBPS = 16000  # Above the 12,000 YouTube suggests for 1080p at 60 frames a second.
# Hardware encoders first, so making a clip does not slow the game. Second value is OBS's name for each.
_ENCODERS = [("h264_nvenc", "nvenc"), ("h264_amf", "amd"), ("h264_qsv", "qsv"), ("libx264", "x264")]


class VideoError(Exception):
    pass


def _ffmpeg(*args):
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    return subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=flags,
    )


@lru_cache
def best_encoder():
    """Return (ffmpeg name, OBS name) of the first encoder that works on this PC."""
    for names in _ENCODERS:
        test = _ffmpeg("-f", "lavfi", "-i", "color=black:s=1280x720:r=30:d=0.2", "-c:v", names[0], "-f", "null", "-")
        if test.returncode == 0:
            return names
    raise VideoError("ffmpeg has no working H.264 encoder.")


def duration(path):
    match = re.search(r"Duration: (\d+):(\d+):([\d.]+)", _ffmpeg("-i", path).stderr)
    if not match:
        raise VideoError(f"Could not read the replay file {path}.")
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def cut_window(total, seconds, lag):
    """Return (start, length) of the clip in a replay `total` seconds long that was saved `lag` seconds late."""
    end = max(min(total, 1.0), total - max(lag, 0))
    start = max(0.0, end - seconds)
    return start, end - start


def bitrate_plan(length, limit_mb):
    """Return (video kbps, height, fps) that keeps the file under the limit."""
    # 8% spare covers the container and the encoder overshooting.
    total_kbps = limit_mb * 1024 * 1024 * 8 * 0.92 / 1000 / max(length, 1)
    video = min(int(total_kbps - AUDIO_KBPS), 12000)
    if video >= 7000:
        return video, 1080, 60
    if video >= 2800:
        return video, 720, 60
    if video >= 1400:
        return video, 720, 30
    return max(video, 200), 480, 30


def full_quality(source, start, length, target):
    result = _ffmpeg("-ss", f"{start:.2f}", "-i", source, "-t", f"{length:.2f}", "-map", "0", "-c", "copy",
                     "-movflags", "+faststart", target)
    if result.returncode:
        raise VideoError(f"Could not save the full-quality clip: {result.stderr[-300:]}")


def voices_only(source, start, length, target):
    """Save just the call and the mic, which OBS keeps on the second sound track, as an MP3."""
    for track in (1, 0):  # Recordings made without a second track only have everything mixed together.
        result = _ffmpeg("-ss", f"{start:.2f}", "-i", source, "-t", f"{length:.2f}", "-map", f"0:a:{track}",
                         "-c:a", "libmp3lame", "-b:a", "160k", target)
        if not result.returncode:
            return
    raise VideoError(f"Could not save the audio clip: {result.stderr[-300:]}")


def for_discord(source, start, length, target, limit_mb):
    limit = limit_mb * 1024 * 1024
    for allowance in (limit_mb, limit_mb * 0.8, limit_mb * 0.6):
        kbps, height, fps = bitrate_plan(length, allowance)
        encoder = best_encoder()[0]
        speed = ["-preset", "veryfast", "-threads", "2"] if encoder == "libx264" else []
        result = _ffmpeg(
            "-ss", f"{start:.2f}", "-i", source, "-t", f"{length:.2f}", "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", f"scale=-2:{height},fps={fps}", "-pix_fmt", "yuv420p",
            "-c:v", encoder, *speed, "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.2)}k", "-bufsize", f"{kbps * 2}k",
            "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k", "-movflags", "+faststart", target,
        )
        if result.returncode:
            raise VideoError(f"Could not make the clip: {result.stderr[-300:]}")
        if target.stat().st_size <= limit:
            return
    raise VideoError("Could not get the clip under Discord's upload limit.")


def join(parts, target, progress=lambda number: None):
    """Join (path, start, length) parts into one 1080p video."""
    encoder = best_encoder()[0]
    speed = ["-preset", "veryfast"] if encoder == "libx264" else []
    with tempfile.TemporaryDirectory(dir=target.parent, prefix="joining-") as work:
        names = []
        for number, (path, start, length) in enumerate(parts, 1):
            progress(number)
            # Make every part the same shape, with sound exactly as long as the picture, so nothing drifts apart.
            piece = Path(work, f"{number:04}.mkv")
            result = _ffmpeg(
                "-ss", f"{start:.2f}", "-i", path, "-t", f"{length:.2f}", "-map", "0:v:0", "-map", "0:a:0",
                "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=60",
                "-af", "aresample=48000:async=1:first_pts=0,apad", "-ac", "2", "-pix_fmt", "yuv420p",
                "-c:v", encoder, *speed, "-b:v", f"{NIGHT_KBPS}k", "-maxrate", f"{NIGHT_KBPS * 3 // 2}k",
                "-bufsize", f"{NIGHT_KBPS * 2}k", "-c:a", "pcm_s16le", piece,
            )
            if result.returncode:
                raise VideoError(f"Could not prepare {path.name}: {result.stderr[-300:]}")
            names.append(f"file {piece.name}\n")
        listing = Path(work, "list.txt")
        listing.write_text("".join(names))
        finished = Path(work, "joined.mp4")
        result = _ffmpeg("-f", "concat", "-i", listing, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                         "-movflags", "+faststart", finished)
        if result.returncode:
            raise VideoError(f"Could not join the clips: {result.stderr[-300:]}")
        finished.replace(target)
