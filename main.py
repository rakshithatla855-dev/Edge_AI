#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import re
import time
import cv2
import json
import subprocess
import numpy as np
import sys
sys.path.insert(0, 'profiler')
##import profile_project  # Auto-starts profiling

from datetime import datetime, timedelta

from dvr.dvr_input import get_dvr_details
from dvr.camera_discovery import discover_cameras
from stream.decoder import detect_decoder
from stream.rtsp_reader import open_rtsp
from multiprocessing import Process

# from analytics.crowd_sampler import CrowdSampler 
from recorder.video_recorder import VideoRecorder
from summarizer.summarizer import run_video_summarization
from utils.system_monitor import health
from config import *

from recorder.recover_three_windows import recover_three_windows_once
from recorder.fast_merge import merge_clips, is_playable
from recorder.auto_repair import repair_video

from dvr.ip_validator import DVRIPValidator, scan_for_dvr_ips

import shutil
import socket

from network_status import NetworkMonitor
#from IPC_TU import publish_status
from TU_Device_IPC import ipc_server
import threading

# ============================================================
# CONFIG FILE
# ============================================================

RUNTIME_CONFIG = "../TU_Config/Device/runtime_config.json"
# CROWD_LOG_DIR = "crowd_logs"

# Files to NEVER process
SKIP_PATTERNS = ["_merged.mp4", "_fixed.mp4", "_summary.mp4"]

# Filename pattern: cameraName_YYYY-MM-DD_HH-MM[-SS][_uniq].mp4
# Examples:
#  camera_1_2026-03-12_10-30.mp4
#  camera_1_2026-03-12_10-30-45.mp4
#  camera_1_2026-03-12_10-30-45_ab12cd34.mp4
FNAME_RE = re.compile(r"^(?P<cam>.+)_(?P<date>\d{4}-\d{2}-\d{2})_(?P<hm>\d{2}-\d{2})(?:-(?P<ss>\d{2}))?(?:_(?P<uniq>[0-9a-fA-F]+))?\.mp4$")

# Minimum acceptable recording length in seconds. If remaining window time is
# less than this, we will skip starting a new recording to avoid tiny clips.
MIN_ACCEPTABLE_RECORD_SEC = 30
# Minimum file size (bytes) to consider as a real recording (avoid zero-byte/partial files)
MIN_FILE_SIZE_BYTES = 5 * 1024
# Minimum playable duration (seconds) reported by ffprobe to consider clip valid
MIN_PLAYABLE_SEC = 1.0


# ============================================================
# HELPERS
# ============================================================

def check_disk_space(min_gb=2):
    """
    Check if enough disk space available.
    Returns True if OK, False if low.
    """
    try:
        total, used, free = shutil.disk_usage("/")
        free_gb = free / (1024 ** 3)
        
        if free_gb < min_gb:
            print(f"⚠ LOW DISK SPACE: {free_gb:.1f} GB free (need {min_gb} GB)")
            return False
        return True
    except Exception:
        return True


def is_recording_file(filepath):
    """
    Returns True ONLY for original recording files in VIDEO_DIR.
    """
    if not filepath:
        return False

    filename = os.path.basename(filepath)

    for pattern in SKIP_PATTERNS:
        if pattern in filename:
            return False

    abs_path = os.path.abspath(filepath)
    recordings_path = os.path.abspath(VIDEO_DIR)
    highlights_path = os.path.abspath(HIGHLIGHT_DIR)

    if abs_path.startswith(highlights_path):
        return False

    if abs_path.startswith(recordings_path):
        return True

    return False


def parse_filename_datetime(filepath):
    """
    Extract datetime from recording filename.
    Returns datetime or None.
    """
    fname = os.path.basename(filepath)
    m = FNAME_RE.match(fname)
    if not m:
        return None
    try:
        date_str = m.group("date")
        hm_str = m.group("hm")
        ss = m.group("ss") or "00"
        # Build a full time string with seconds when available
        return datetime.strptime(f"{date_str} {hm_str}-{ss}", "%Y-%m-%d %H-%M-%S")
    except Exception:
        return None


def scan_existing_clips_for_window(camera_name, video_dir, w_start, w_end):
    """
    Scan recordings/ folder for ANY existing clips that belong to this window.
    This catches orphaned clips from previous runs (Ctrl+C / power failure).
    Returns list of file paths.
    """
    existing = []

    if not os.path.exists(video_dir):
        return existing

    for fname in os.listdir(video_dir):
        if not fname.endswith(".mp4"):
            continue

        fpath = os.path.join(video_dir, fname)

        if not is_recording_file(fpath):
            continue

        # Check if filename starts with camera name
        if not fname.startswith(camera_name + "_"):
            continue

        # Parse datetime from filename
        file_dt = parse_filename_datetime(fpath)
        if file_dt is None:
            continue

        # Check if file belongs to this window
        if w_start <= file_dt < w_end:
            existing.append(fpath)

    return sorted(existing, key=lambda p: os.path.basename(p))


def check_ffmpeg():
    for cmd in ("ffmpeg", "ffprobe"):
        if shutil.which(cmd) is None:
            print(f"\n❌ {cmd} not found.")
            print("   Highlights / summarization will NOT work.")
            print("   Install with: sudo apt install ffmpeg\n")
            return False
    print("✅ ffmpeg & ffprobe detected")
    return True


def parse_time_input(label):
    while True:
        t = input(f"{label} (HH:MM): ").strip()
        try:
            hh, mm = map(int, t.split(":"))
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                return f"{hh:02d}:{mm:02d}"
        except Exception:
            pass
        print(" Invalid format. Use HH:MM (24-hour)")


def get_video_duration(video):
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                video
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True
        )
        return float(result.stdout.strip())
    except Exception:
        return 0.0


