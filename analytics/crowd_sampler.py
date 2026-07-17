#!/usr/bin/env python3
# -- coding: utf-8 --

import os
import time
import json
from datetime import datetime
from ultralytics import YOLO
import torch
import cv2
import numpy as np
from collections import deque


class CrowdSampler:
    """
    Crowd Density Sampler (Person-based detection)

    Features:
    - YOLO person detection
    - IR/night filtering
    - Daytime stability smoothing (improved)
    - JSON logging
    - Time window support
    """

    def __init__(
        self,
        cam_name,
        sample_interval=2,
        model_path="yolov8m.pt",
        json_dir="logs"
    ):

        self.cam_name = cam_name
        self.sample_interval = sample_interval
        self.last_sample_time = 0
        self.last_count = 0

        self.start_time = None
        self.stop_time = None

        # Device selection
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        torch.set_num_threads(2)

        # Load YOLO
        self.model = YOLO(model_path)
        self.model.to(self.device)
        self.model.fuse()

        print(f"[CrowdSampler] {cam_name} | device={self.device} | mode=person")

        # IR filter state
        self._ir_count_streak = 0
        self._ir_last_count = 0

        # Daytime smoothing — REDUCED buffer for faster response (was 15)
        self._day_buffer = deque(maxlen=5)

        self._resolution_logged = False

        # JSON logging
        os.makedirs(json_dir, exist_ok=True)
        self.json_path = os.path.join(json_dir, "crowd_counts.json")

        if not os.path.exists(self.json_path):
            with open(self.json_path, "w") as f:
                json.dump({}, f, indent=4)

    # --------------------------------------------------
    def set_time_window(self, start_str, stop_str):

        today = datetime.now().date()

        self.start_time = datetime.strptime(
            f"{today} {start_str}", "%Y-%m-%d %H:%M"
        )

        self.stop_time = datetime.strptime(
            f"{today} {stop_str}", "%Y-%m-%d %H:%M"
        )

    # --------------------------------------------------
    def _is_ir_frame(self, frame):

        try:
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
            sat = hsv[:, :, 1]
            return np.mean(sat) < 15
        except:
            return False

    # --------------------------------------------------
    def _log_json(self, count):

        now = datetime.now()
        day = now.strftime("%Y-%m-%d")

        entry = {
            "time": now.strftime("%H:%M:%S"),
            "count": count
        }

        try:

            if os.path.exists(self.json_path):
                with open(self.json_path, "r") as f:
                    data = json.load(f)
            else:
                data = {}

            data.setdefault(self.cam_name, {})
            data[self.cam_name].setdefault(day, [])
            data[self.cam_name][day].append(entry)

            with open(self.json_path, "w") as f:
                json.dump(data, f, indent=4)

        except:
            pass

    # --------------------------------------------------
    def _get_detection_settings(self, frame_w, frame_h):
        """
        Improved settings:
        - Lower confidence (catches partial/occluded people)
        - Higher IoU (prevents merging close people)
        - Dynamic imgsz (better for each resolution)
        """
        is_full_hd = frame_w >= 1920 or frame_h >= 1080
        is_hd = frame_w >= 1280 or frame_h >= 720

        if is_full_hd:
            return {
                "mode": "Person-FHD",
                "conf": 0.15,      # Lowered (was 0.25)
                "iou": 0.50,       # Increased (was 0.45)
                "imgsz": 1280      # Larger input for FHD
            }

        elif is_hd:
            return {
                "mode": "Person-HD",
                "conf": 0.15,      # Lowered (was 0.20)
                "iou": 0.50,       # Increased (was 0.45)
                "imgsz": 960
            }

        else:
            return {
                "mode": "Person-LowRes",
                "conf": 0.10,      # Lowered (was 0.15)
                "iou": 0.45,       # Increased (was 0.40)
                "imgsz": 640
            }

    # --------------------------------------------------
    def _filter_small_detections(self, boxes, frame_h, frame_w):
        """
        Remove detections that are too small to be real people.
        Prevents false negatives from tiny boxes.
        """
        min_height_ratio = 0.05   # Min 5% of frame height
        min_width_ratio = 0.02    # Min 2% of frame width
        
        valid_boxes = []
        
        for box in boxes:
            x1, y1, x2, y2 = box.xyxy[0].cpu().numpy()
            box_h = y2 - y1
            box_w = x2 - x1
            
            if box_h >= frame_h * min_height_ratio and box_w >= frame_w * min_width_ratio:
                valid_boxes.append(box)
        
        return valid_boxes

    # --------------------------------------------------
    def process_frame(self, frame):

        now = time.time()

        if now - self.last_sample_time < self.sample_interval:
            return self.last_count

        self.last_sample_time = now

        try:

            frame_h, frame_w = frame.shape[:2]
            is_night = self._is_ir_frame(frame)

            settings = self._get_detection_settings(frame_w, frame_h)

            if not self._resolution_logged:
                print(f"[CrowdSampler] {self.cam_name} | {frame_w}x{frame_h} | {settings['mode']}")
                self._resolution_logged = True

            # YOLO inference — improved with max_det for crowds
            results = self.model.predict(
                frame,
                imgsz=settings["imgsz"],      # Dynamic size
                classes=[0],                  # person class
                conf=settings["conf"],
                iou=settings["iou"],
                verbose=False,
                device=self.device,
                max_det=50                    # Allow more detections in crowds
            )

            # Count persons — with size filtering
            if results and results[0].boxes is not None and len(results[0].boxes) > 0:
                boxes = results[0].boxes
                # Filter out tiny/false boxes
                valid_boxes = self._filter_small_detections(boxes, frame_h, frame_w)
                count = len(valid_boxes)
            else:
                count = 0

            # Daytime stability filter — IMPROVED (median + smarter threshold)
            if not is_night:

                self._day_buffer.append(count)

                if len(self._day_buffer) >= 3:
                    sorted_buffer = sorted(self._day_buffer)
                    median = sorted_buffer[len(sorted_buffer) // 2]

                    # Only smooth if difference is large (>2 or >50% of median)
                    if abs(count - median) > max(2, median * 0.5):
                        # If count jumps UP (people entering), trust it — don't smooth down
                        if count > median:
                            count = count  # Keep higher value
                        else:
                            count = median  # Smooth downward spikes only
                # If buffer not full yet, just use latest count

            # IR filtering — original logic preserved
            if is_night:

                if count == self._ir_last_count and count > 0:
                    self._ir_count_streak += 1
                else:
                    self._ir_count_streak = 1
                    self._ir_last_count = count

                if self._ir_count_streak < 2:
                    count = 0

            else:

                self._ir_count_streak = 0
                self._ir_last_count = 0

            self.last_count = count

        except Exception as e:
            print(f"[CrowdSampler] error: {e}")

        self._log_json(self.last_count)

        return self.last_count

    # --------------------------------------------------
    def finalize_hours(self, force=False):
        return []

    # --------------------------------------------------
    def close(self):
        pass
