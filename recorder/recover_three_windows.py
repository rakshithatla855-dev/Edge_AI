# recorder/recover_three_windows.py

import os
import re
import time
from datetime import datetime, timedelta

# Use your existing modules
from recorder.auto_repair import is_playable, repair_video
from recorder.fast_merge import merge_clips
from summarizer.summarizer import run_video_summarization

# Filename format: cameraName_YYYY-MM-DD_HH-MM.mp4
FNAME_RE = re.compile(
    r"^(?P<cam>.+)_(?P<date>\d{4}-\d{2}-\d{2})_(?P<hm>\d{2}-\d{2})(?:-(?P<ss>\d{2}))?(?:_[0-9a-fA-F]+)?\.mp4$"
)

# Files to NEVER process
SKIP_PATTERNS = ["_merged.mp4", "_fixed.mp4", "_summary.mp4"]


def is_recording_file(filepath, video_dir):
    """Check if file is a valid recording (NOT summary/merged/fixed)"""
    if not filepath:
        return False
    
    filename = os.path.basename(filepath)
    
    for pattern in SKIP_PATTERNS:
        if pattern in filename:
            return False
    
    abs_path = os.path.abspath(filepath)
    recordings_path = os.path.abspath(video_dir)
    
    if abs_path.startswith(recordings_path):
        return True
    
    return False


def parse_dt_from_name(name):
    """Parse camera name, date, datetime from filename"""
    m = FNAME_RE.match(name)
    if not m:
        return None, None, None

    cam = m.group("cam")
    date = m.group("date")
    hm = m.group("hm")
    ss = m.group("ss") or "00"

    try:
        dt = datetime.strptime(f"{date} {hm}-{ss}", "%Y-%m-%d %H-%M-%S")
        return cam, date, dt
    except:
        return None, None, None

def anchor_start_stop_for_date(date_str, start_str, stop_str):
    """Build anchored start/stop for a given date"""
    dt_start = datetime.strptime(f"{date_str} {start_str}", "%Y-%m-%d %H:%M")
    dt_stop = datetime.strptime(f"{date_str} {stop_str}", "%Y-%m-%d %H:%M")
    if dt_stop <= dt_start:
        dt_stop = dt_stop + timedelta(days=1)
    return dt_start, dt_stop


def split_into_three_equal(dt_start, dt_stop):
    """Divide into 1-hour windows (last window may be shorter)"""
    if dt_stop <= dt_start:
        return []

    windows = []
    cur = dt_start
    while cur < dt_stop:
        nxt = min(cur + timedelta(hours=1), dt_stop)
        windows.append((cur, nxt))
        cur = nxt

    return windows


def file_in_window(file_dt, w_start, w_end):
    return (file_dt >= w_start) and (file_dt < w_end)


def summary_path(highlight_dir, cam, w_start, w_end):
    date_folder = w_start.strftime("%Y-%m-%d")
    os.makedirs(os.path.join(highlight_dir, cam, date_folder), exist_ok=True)
    return os.path.join(
        highlight_dir,
        cam,
        date_folder,
        f"{cam}_{w_start.strftime('%H-%M')}_{w_end.strftime('%H-%M')}_summary.mp4"
    )


def merged_out_name(video_dir, cam, w_start, w_end):
    return os.path.join(
        video_dir,
        f"{cam}_{w_start.strftime('%Y-%m-%d_%H-%M')}_to_{w_end.strftime('%Y-%m-%d_%H-%M')}_merged.mp4"
    )


def window_marker(video_dir, cam, w_start, w_end):
    return os.path.join(
        video_dir,
        f".done_{cam}_{w_start.strftime('%Y%m%d_%H%M')}_{w_end.strftime('%Y%m%d_%H%M')}"
    )


