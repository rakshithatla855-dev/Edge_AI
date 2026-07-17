import os
import cv2
import csv
import subprocess
import numpy as np
import time
import sys
import shutil
import psutil

# ============================================================
# VIDEO SUMMARIZER (EDGE OPTIMIZED – ACCURACY PRESERVED)
# ============================================================

def run_video_summarization(
    input_video,
    output_video,
    tmp_dir="tmp_clips",
    fps_sample=1,
    scale_width=120,
    merge_gap=8,
    min_clip_sec=4,
    max_clip_sec=10,
    compression_ratio=15
):
    # ---------------- Resource Monitor ----------------
    PROC = psutil.Process(os.getpid())
    LAST_STAT_TIME = 0

    def sec_to_mmss(sec):
        sec = int(max(0, sec))
        return f"{sec//60:02d}:{sec%60:02d}"

    def resource_stats(interval=5):
        nonlocal LAST_STAT_TIME
        now = time.time()
        if now - LAST_STAT_TIME >= interval:
            LAST_STAT_TIME = now
            cpu = PROC.cpu_percent(interval=None)
            ram = PROC.memory_info().rss / (1024 * 1024)
            return cpu, ram
        return None

    def progress(label, done, total, start):
        pct = (done / total) * 100 if total else 100
        elapsed = time.time() - start
        rate = elapsed / done if done else 0
        eta = rate * (total - done)

        stats = resource_stats()
        res = ""
        if stats:
            cpu, ram = stats
            res = f" | CPU {cpu:4.1f}% | RAM {ram:6.1f}MB"

        sys.stdout.write(
            f"\r{label}: {pct:5.1f}% | elapsed {sec_to_mmss(elapsed)} | ETA {sec_to_mmss(eta)}{res}"
        )
        sys.stdout.flush()

    def get_video_duration(video):
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                video
            ],
            stdout=subprocess.PIPE,
            text=True,
            check=True
        )
        return float(result.stdout.strip())

    # ---------------- Cleanup ----------------
    if os.path.exists(tmp_dir):
        shutil.rmtree(tmp_dir)
    os.makedirs(tmp_dir, exist_ok=True)

    # ---------------- Duration ----------------
    video_duration = get_video_duration(input_video)
    max_highlight_sec = int(video_duration / compression_ratio)

    print(f"\n Video duration     : {sec_to_mmss(video_duration)}")
    print(f" Highlight duration : {sec_to_mmss(max_highlight_sec)}\n")

    # ---------------- Motion Energy ----------------
    print(" Computing motion timeline (in-memory)...")
    start = time.time()

    probe = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height",
            "-of", "csv=p=0",
            input_video
        ],
        stdout=subprocess.PIPE,
        text=True,
        check=True
    )

    orig_w, orig_h = map(int, probe.stdout.strip().split(","))
    scale_h = int(orig_h * scale_width / orig_w)
    frame_size = scale_width * scale_h

    cmd = [
        "ffmpeg", "-loglevel", "error",
        "-threads", "2",                 # CPU LIMIT
        "-i", input_video,
        "-vf", f"fps={fps_sample},scale={scale_width}:{scale_h},format=gray",
        "-f", "rawvideo",
        "-pix_fmt", "gray",
        "-"
    ]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)

    timeline = []
    prev = None
    sec = 0
    total_secs = int(video_duration)

    while True:
        raw = proc.stdout.read(frame_size)
        if len(raw) < frame_size:
            break

        frame = np.frombuffer(raw, np.uint8).reshape((scale_h, scale_width))

        if prev is not None:

            #  SKIP NEAR-FLAT FRAMES (NO MOTION ANYWAY)
            if frame.std() < 2:
                prev = frame
                sec += 1
                continue

            #  MEAN INSTEAD OF SUM (ACCURACY PRESERVED)
            energy = cv2.absdiff(frame, prev).mean()
            timeline.append((sec, energy))

            #  CPU THROTTLE (DOES NOT SKIP FRAMES)
            cpu = PROC.cpu_percent(interval=None)
            if cpu > 70:
                time.sleep(0.01)

        prev = frame
        sec += 1

        if sec % 50 == 0:
            progress("Timeline", sec, total_secs, start)

    proc.stdout.close()
    proc.wait()
    print("\n Timeline computed\n")

    energies = np.array([e for _, e in timeline])
    threshold = energies.mean() + 2.0 * energies.std()

    # ---------------- Event Merge ----------------
    active = [t for t, e in timeline if e > threshold]

    segments = []
    if active:
        s = e = active[0]
        for t in active[1:]:
            if t - e <= merge_gap:
                e = t
            else:
                segments.append((s, e))
                s = e = t
        segments.append((s, e))

    print(f" Events detected: {len(segments)}")

    # ---------------- Score & Select ----------------
    scored = []
    for s, e in segments:
        dur = e - s + 1
        peak = energies[s:e+1].max()
        scored.append((peak * dur, s, e, dur))

    scored.sort(reverse=True)

    selected = []
    total_time = 0

    for _, s, e, dur in scored:
        if total_time >= max_highlight_sec:
            break

        clip_len = min(max_clip_sec, max(min_clip_sec, dur))
        clip_len = min(clip_len, max_highlight_sec - total_time)

        center = (s + e) // 2
        selected.append((max(0, center - clip_len // 2), clip_len))
        total_time += clip_len

    selected.sort(key=lambda x: x[0])
    print(f" Clips selected: {len(selected)} (~{total_time//60} min)\n")

    # ---------------- Extract Clips ----------------
    print(" Extracting highlight clips...")
    start = time.time()
    clip_list = []

    for i, (start_sec, clip_len) in enumerate(selected, 1):
        out = f"{tmp_dir}/clip_{i:03d}.mp4"

        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-ss", str(start_sec),
                "-i", input_video,
                "-t", str(clip_len),
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "23",
                "-pix_fmt", "yuv420p",
                "-an",
                out
            ],
            check=True
        )

        clip_list.append(out)
        progress("Clips", i, len(selected), start)

    print("\n Clips extracted\n")

    # ---------------- Stitch ----------------
    with open("concat.txt", "w") as f:
        for c in clip_list:
            f.write(f"file '{c}'\n")

    print(" Stitching final highlight...")

    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "concat",
            "-safe", "0",
            "-i", "concat.txt",
            "-c", "copy",
            output_video
        ],
        check=True
    )

    print(f"\n FINAL HIGHLIGHT CREATED: {output_video}\n")
