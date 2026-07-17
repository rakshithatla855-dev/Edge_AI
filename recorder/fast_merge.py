# recorder/fast_merge.py
import os
import subprocess
from typing import List

def is_playable(video: str) -> bool:
    if not os.path.exists(video):
        return False
    cmd = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name",
        "-of", "default=nokey=1:noprint_wrappers=1",
        video
    ]
    return subprocess.run(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    ).returncode == 0

def merge_clips(clips: List[str], out_file: str) -> str:
    """
    Fast merge (no re-encode) of multiple clips (same codec).
    Returns output path on success, else a playable original.
    """
    valid = [c for c in clips if os.path.exists(c)]
    if not valid:
        return out_file

    if len(valid) == 1:
        return valid[0]

    list_file = out_file + ".txt"
    try:
        with open(list_file, "w", encoding="utf-8") as f:
            for c in valid:
                # Use absolute paths and escape single quotes for ffmpeg concat demuxer
                abs_path = os.path.abspath(c)
                safe_path = abs_path.replace("'", "'\\''")
                f.write("file '{}'\n".format(safe_path))

        cmd = [
            "ffmpeg",
            "-y",
            "-loglevel", "error",
            "-f", "concat",
            "-safe", "0",
            "-i", list_file,
            "-c", "copy",
            "-movflags", "+faststart",
            out_file
        ]

        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    finally:
        try:
            if os.path.exists(list_file):
                os.remove(list_file)
        except:
            pass

    if os.path.exists(out_file) and os.path.getsize(out_file) > 1_000_000 and is_playable(out_file):
        return out_file

    # Fallback: return the first playable source
    for c in valid:
        if is_playable(c):
            return c

    # If nothing playable, return the intended output path (likely unusable)
    return out_file