def load_runtime_config():
    if os.path.exists(RUNTIME_CONFIG):
        with open(RUNTIME_CONFIG, "r") as f:
            return json.load(f)
    return None


def save_runtime_config(cfg):
    with open(RUNTIME_CONFIG, "w") as f:
        json.dump(cfg, f, indent=4)
    print(f"\nConfiguration saved → {RUNTIME_CONFIG}\n")


# ============================================================
# SUMMARIZE THEN DELETE (SINGLE CLIP)
# ============================================================

def summarize_then_delete(record_path, summary_path):
    """
    Summarize a single clip.
    Delete original ONLY if summary succeeds.
    """
    if not is_recording_file(record_path):
        print(f"[SUMMARY] ⚠ Skipping non-recording file: {record_path}")
        return

    try:
        print(f"[SUMMARY] Started → {record_path}")

        if not is_playable(record_path):
            print(f"[SUMMARY] Clip unplayable, attempting repair...")
            repaired = repair_video(record_path)
            if repaired and os.path.exists(repaired):
                input_for_summary = repaired
            else:
                print(f"[SUMMARY] Repair failed, skipping → {record_path}")
                return
        else:
            input_for_summary = record_path

        run_video_summarization(input_for_summary, summary_path)

        if os.path.exists(summary_path) and os.path.getsize(summary_path) > 0:
            print(f"[SUMMARY] ✅ Highlight saved → {summary_path}")
            try:
                if os.path.exists(record_path):
                    os.remove(record_path)
                    print(f"[SUMMARY] Deleted original → {record_path}")
                if input_for_summary != record_path and os.path.exists(input_for_summary):
                    os.remove(input_for_summary)
            except Exception as e:
                print(f"[SUMMARY] Delete failed: {e}")
        else:
            print(f"[SUMMARY] ⚠ Summary not created, keeping original → {record_path}")

    except Exception as e:
        print(f"[SUMMARY] Failed: {e}, keeping original → {record_path}")


# ============================================================
# CROWD JSON LOGGER
# ============================================================
'''
def log_crowd_count(camera_name, crowd):
    now = datetime.now()
    hour_key = now.strftime("%Y-%m-%d %H:00")
    peak_time = now.strftime("%H:%M:%S")
    stats = health()

    cam_dir = os.path.join(CROWD_LOG_DIR, camera_name)
    os.makedirs(cam_dir, exist_ok=True)

    json_path = os.path.join(cam_dir, "crowd_density.json")

    try:
        data = {}
        
        if os.path.exists(json_path) and os.path.getsize(json_path) > 0:
            try:
                with open(json_path, "r") as f:
                    content = f.read().strip()
                    if content:
                        data = json.loads(content)
            except (json.JSONDecodeError, ValueError):
                backup_path = json_path + ".backup"
                try:
                    shutil.copy(json_path, backup_path)
                    print(f"[LOG] ⚠ JSON corrupted, backed up to: {backup_path}")
                except:
                    pass
                data = {}

        prev_peak = data.get(hour_key)

        if prev_peak is None or crowd > prev_peak["peak"]["Total"]:
            data[hour_key] = {
                "peak": {
                    "PeakTime": peak_time,
                    "Total": int(crowd),
                    "CPU": round(stats["cpu"], 1),
                    "RAM": round(stats["ram"], 1),
                    "CameraName": camera_name
                }
            }
            with open(json_path, "w") as f:
                json.dump(data, f, indent=2)

    except OSError as e:
        if e.errno == 28:
            print(f"[LOG] ⚠ Disk full, skipping log")
    except Exception as e:
        print(f"[LOG] Error: {e}")
'''

# ============================================================
# NETWORK RESILIENCE
# ============================================================

def reconnect_rtsp(cap, rtsp_url, decoder, retries=5):
    for i in range(retries):
        try:
            if cap:
                cap.release()
            time.sleep(2 + i)
            cap = open_rtsp(rtsp_url, decoder)
            if cap and cap.isOpened():
                print(" RTSP reconnected")
                return cap
        except Exception:
            pass
    return None


def rediscover_camera(cfg):
    print("Re-discovering DVR cameras...")
    dvr = cfg.get("dvr", {})
    cams = discover_cameras(
        dvr.get("ip"),
        dvr.get("username"),
        dvr.get("password"),
        dvr.get("port")
    )
    for idx, (_, url) in enumerate(cams):
        if cfg["camera"]["name"] == f"camera_{idx}":
            cfg["camera"]["rtsp_url"] = url
            save_runtime_config(cfg)
            print(" RTSP URL updated after re-discovery")
            return url
    return None


# ============================================================
# 30-DAY RETENTION (HIGHLIGHTS ONLY)
# ============================================================

def cleanup_old_date_folders(base_dir, keep_days=15):
    if not os.path.exists(base_dir):
        return
    today = datetime.now().date()
    cutoff_date = today.fromordinal(today.toordinal() - keep_days)

    for folder in os.listdir(base_dir):
        folder_path = os.path.join(base_dir, folder)
        if not os.path.isdir(folder_path):
            continue
        try:
            folder_date = datetime.strptime(folder, "%Y-%m-%d").date()
        except ValueError:
            continue
        if folder_date < cutoff_date:
            print(f"[RETENTION] Deleting old highlight folder → {folder_path}")
            subprocess.run(["rm", "-rf", folder_path], check=False)


def daily_retention_worker():
    while True:
        print("[RETENTION] Running 15-day highlight cleanup")
        if os.path.exists(HIGHLIGHT_DIR):
            for cam in os.listdir(HIGHLIGHT_DIR):
                cam_path = os.path.join(HIGHLIGHT_DIR, cam)
                if os.path.isdir(cam_path):
                    cleanup_old_date_folders(cam_path, keep_days=15)
        time.sleep(24 * 3600)


# ============================================================
# DVR IP AUTO-DETECT
# ============================================================

