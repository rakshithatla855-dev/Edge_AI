USB_BASE = "/home/scl/Krishna_TU/edge_video_analytics"
YOLO_MODEL = f"{USB_BASE}/models/yolov8m.pt"

TARGET_FPS = 1
TEMPORAL_WINDOW = 12
RECORD_SECONDS = 16800
LATENCY_MS = 50
CAM_NAME = "Jeston_CAM"

from config.paths import (
    SNAP_DIR,
    REC_DIR,
    HL_DIR,
    LOG_DIR,
    TMP_DIR,
    CROWD_JSON,
    CREDS_JSON,
)

ML_START_TIME = "08:00"
ML_END_TIME   = "22:00"
