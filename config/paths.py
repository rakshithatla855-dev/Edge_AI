#!/usr/bin/env python3
"""Path Configuration for edge_video_analytics — Phase 1 layout"""
from pathlib import Path

# Project root is edge_video_analytics/
PROJECT_ROOT = Path(__file__).parent.parent

# Data directories
DATA_DIR = PROJECT_ROOT
HL_DIR = PROJECT_ROOT / "highlights"           # highlights/camera_X/YYYY-MM-DD/
LOG_DIR = PROJECT_ROOT / "logs"
CROWD_LOG_DIR = PROJECT_ROOT / "crowd_logs"
TMP_DIR = PROJECT_ROOT / "tmp_clips"
SNAP_DIR = PROJECT_ROOT / "snapshots"
REC_DIR = PROJECT_ROOT / "recordings"

# system_monitor outputs (written by system_monitor/sys.py)
MONITOR_DATA_DIR = PROJECT_ROOT / "system_monitor" / "monitor_data"

# File paths
CREDS_JSON = DATA_DIR / "credentials.json"
CROWD_JSON = CROWD_LOG_DIR / "camera_6" / "crowd_density.json"

# Canonical aggregated metrics file (read by metrics_hourly_upload_service)
# This replaces the old PROJECT_ROOT/system_monitor/system_metrics.json path.
SYSTEM_METRICS_JSON = MONITOR_DATA_DIR / "aggregated_metrics.json"

# Raw 30s samples (read by heartbeat for "latest" snapshot fallback)
RAW_SAMPLES_JSON = MONITOR_DATA_DIR / "raw_samples.json"

# Tiny ~200B status snapshot, refreshed every 30s (primary read for heartbeat)
LATEST_STATUS_JSON = MONITOR_DATA_DIR / "latest_status.json"

# Internet speedtest history
SPEEDTEST_LOG_JSON = MONITOR_DATA_DIR / "speedtest_log.json"

# Create directories if missing
for d in (LOG_DIR, CROWD_LOG_DIR, TMP_DIR, MONITOR_DATA_DIR):
    d.mkdir(parents=True, exist_ok=True)

# String versions for compatibility with code that still uses str paths
DATA_DIR_STR = str(DATA_DIR)
HL_DIR_STR = str(HL_DIR)
LOG_DIR_STR = str(LOG_DIR)
CROWD_LOG_DIR_STR = str(CROWD_LOG_DIR)
TMP_DIR_STR = str(TMP_DIR)
SNAP_DIR_STR = str(SNAP_DIR)
REC_DIR_STR = str(REC_DIR)
CREDS_JSON_STR = str(CREDS_JSON)
CROWD_JSON_STR = str(CROWD_JSON)
SYSTEM_METRICS_JSON_STR = str(SYSTEM_METRICS_JSON)
RAW_SAMPLES_JSON_STR = str(RAW_SAMPLES_JSON)
LATEST_STATUS_JSON_STR = str(LATEST_STATUS_JSON)

# For backward compatibility
USB_BASE = str(PROJECT_ROOT)