def auto_detect_dvr_ip(port=554, timeout=0.5, retry_delay=5):
    """
    Auto-detect DVR IP on local network.
    Skips blocked IPs from blocked_ips.txt or hardcoded list.
    """
    # ✅ Hardcoded blocked IPs (devices that have RTSP port but aren't DVRs)
    BLOCKED_IPS = {
        "172.16.0.93",   # Not a DVR
        "172.16.0.1",    # Gateway/router
        # Add more as needed
    }
    
    # ✅ Load additional blocked IPs from file (if exists)
    blocklist_file = "blocked_ips.txt"
    if os.path.exists(blocklist_file):
        try:
            with open(blocklist_file, "r") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        BLOCKED_IPS.add(line)
            print(f"[DVR-DETECT] Loaded {len(BLOCKED_IPS)} blocked IPs")
        except Exception as e:
            print(f"[DVR-DETECT] Error loading blocklist: {e}")
    
    while True:
        try:
            print("Waiting for DVR / network...")
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(1)
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
            s.close()

            subnet = ".".join(local_ip.split(".")[:-1]) + "."
            print(f"[DVR-DETECT] Scanning {subnet}0/24...")
            
            for i in range(1, 255):
                ip = subnet + str(i)
                
                # ✅ Skip blocked IPs
                if ip in BLOCKED_IPS:
                    continue
                
                try:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sock.settimeout(timeout)
                    if sock.connect_ex((ip, port)) == 0:
                        print(f"✅ DVR detected at {ip}")
                        return ip
                except Exception:
                    pass
                finally:
                    sock.close()
                    
            print("[DVR-DETECT] No DVR found in this scan, retrying...")
            
        except OSError as e:
            print(f"⚠ Network down ({e}), retrying...")
        time.sleep(retry_delay)


# ============================================================
# PREVIEW GRID SELECTOR (SAFE VERSION)
# ============================================================

def preview_cameras_and_select(cameras, decoder):
    state = {"selected": None, "confirmed": False}
    tile_w, tile_h = 320, 240
    cols = 4
    rows = (len(cameras) + cols - 1) // cols

    caps = []
    print("\n📡 Testing RTSP URLs:\n")
    for idx, (_, rtsp) in enumerate(cameras):
        print(f"Camera {idx} → {rtsp}")
        cap = open_rtsp(rtsp, decoder)
        caps.append(cap)

    win = "Select Camera (Click to Select, OK to Confirm)"
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)

    def mouse_cb(event, x, y, flags, param):
        if event != cv2.EVENT_LBUTTONDOWN:
            return

        ok_x1 = cols * tile_w - 120
        ok_y1 = rows * tile_h + 10
        ok_x2 = cols * tile_w - 10
        ok_y2 = rows * tile_h + 60

        if ok_x1 <= x <= ok_x2 and ok_y1 <= y <= ok_y2:
            if state["selected"] is not None:
                state["confirmed"] = True
            return

        col = x // tile_w
        row = y // tile_h
        idx = row * cols + col

        if idx < len(cameras):
            state["selected"] = idx
            print(f"Camera {idx} selected")

    cv2.setMouseCallback(win, mouse_cb)

    while True:
        frames = []

        for idx, cap in enumerate(caps):
            frame = None

            if cap and cap.isOpened():
                ok, f = cap.read()
                if ok and f is not None:
                    frame = cv2.resize(f, (tile_w, tile_h))

            if frame is None:
                frame = np.zeros((tile_h, tile_w, 3), dtype=np.uint8)
                cv2.putText(frame, "NO SIGNAL", (60, 120),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)

            cv2.putText(frame, f"Camera {idx}", (10, 25),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)

            if state["selected"] == idx:
                cv2.rectangle(frame, (0, 0), (tile_w-1, tile_h-1), (0, 255, 0), 4)
                cv2.putText(frame, "OK", (tile_w - 40, 40),
                            cv2.FONT_HERSHEY_SIMPLEX, 1.5, (0, 255, 0), 3)

            frames.append(frame)

        # Fill empty grid slots safely
        while len(frames) < rows * cols:
            frames.append(np.zeros((tile_h, tile_w, 3), dtype=np.uint8))

        try:
            grid_rows = []
            for r in range(rows):
                row_frames = frames[r*cols:(r+1)*cols]
                grid_rows.append(cv2.hconcat(row_frames))

            grid = cv2.vconcat(grid_rows)

        except Exception as e:
            print("❌ Failed to build preview grid:", e)
            print("Likely RTSP failure on all cameras.")
            return None

        # SAFETY CHECK
        if grid is None:
            print("❌ Grid is None. No camera streams working.")
            return None

        ok_bar = np.zeros((80, grid.shape[1], 3), dtype=np.uint8)
        cv2.rectangle(ok_bar, (grid.shape[1] - 120, 10),
                      (grid.shape[1] - 10, 60), (0, 255, 0), -1)

        cv2.putText(ok_bar, "OK", (grid.shape[1] - 85, 50),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 3)

        display = cv2.vconcat([grid, ok_bar])
        cv2.imshow(win, display)

        if state["confirmed"]:
            break

        if cv2.waitKey(30) & 0xFF == 27:
            print("Preview cancelled by user.")
            return None

    cv2.destroyAllWindows()

    for cap in caps:
        if cap:
            cap.release()

    return state["selected"]


# ============================================================
# WINDOW HELPERS
# ============================================================

def get_anchored_windows_for_today(start_str, stop_str):
    today = datetime.now().date()
    dt_start = datetime.strptime(f"{today} {start_str}", "%Y-%m-%d %H:%M")
    dt_stop = datetime.strptime(f"{today} {stop_str}", "%Y-%m-%d %H:%M")
    if dt_stop <= dt_start:
        dt_stop += timedelta(days=1)

    windows = []
    cur = dt_start
    while cur < dt_stop:
        nxt = min(cur + timedelta(hours=1), dt_stop)
        windows.append((cur, nxt))
        cur = nxt
    return windows