def recover_three_windows_once(video_dir, highlight_dir, start_str, stop_str, grace_sec=60):
    """
    One-time recovery at startup for 3-window system.
    """
    print("[RECOVERY-3WIN] Scan started")
    print(f"[RECOVERY-3WIN] Scanning: {video_dir}")
    print(f"[RECOVERY-3WIN] Output to: {highlight_dir}")

    now_ts = int(time.time())
    date_map = {}

    if not os.path.exists(video_dir):
        print("[RECOVERY-3WIN] Recordings folder does not exist.")
        return

    for fname in os.listdir(video_dir):
        if not fname.endswith(".mp4"):
            continue
        
        fpath = os.path.join(video_dir, fname)
        
        if not is_recording_file(fpath, video_dir):
            continue

        cam, date_str, file_dt = parse_dt_from_name(fname)
        if not cam or not date_str or not file_dt:
            continue
        
        date_map.setdefault(date_str, []).append((cam, fpath, file_dt))

    if not date_map:
        print("[RECOVERY-3WIN] No valid recordings found.")
        return

    for date_str, entries in sorted(date_map.items()):
        w_start, w_stop = anchor_start_stop_for_date(date_str, start_str, stop_str)
        windows = split_into_three_equal(w_start, w_stop)
        if not windows:
            continue

        groups = {}
        for cam, fpath, fdt in entries:
            if fdt < w_start or fdt >= w_stop:
                continue
            for idx, (ws, we) in enumerate(windows):
                if file_in_window(fdt, ws, we):
                    groups.setdefault((cam, idx), []).append(fpath)
                    break

        for (cam, idx), flist in sorted(groups.items(), key=lambda x: x[0][1]):
            ws, we = windows[idx]
            win_end_ts = int(we.timestamp())

            # Skip if window is still active
            if now_ts < (win_end_ts + grace_sec):
                print(f"[RECOVERY-3WIN] Window active (cam={cam}, {ws.strftime('%H:%M')}->{we.strftime('%H:%M')})")
                continue

            # Check marker
            marker = window_marker(video_dir, cam, ws, we)
            if os.path.exists(marker):
                continue

            # Check if summary exists
            summary = summary_path(highlight_dir, cam, ws, we)
            if os.path.exists(summary) and os.path.getsize(summary) > 0:
                print(f"[RECOVERY-3WIN] Summary exists, cleaning up (cam={cam}, {ws.strftime('%H:%M')}->{we.strftime('%H:%M')})")
                for src in flist:
                    try:
                        if os.path.exists(src):
                            os.remove(src)
                    except:
                        pass
                open(marker, "w").close()
                continue

            # Filter valid files
            valid_flist = [f for f in flist if is_recording_file(f, video_dir) and os.path.exists(f)]
            if not valid_flist:
                continue

            flist_sorted = sorted(valid_flist, key=lambda p: os.path.basename(p))
            print(f"[RECOVERY-3WIN] Processing (cam={cam}, {ws.strftime('%H:%M')}->{we.strftime('%H:%M')}) with {len(flist_sorted)} clips")

            # Repair if needed
            prepared = []
            repaired_files = []
            
            for src in flist_sorted:
                if is_playable(src):
                    prepared.append(src)
                else:
                    print(f"[RECOVERY-3WIN] Repairing: {os.path.basename(src)}")
                    fixed = repair_video(src)
                    if fixed and os.path.exists(fixed):
                        prepared.append(fixed)
                        repaired_files.append(fixed)
                    else:
                        prepared.append(src)

            if not prepared:
                continue

            # Merge if multiple
            merged_file = None
            if len(prepared) > 1:
                merged_out = merged_out_name(video_dir, cam, ws, we)
                merged_result = merge_clips(prepared, merged_out)
                if merged_result and os.path.exists(merged_result) and merged_result != prepared[0]:
                    input_for_summary = merged_result
                    merged_file = merged_result
                else:
                    input_for_summary = prepared[0]
            else:
                input_for_summary = prepared[0]

            # Summarize
            try:
                print(f"[RECOVERY-3WIN] Summarizing -> {summary}")
                run_video_summarization(input_for_summary, summary)
                
                if os.path.exists(summary) and os.path.getsize(summary) > 0:
                    print(f"[RECOVERY-3WIN] [OK] Summary created")

                    for src in flist_sorted:
                        try:
                            if os.path.exists(src):
                                os.remove(src)
                        except:
                            pass

                    for rep in repaired_files:
                        try:
                            if os.path.exists(rep):
                                os.remove(rep)
                        except:
                            pass

                    if merged_file and os.path.exists(merged_file):
                        try:
                            os.remove(merged_file)
                        except:
                            pass

                    open(marker, "w").close()
                else:
                    print(f"[RECOVERY-3WIN] [WARN] Summary failed, keeping clips")
                    
            except Exception as e:
                print(f"[RECOVERY-3WIN] [ERROR] Error: {e}")

    print("[RECOVERY-3WIN] Scan finished")