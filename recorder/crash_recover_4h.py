# recorder/crash_recover_4h.py
import os
import re
import time
from datetime import datetime, timedelta

from recorder.auto_repair import is_playable, repair_video
from recorder.fast_merge import merge_clips
from summarizer.summarizer import run_video_summarization

# Adjust if needed
WINDOW_SEC = 4 * 3600  # 4 hours

FNAME_RE = re.compile(r"^(?P<cam>.+)_(?P<date>\d{4}-\d{2}-\d{2})_(?P<hm>\d{2}-\d{2})\.mp4$")

def parse_dt_from_name(name: str):
    """
    Parse camera name, date, datetime from V3 filename:
    cameraName_YYYY-MM-DD_HH-MM.mp4
    """
    m = FNAME_RE.match(name)
    if not m:
        return None, None, None
    cam = m.group("cam")
    date = m.group("date")
    hm = m.group("hm")
    try:
        dt = datetime.strptime(f"{date} {hm}", "%Y-%m-%d %H-%M")
        return cam, date, dt
    except Exception:
        return None, None, None

def window_id_from_ts(ts: int) -> int:
    return ts // WINDOW_SEC

def window_bounds_from_id(wid: int):
    start_ts = wid * WINDOW_SEC
    end_ts = (wid + 1) * WINDOW_SEC
    return start_ts, end_ts

def build_summary_path(highlight_dir: str, cam: str, date: str, win_start: datetime, win_end: datetime):
    os.makedirs(os.path.join(highlight_dir, cam, date), exist_ok=True)
    return os.path.join(
        highlight_dir,
        cam,
        date,
        f"{cam}_{win_start.strftime('%H-%M')}_{win_end.strftime('%H-%M')}_summary.mp4"
    )

def recover_4h_windows_once(video_dir: str, highlight_dir: str, grace_sec: int = 60):
    """
    Run once at startup:
    - Find completed 4-hour windows
    - For each (camera, window): repair (only if corrupted), merge window clips, summarize merged output
    - Skip windows still active (not completed)
    - Create a marker to avoid reprocessing
    """
    print("[RECOVERY-4H] Scan started")

    now_ts = int(time.time())
    groups = {}  # (cam, date, wid) -> [file_paths]

    # 1) Index recordings
    for fname in os.listdir(video_dir):
        if not fname.endswith(".mp4"):
            continue
        cam, date, dt = parse_dt_from_name(fname)
        if not cam or not date or not dt:
            continue

        ts = int(dt.timestamp())
        wid = window_id_from_ts(ts)
        key = (cam, date, wid)
        groups.setdefault(key, []).append(os.path.join(video_dir, fname))

    if not groups:
        print("[RECOVERY-4H] No recordings found.")
        return

    # 2) Process only finished windows
    for (cam, date, wid), files in sorted(groups.items(), key=lambda x: x[0][2]):
        start_ts, end_ts = window_bounds_from_id(wid)

        # Skip if still within the same 4-hour block
        if now_ts < end_ts + grace_sec:
            print(f"[RECOVERY-4H] Window active/just ended (cam={cam}, {date}, wid={wid}) → skip")
            continue

        # Marker to avoid duplicate work
        marker = os.path.join(video_dir, f".window_{cam}_{date}_{wid}.done")
        if os.path.exists(marker):
            print(f"[RECOVERY-4H] Already processed (cam={cam}, date={date}, wid={wid})")
            continue

        # 3) Repair only if corrupted/unplayable
        repaired_or_original = []
        for f in sorted(files):
            if is_playable(f):
                repaired_or_original.append(f)
            else:
                fixed = repair_video(f)
                repaired_or_original.append(fixed if (fixed and os.path.exists(fixed)) else f)

        # 4) Merge only this window's clips
        # Build a merged name inside recordings dir
        win_start = datetime.fromtimestamp(start_ts)
        win_end = datetime.fromtimestamp(end_ts)
        merged_name = f"{cam}_{date}_{win_start.strftime('%H-%M')}_to_{win_end.strftime('%H-%M')}_merged.mp4"
        merged_path = os.path.join(video_dir, merged_name)

        merged_final = merge_clips(repaired_or_original, merged_path)
        if not merged_final or not os.path.exists(merged_final):
            print(f"[RECOVERY-4H] Merge failed for (cam={cam}, date={date}, wid={wid}) → skipping summary")
            # still create marker to avoid infinite retries if inputs are broken
            open(marker, "w").close()
            continue

        # 5) Summarize merged clip
        summary_path = build_summary_path(highlight_dir, cam, date, win_start, win_end)
        try:
            run_video_summarization(merged_final, summary_path)
            if os.path.exists(summary_path) and os.path.getsize(summary_path) > 0:
                print(f"[RECOVERY-4H] Summary created → {summary_path}")
                open(marker, "w").close()
                # Optionally remove merged file after successful summary
                # try:
                #     os.remove(merged_final)
                # except:
                #     pass
            else:
                print(f"[RECOVERY-4H] Summary not created for window (cam={cam}, date={date}, wid={wid})")
                open(marker, "w").close()
        except Exception as e:
            print(f"[RECOVERY-4H] Summary error (cam={cam}, date={date}, wid={wid}): {e}")
            # Mark as done to avoid repeating on every boot (you can remove this if you want retries)
            open(marker, "w").close()

    print("[RECOVERY-4H] Scan finished")