def which_window(now_dt, windows):
    for idx, (ws, we) in enumerate(windows):
        if ws <= now_dt < we:
            return idx, ws, we
    return None, None, None


# ============================================================
# WINDOW SUMMARIZER (CORE LOGIC)
# ============================================================

def summarize_window_files(camera_name, video_dir, highlight_dir,
                           w_start, w_end, files):
    """
    1. Filter: only recording files
    2. Repair: if unplayable
    3. Merge: if multiple clips → single merged clip
    4. Summarize: merged clip OR single clip
    5. Delete: originals ONLY after summary success
    """
    if not files:
        print(f"[WINDOW-SUMMARY] No files for {w_start.strftime('%H:%M')}→{w_end.strftime('%H:%M')}")
        return

    # STEP 1: Filter valid recording files, remove duplicates
    seen = set()
    valid_files = []
    # Track files that we repaired during validation so we don't double-repair later
    repaired_files = []

    for f in files:
        abs_f = os.path.abspath(f)
        if abs_f in seen:
            print(f"[WINDOW-SUMMARY] Duplicate path skipped: {f}")
            continue
        seen.add(abs_f)

        if not os.path.exists(f) or not is_recording_file(f):
            print(f"[WINDOW-SUMMARY] Skipping (not a recording or missing): {f}")
            continue

        try:
            fsize = os.path.getsize(f)
        except Exception:
            fsize = 0

        if fsize < MIN_FILE_SIZE_BYTES:
            print(f"[WINDOW-SUMMARY] Skipping tiny file ({fsize} bytes): {f}")
            # Try a quick repair attempt; if it produces a valid file, use it
            try_fix = repair_video(f)
            if try_fix and os.path.exists(try_fix):
                dur = get_video_duration(try_fix)
                if dur >= MIN_PLAYABLE_SEC:
                    valid_files.append(try_fix)
                    repaired_files.append(try_fix)
                    print(f"[WINDOW-SUMMARY] Repaired tiny file → {os.path.basename(try_fix)} ({dur:.1f}s)")
                    continue
            continue

        # Use ffprobe to check duration quickly
        dur = get_video_duration(f)
        if dur < MIN_PLAYABLE_SEC:
            print(f"[WINDOW-SUMMARY] Skipping (too short according to ffprobe: {dur:.2f}s): {f}")
            # Try repair and accept if repaired is valid
            try_fix = repair_video(f)
            if try_fix and os.path.exists(try_fix):
                dur2 = get_video_duration(try_fix)
                if dur2 >= MIN_PLAYABLE_SEC:
                    valid_files.append(try_fix)
                    repaired_files.append(try_fix)
                    print(f"[WINDOW-SUMMARY] Repaired and accepted: {os.path.basename(try_fix)} ({dur2:.1f}s)")
                    continue
            continue

        # All checks passed; include original file
        valid_files.append(f)

    if not valid_files:
        print(f"[WINDOW-SUMMARY] No valid recordings for {w_start.strftime('%H:%M')}→{w_end.strftime('%H:%M')}")
        return

    files_sorted = sorted(valid_files, key=lambda p: os.path.basename(p))
    print(f"\n{'='*60}")
    print(f"[WINDOW-SUMMARY] Window {w_start.strftime('%H:%M')} → {w_end.strftime('%H:%M')}")
    print(f"[WINDOW-SUMMARY] Clips to process: {len(files_sorted)}")
    for f in files_sorted:
        dur = get_video_duration(f)
        print(f"  → {os.path.basename(f)} ({dur:.0f} sec)")
    print(f"{'='*60}")

    # STEP 2: Repair unplayable clips
    prepared = []

    for src in files_sorted:
        if is_playable(src):
            prepared.append(src)
            print(f"[WINDOW-SUMMARY] ✓ Playable: {os.path.basename(src)}")
        else:
            print(f"[WINDOW-SUMMARY] ✗ Unplayable, repairing: {os.path.basename(src)}")
            fixed = repair_video(src)
            if fixed and os.path.exists(fixed):
                prepared.append(fixed)
                repaired_files.append(fixed)
                print(f"[WINDOW-SUMMARY] ✓ Repaired: {os.path.basename(fixed)}")
            else:
                prepared.append(src)
                print(f"[WINDOW-SUMMARY] ⚠ Repair failed, using original: {os.path.basename(src)}")

    if not prepared:
        print(f"[WINDOW-SUMMARY] No valid clips after preparation")
        return

    # STEP 3: Merge if multiple clips
    merged_out = None
    if len(prepared) > 1:
        merged_out = os.path.join(
            video_dir,
            f"{camera_name}_{w_start.strftime('%Y-%m-%d_%H-%M')}_to_{w_end.strftime('%Y-%m-%d_%H-%M')}_merged.mp4"
        )
        print(f"[WINDOW-SUMMARY] Merging {len(prepared)} clips into single file...")
        merged_final = merge_clips(prepared, merged_out)
        if not merged_final or not os.path.exists(merged_final):
            print(f"[WINDOW-SUMMARY] ⚠ Merge failed!")
            return
        input_for_summary = merged_final
        merge_dur = get_video_duration(merged_final)
        print(f"[WINDOW-SUMMARY] ✓ Merged → {os.path.basename(merged_final)} ({merge_dur:.0f} sec)")
    else:
        input_for_summary = prepared[0]
        single_dur = get_video_duration(input_for_summary)
        print(f"[WINDOW-SUMMARY] Single clip ({single_dur:.0f} sec), no merge needed")

    # STEP 4: Summarize

    date_folder = w_start.strftime("%Y-%m-%d")
    summary_dir = os.path.join(highlight_dir, camera_name, date_folder)
    os.makedirs(summary_dir, exist_ok=True)
    summary_path = os.path.join(
        summary_dir,
        f"{camera_name}_{w_start.strftime('%H-%M')}_{w_end.strftime('%H-%M')}_summary.mp4"
    )

    print(f"[WINDOW-SUMMARY] Summarizing → {summary_path}")

    try:
        run_video_summarization(input_for_summary, summary_path)
        # STEP 5: Delete ONLY after success
        if os.path.exists(summary_path) and os.path.getsize(summary_path) > 0:
            print(f"[WINDOW-SUMMARY] ✅ Summary created → {summary_path}")

            for src in files_sorted:
                try:
                    if os.path.exists(src):
                        os.remove(src)
                        print(f"[WINDOW-SUMMARY] Deleted original → {os.path.basename(src)}")
                except Exception as e:
                    print(f"[WINDOW-SUMMARY] Failed to delete {src}: {e}")

            for rep in repaired_files:
                try:
                    if os.path.exists(rep):
                        os.remove(rep)
                except Exception:
                    pass

            if merged_out and os.path.exists(merged_out):
                try:
                    os.remove(merged_out)
                    print(f"[WINDOW-SUMMARY] Deleted merged temp → {os.path.basename(merged_out)}")
                except Exception:
                    pass

            print(f"[WINDOW-SUMMARY] ✅ Window {w_start.strftime('%H:%M')}→{w_end.strftime('%H:%M')} COMPLETE")
        else:
            print(f"[WINDOW-SUMMARY] ⚠ Summary not created, KEEPING all clips")

    except Exception as e:
        print(f"[WINDOW-SUMMARY] ⚠ Error: {e}")
        print(f"[WINDOW-SUMMARY] KEEPING all clips for retry")

    print(f"{'='*60}\n")


