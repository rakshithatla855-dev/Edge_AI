# recorder/auto_repair.py
import os
import subprocess


def is_playable(video: str) -> bool:
    """Check if video is playable"""
    if not video or not os.path.exists(video):
        return False
    if os.path.getsize(video) < 10000:
        return False
    cmd = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name",
        "-of", "default=nokey=1:noprint_wrappers=1",
        video
    ]
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30
        )
        return result.returncode == 0
    except:
        return False


def repair_video(input_video: str, timeout_sec: int = 180):
    """
    Attempt to repair video (rarely needed with fragmented MP4).
    """
    if not input_video or not os.path.exists(input_video):
        return None

    if is_playable(input_video):
        return None

    if os.path.getsize(input_video) < 50000:
        return None

    base, ext = os.path.splitext(input_video)
    repaired = f"{base}_fixed{ext}"

    if os.path.exists(repaired) and is_playable(repaired):
        return repaired

    cmd = [
        "ffmpeg", "-y",
        "-loglevel", "error",
        "-err_detect", "ignore_err",
        "-fflags", "+genpts+igndts",
        "-i", input_video,
        "-c:v", "copy",
        "-an",
        "-movflags", "+faststart",
        repaired
    ]

    try:
        subprocess.run(cmd, timeout=timeout_sec, check=False,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.path.exists(repaired) and os.path.getsize(repaired) > 100000:
            if is_playable(repaired):
                return repaired
    except:
        pass

    try:
        if os.path.exists(repaired):
            os.remove(repaired)
    except:
        pass

    return None