# ============================================================
# BACKGROUND SUMMARIZATION HELPER
# ============================================================

def start_background_summary(camera_name, video_dir, highlight_dir,
                             w_start, w_end, files):
    """
    Run summarize_window_files in a separate process so that
    live recording + crowd counting continue during summarization.
    """
    if not files:
        return

    try:
        # Pass a copy of the list so later mutations don't affect the child
        proc_files = list(files)
        p = Process(
            target=summarize_window_files,
            args=(camera_name, video_dir, highlight_dir, w_start, w_end, proc_files),
            daemon=True,
        )
        p.start()
        print(
            f"[WINDOW-SUMMARY] Background process started "
            f"PID={p.pid} for window {w_start.strftime('%H:%M')}→{w_end.strftime('%H:%M')}"
        )
    except Exception as e:
        print(f"[WINDOW-SUMMARY] Failed to start background process: {e}")


# ============================================================
# MAIN
# ============================================================


def start_ipc_server_in_background():
    thread = threading.Thread(target=ipc_server, daemon=True)
    thread.start()
    print("[TU Device] IPC server running in background thread")


def main():
    print("\n================ EDGE VIDEO ANALYTICS =================\n")

    #publish_status()

    #last_heartbeat = time.time()

    start_ipc_server_in_background()
    print("registered the version in memory, now fota can access this information")
    
    if not check_ffmpeg():
        print("Continuing without highlights...\n")

    cfg = load_runtime_config()

    # ── CONFIG ──
    use_existing = False

    if cfg:
        print("Existing configuration found:\n")
        print(json.dumps(cfg, indent=4))
        if sys.stdin.isatty():
            use = input("\nUse this configuration? (Y/n): ").strip().lower()
        else:
            print("Non-interactive mode detected → auto-using existing config")
            use = "y"
        if use in ["", "y", "yes"]:
            use_existing = True
        else:
            cfg = None

    decoder = detect_decoder()

    if use_existing and cfg:
        print("\n Using existing configuration...\n")
        ip = cfg["dvr"]["ip"]
        user = cfg["dvr"]["username"]
        pwd = cfg["dvr"]["password"]
        port = cfg["dvr"]["port"]
        rtsp_url = cfg["camera"]["rtsp_url"]
        camera_name = cfg["camera"]["name"]
        start_cfg = cfg["time_window"]["start"]
        stop_cfg = cfg["time_window"]["stop"]

    else:
        print("Trying DVR auto-detect...")
        auto_ip = auto_detect_dvr_ip()

        if auto_ip:
            print(f"Using auto-detected DVR IP: {auto_ip}")
            ip = auto_ip
            _, user, pwd, port = get_dvr_details(skip_ip=True)
        else:
            print("⚠ DVR not detected. Asking user.")
            ip, user, pwd, port = get_dvr_details()

        print("\n Analytics Time Window")
        start_cfg = parse_time_input("Start Time")
        stop_cfg = parse_time_input("Stop  Time")

        cameras = discover_cameras(ip, user, pwd, port)
        print("\nNo GUI available. Selecting Camera 0 automatically.")
        cam_index = 7

        if cam_index is None:
            print("❌ Camera preview failed.")
            print("👉 RTSP URLs are likely incorrect (404 error).")
            print("Exiting setup safely.")
            return

        cfg = {
            "dvr": {
                "ip": ip,
                "username": user,
                "password": pwd,
                "port": port
            },
            "camera": {
                "index": cam_index,
                "name": f"camera_{cam_index}",
                "rtsp_url": cameras[cam_index][1]
            },
            "time_window": {
                "start": start_cfg,
                "stop": stop_cfg
            }
        }
        save_runtime_config(cfg)
        rtsp_url = cfg["camera"]["rtsp_url"]
        camera_name = cfg["camera"]["name"]

    # ── STARTUP RECOVERY ──
    try:
        os.makedirs(VIDEO_DIR, exist_ok=True)
        os.makedirs(HIGHLIGHT_DIR, exist_ok=True)
        recover_three_windows_once(VIDEO_DIR, HIGHLIGHT_DIR, start_cfg, stop_cfg)
    except Exception as e:
        print(f"[RECOVERY-3WIN] Startup recovery error: {e}")
    print(" Background recovery (3 anchored windows) completed")

    # ── INITIALIZE ──
    window_files = []
    last_window_idx = None
    last_w_start = None
    last_w_end = None
    recorder = None
    record_path = None

    cap = open_rtsp(rtsp_url, decoder)
    #sampler = CrowdSampler(cam_name=camera_name, sample_interval=20)
    #sampler.set_time_window(start_cfg, stop_cfg)
    sampler = None
    network_monitor = NetworkMonitor()
    os.makedirs(VIDEO_DIR, exist_ok=True)

    print(" Analytics running (Ctrl+C to stop)\n")

    Process(target=daily_retention_worker, daemon=True).start()
    print(" 15-day highlight retention policy running")

    # ── MAIN LOOP ──
    stop_logged = False

    try:
        while True:
            windows = get_anchored_windows_for_today(start_cfg, stop_cfg)
            now_dt = datetime.now()

            # WAIT BEFORE START
            if now_dt < windows[0][0]:
                stop_logged = False
                time.sleep(1)
                continue

            # ── AFTER STOP TIME ──
            if now_dt >= windows[-1][1]:
                # Summarize last window if clips pending
                if window_files and last_w_start and last_w_end:
                    print(f"\n[LIVE] Daily stop reached. Summarizing window ({last_w_start.strftime('%H:%M')}→{last_w_end.strftime('%H:%M')}) with {len(window_files)} clips...")
                    try:
                        start_background_summary(
                            camera_name=camera_name,
                            video_dir=VIDEO_DIR,
                            highlight_dir=HIGHLIGHT_DIR,
                            w_start=last_w_start,
                            w_end=last_w_end,
                            files=window_files,
                        )
                    except Exception as e:
                        print(f"[LIVE-MERGE] Error: {e}")

                    # Clear local tracking (child has its own copy)
                    window_files = []
                    last_window_idx = None
                    last_w_start = None
                    last_w_end = None

                if not stop_logged:
                    print(" Time window completed → waiting for next schedule")
                    stop_logged = True
                time.sleep(60)
                continue

            # ── WHICH WINDOW? ──
            w_idx, w_start, w_end = which_window(now_dt, windows)
            if w_idx is None:
                time.sleep(1)
                continue

            # ══════════════════════════════════════════════════════════════
            # ✅ FIX: WINDOW TRANSITION & FIRST WINDOW HANDLING
            # ══════════════════════════════════════════════════════════════
            
            if last_window_idx is not None and w_idx != last_window_idx:
                # ── WINDOW TRANSITION: Summarize PREVIOUS window ──
                if window_files and last_w_start and last_w_end:
                    print(f"\n[LIVE] Window {last_window_idx+1} ended ({last_w_start.strftime('%H:%M')}→{last_w_end.strftime('%H:%M')})")
                    print(f"[LIVE] Summarizing {len(window_files)} clips BEFORE entering window {w_idx+1}...")
                    try:
                        start_background_summary(
                            camera_name=camera_name,
                            video_dir=VIDEO_DIR,
                            highlight_dir=HIGHLIGHT_DIR,
                            w_start=last_w_start,
                            w_end=last_w_end,
                            files=window_files,
                        )
                    except Exception as e:
                        print(f"[LIVE-MERGE] Error: {e}")

                    # Clear local tracking (child has its own copy)
                    window_files = []

                # Scan for orphaned clips from previous run for NEW window
                orphaned_clips = scan_existing_clips_for_window(camera_name, VIDEO_DIR, w_start, w_end)
                if orphaned_clips:
                    print(f"[LIVE] Found {len(orphaned_clips)} orphaned clips from previous run:")
                    for f in orphaned_clips:
                        print(f"  → {os.path.basename(f)}")
                    # ✅ ADD orphaned clips to window_files
                    window_files.extend(orphaned_clips)
                    print(f"[LIVE] Window clips: {len(window_files)} total (from recovery)")
                print(f"[LIVE] Entered window {w_idx+1}: {w_start.strftime('%H:%M')} → {w_end.strftime('%H:%M')}")

            elif last_window_idx is None:
                # ── FIRST WINDOW: Scan for orphaned clips ──
                orphaned_clips = scan_existing_clips_for_window(camera_name, VIDEO_DIR, w_start, w_end)
                if orphaned_clips:
                    print(f"[LIVE] Found {len(orphaned_clips)} orphaned clips from previous run:")
                    for f in orphaned_clips:
                        print(f"  → {os.path.basename(f)}")
                    # ✅ ADD orphaned clips to window_files
                    window_files.extend(orphaned_clips)
                    print(f"[LIVE] Window clips: {len(window_files)} total (from recovery)")
                print(f"[LIVE] Entered window {w_idx+1}: {w_start.strftime('%H:%M')} → {w_end.strftime('%H:%M')}")

            # ══════════════════════════════════════════════════════════════

            last_window_idx = w_idx
            last_w_start = w_start
            last_w_end = w_end

            # ── CHECK DISK SPACE ──
            if not check_disk_space(min_gb=2):
                print("⚠ Disk space low! Cleaning old files...")
                try:
                    all_recs = []
                    for f in os.listdir(VIDEO_DIR):
                        if f.endswith('.mp4') and not any(p in f for p in ['_merged', '_fixed', '_summary']):
                            fpath = os.path.join(VIDEO_DIR, f)
                            all_recs.append((fpath, os.path.getmtime(fpath)))
                    
                    all_recs.sort(key=lambda x: x[1])
                    
                    for old_path, _ in all_recs[:5]:
                        if os.path.exists(old_path):
                            os.remove(old_path)
                            print(f"[CLEANUP] Deleted: {os.path.basename(old_path)}")
                    
                    if os.path.exists(HIGHLIGHT_DIR):
                        cutoff = time.time() - (7 * 24 * 3600)
                        for cam in os.listdir(HIGHLIGHT_DIR):
                            cam_path = os.path.join(HIGHLIGHT_DIR, cam)
                            if os.path.isdir(cam_path):
                                for date_folder in os.listdir(cam_path):
                                    folder_path = os.path.join(cam_path, date_folder)
                                    if os.path.isdir(folder_path):
                                        if os.path.getmtime(folder_path) < cutoff:
                                            shutil.rmtree(folder_path)
                                            print(f"[CLEANUP] Deleted old highlight: {date_folder}")
                except Exception as e:
                    print(f"[CLEANUP] Error: {e}")
                
                if not check_disk_space(min_gb=1):
                    print("❌ Still critically low! Skipping this recording cycle...")
                    time.sleep(60)
                    continue

            # ── RECORDING PATH ──
            # ✅ FIX: Use fresh timestamp (seconds) and small unique suffix to avoid collisions
            current_time = datetime.now()
            date_str = current_time.strftime("%Y-%m-%d")
            time_str = current_time.strftime("%H-%M-%S")
            base_name = f"{camera_name}_{date_str}_{time_str}.mp4"
            record_path = os.path.join(VIDEO_DIR, base_name)
            # If the path already exists (rare), append a short uuid suffix
            if os.path.exists(record_path):
                import uuid
                short = uuid.uuid4().hex[:8]
                record_path = os.path.join(VIDEO_DIR, f"{camera_name}_{date_str}_{time_str}_{short}.mp4")
            
            # Ensure directory exists and is writable
            os.makedirs(VIDEO_DIR, exist_ok=True)
            print(f"[RECORDING] Path: {record_path}")
            print(f"[RECORDING] Dir writable: {os.access(VIDEO_DIR, os.W_OK)}")

            # ── ENSURE CAP IS VALID ──
            if cap is None or not cap.isOpened():
                print("⚠ Camera not available. Reconnecting...")
                cap = reconnect_rtsp(None, rtsp_url, decoder)
                
                if cap is None:
                    print("[IP-CHECK] Current RTSP failed. Initiating safe IP check...")
                    
                    validator = DVRIPValidator(
                        username=cfg["dvr"]["username"],
                        password=cfg["dvr"]["password"],
                        port=cfg["dvr"]["port"],
                        brand=cfg.get("dvr", {}).get("brand", "generic")
                    )
                    validator.set_decoder(decoder)
                    
                    old_ip = cfg["dvr"]["ip"]
                    camera_channel = cfg["camera"].get("index", 1) + 1
                    
                    if validator.is_old_ip_working(old_ip, camera_channel):
                        print("[IP-CHECK] Old IP still working - retrying connection...")
                        cap = reconnect_rtsp(None, rtsp_url, decoder, retries=5)
                    else:
                        print("[IP-CHECK] Old IP confirmed dead. Scanning network...")
                        potential_ips = scan_for_dvr_ips(port=int(cfg["dvr"]["port"]))
                        potential_ips = [ip for ip in potential_ips if ip != old_ip]
                        
                        for new_ip in potential_ips:
                            should_switch, new_rtsp_url, reason = validator.safe_switch_ip(
                                old_ip=old_ip,
                                new_ip=new_ip,
                                channel=camera_channel
                            )
                            
                            if should_switch and new_rtsp_url:
                                print(f"[IP-CHECK] ✅ Switching to new IP: {new_ip}")
                                cfg["dvr"]["ip"] = new_ip
                                cfg["camera"]["rtsp_url"] = new_rtsp_url
                                save_runtime_config(cfg)
                                rtsp_url = new_rtsp_url
                                cap = reconnect_rtsp(None, rtsp_url, decoder)
                                break
                            else:
                                print(f"[IP-CHECK] Skipping {new_ip}: {reason}")
                
                if cap is None or not cap.isOpened():
                    print("⚠ Still no camera. Waiting 30s before retry...")
                    time.sleep(30)
                    continue

            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

            # ══════════════════════════════════════════════════════════════
            # ✅ SMART RECORDING DURATION CALCULATION
            # ══════════════════════════════════════════════════════════════
            
            # Calculate remaining time in current window
            time_remaining_in_window = int((w_end - now_dt).total_seconds())
            
            # Calculate window total duration (for reference)
            window_total_duration = int((w_end - w_start).total_seconds())
            
            # Determine recording duration
            if RECORD_MINUTES == 0:
                # AUTO MODE: Record for remaining window time (1 clip per window)
                recording_duration = time_remaining_in_window
                print(f"[RECORDING] AUTO MODE: Recording for remaining window time")
            else:
                # FIXED MODE: Use configured minutes, but limit to remaining window time
                configured_duration = RECORD_MINUTES * 60
                recording_duration = min(configured_duration, time_remaining_in_window)
                
                if configured_duration > time_remaining_in_window:
                    print(f"[RECORDING] Duration limited: {configured_duration//60}min → {time_remaining_in_window//60}min (window ends)")
            
            # Format for display
            rec_hours = recording_duration // 3600
            rec_mins = (recording_duration % 3600) // 60
            rec_secs = recording_duration % 60
            
            print(f"[RECORDING] Window: {w_start.strftime('%H:%M')} → {w_end.strftime('%H:%M')} ({window_total_duration//60} min total)")
            print(f"[RECORDING] Remaining in window: {time_remaining_in_window//60} min")
            print(f"[RECORDING] This clip duration: {rec_hours}h {rec_mins}m ({recording_duration}s)")
            
            # ══════════════════════════════════════════════════════════════

            # Skip starting very short recordings to avoid tiny unusable clips
            if recording_duration < MIN_ACCEPTABLE_RECORD_SEC:
                print(f"[RECORDING] Skipping very short recording ({recording_duration}s < {MIN_ACCEPTABLE_RECORD_SEC}s).")
                # Small sleep to avoid tight loop at window end
                time.sleep(2)
                continue

            # ── START RECORDING ──
            recorder = VideoRecorder(record_path, rtsp_url, (w, h))
            recorder.start_time = time.time()
            
            success = recorder.start(duration=recording_duration)
            
            if not success:
                print(f"[RECORDING] ❌ Failed to start recording!")
                time.sleep(5)
                continue
            
            print(f"\n Recording → {record_path} (duration: {recording_duration}s)")

            # ══════════════════════════════════════════════════════════════
            # ✅ FIX: Use recording_duration for end_time calculation
            # ══════════════════════════════════════════════════════════════
            end_time = time.time() + recording_duration

            last_stat = 0

            # ── RECORDING LOOP ──
            while time.time() < end_time:
                if not recorder.is_recording():
                    print("[RECORDING] ⚠ FFmpeg stopped/stalled. Ending this clip and starting next one...")
                    break
                # ✅ FIX: Use window end time (w_end) instead of sampler.stop_time
                if datetime.now() >= w_end:
                    print(" Window ended → stopping recording")
                    break

                ok, frame = cap.read()
                if not ok:
                    print(" Frame read failed, reconnecting...")
                    cap = reconnect_rtsp(cap, rtsp_url, decoder)
                    if cap is None or not cap.isOpened():
                        print(" Reconnect failed, stopping this recording cycle")
                        break
                    time.sleep(2)
                    continue

                recorder.push(frame)
                #crowd = sampler.process_frame(frame)
                crowd = 0

                if time.time() - last_stat > 5:
                    stats = health()
                    
                    now = time.time()
                    elapsed = int(now - recorder.start_time)
                    total = int(end_time - recorder.start_time)
                    
                    elapsed_h = elapsed // 3600
                    elapsed_m = (elapsed % 3600) // 60
                    elapsed_s = elapsed % 60
                    
                    total_h = total // 3600
                    total_m = (total % 3600) // 60
                    total_s = total % 60
                    
                    if elapsed_h > 0:
                        elapsed_str = f"{elapsed_h:02d}:{elapsed_m:02d}:{elapsed_s:02d}"
                    else:
                        elapsed_str = f"{elapsed_m:02d}:{elapsed_s:02d}"
                    
                    if total_h > 0:
                        total_str = f"{total_h:02d}:{total_m:02d}:{total_s:02d}"
                    else:
                        total_str = f"{total_m:02d}:{total_s:02d}"
                    
                    timestamp = datetime.now().strftime("%H:%M:%S")
                    
                    print(
                        #f"[{timestamp}] [LIVE] {camera_name} | Crowd={crowd} | "
                        f"[{timestamp}] [LIVE] {camera_name} | "
                        f"Rec: {elapsed_str}/{total_str} | "
                        f"CPU {stats['cpu']:4.1f}% | RAM {stats['ram']:4.1f}%"
                    )
                    
                    #log_crowd_count(camera_name, crowd)
                    last_stat = time.time()
                    
                    network_monitor.update_status(
                        camera_name=camera_name,
                        recording=True,
                        dvr_ip=cfg["dvr"]["ip"],
                        #crowd_count=crowd
                        crowd_count=0
                    )

            # ── STOP RECORDING ──
            if recorder:
                recorder.stop()
                print(f" Recording completed → {record_path}")
                
                # Only add if file exists and has content
                if os.path.exists(record_path) and os.path.getsize(record_path) > 1024:
                    if is_recording_file(record_path):
                        abs_record = os.path.abspath(record_path)
                        existing_abs = [os.path.abspath(f) for f in window_files]
                        if abs_record not in existing_abs:
                            window_files.append(record_path)
                            print(f"[LIVE] ✅ Clip added to window: {os.path.basename(record_path)}")
                        print(f"[LIVE] Window clips: {len(window_files)} total")
                    else:
                        print(f"[LIVE] ⚠ Not a recording file (skipped): {record_path}")
                else:
                    print(f"[LIVE] ⚠ Recording file missing or empty: {record_path}")

            # ── CHECK: Did window end? ──
            now_after = datetime.now()

            if now_after >= w_end:
                print(f"\n[LIVE] Window {w_idx+1} complete ({w_start.strftime('%H:%M')}→{w_end.strftime('%H:%M')})")
                print(f"[LIVE] Summarizing {len(window_files)} clips...")
                try:
                    start_background_summary(
                        camera_name=camera_name,
                        video_dir=VIDEO_DIR,
                        highlight_dir=HIGHLIGHT_DIR,
                        w_start=w_start,
                        w_end=w_end,
                        files=window_files,
                    )
                except Exception as e:
                    print(f"[LIVE-MERGE] Error: {e}")

                # Reset local tracking for new windows
                window_files = []
                last_window_idx = None
                last_w_start = None
                last_w_end = None

    except KeyboardInterrupt:
        print("\n Stopped by user (Ctrl+C).")
        try:
            if recorder is not None:
                recorder.stop()
                print(" Recorder stopped cleanly.")

                if record_path and os.path.exists(record_path):
                    window_files.append(record_path)
                    print(f"[LIVE] Final clip saved: {record_path}")
        except Exception as e:
            print(f" Recorder stop error: {e}")

        print(f"[LIVE] {len(window_files)} clips pending for current window")
        if window_files:
            print(" These will be recovered on next startup:")
            for f in window_files:
                print(f"  → {os.path.basename(f)}")

    finally:
        try:
            sampler.finalize_hours(force=True)
        except Exception as e:
            print(f"⚠ finalize_hours failed: {e}")

        if cap:
            cap.release()
        print(" Clean shutdown completed.")


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":
    main()
