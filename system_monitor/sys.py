#!/usr/bin/env python3
"""
System Monitor — Phase 1 (Third Umpire edge metrics writer)

Three concurrent threads:
  1. RawCollector  — every 30s; samples cpu/ram/temp/disk/lan-throughput/net-errors
  2. SpeedTester   — every 30 min; runs real internet speedtest
  3. Aggregator    — every 30 min, aligned to :00 / :30; emits aggregated row
                     with nested {avg, max, max_at} per metric

Outputs (all under monitor_data/, anchored to this file's folder):
  - raw_samples.json        : firehose, 30s resolution, retained MAX_DAYS days
                              read by heartbeat_service for "latest" snapshot
  - aggregated_metrics.json : 30-min buckets, nested schema, retained MAX_DAYS
                              read by metrics_hourly_upload_service
  - speedtest_log.json      : history of real internet speed measurements
  - latest_status.json      : tiny snapshot (~200 bytes); refreshed every 30s
                              read by heartbeat_service for realtime widget

  Aggregated buckets use nested cpu.max_at / ram.max_at / temp.max_at;
  metrics_hourly_upload_service maps those to VPS columns cpu_max_at,
  ram_max_at, temp_max_at.
"""

import json
import os
import time
import tempfile
import threading
import logging
import subprocess
from datetime import datetime
from pathlib import Path

import psutil

try:
    import speedtest as speedtest_lib
except ImportError:
    speedtest_lib = None  # SpeedTester thread will log a warning and exit


# ============================================================
# CONFIG — paths anchored to this script's folder (CWD-independent)
# ============================================================
SCRIPT_DIR = Path(__file__).resolve().parent
BASE_DIR = SCRIPT_DIR / "monitor_data"

RAW_FILE = BASE_DIR / "raw_samples.json"
AGG_FILE = BASE_DIR / "aggregated_metrics.json"
SPEED_FILE = BASE_DIR / "speedtest_log.json"
STATUS_FILE = BASE_DIR / "latest_status.json"   # for heartbeat

RAW_INTERVAL_SEC = 30
AGG_INTERVAL_MIN = 30
SPEED_INTERVAL_MIN = 30

MAX_DAYS = 30


# ============================================================
# LOGGING
# ============================================================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("monitor")


# ============================================================
# STOP EVENT — clean shutdown for all threads
# ============================================================
_stop_event = threading.Event()


# ============================================================
# SHARED INTERNET SNAPSHOT (in-memory, thread-safe)
# ============================================================
speed_lock = threading.Lock()
latest_speed = {
    "download_mbps": None,
    "upload_mbps": None,
    "ping_ms": None,
    "measured_at": None,
}


def set_speed(data):
    with speed_lock:
        latest_speed.update(data)


def get_speed():
    with speed_lock:
        return dict(latest_speed)


# ============================================================
# FILE HELPERS
# ============================================================
def read_json(path):
    """Read JSON list. Returns [] for missing or corrupt files."""
    try:
        with open(path, "r") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except FileNotFoundError:
        return []
    except json.JSONDecodeError as e:
        log.warning(f"Corrupted JSON in {path}, resetting. Error: {e}")
        return []


def write_json(path, data):
    """Atomic JSON write via temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json_object(path, obj):
    """Atomic write of a JSON object (not list). Used for latest_status.json."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def drop_old_days(records):
    """Keep only the latest MAX_DAYS distinct days, based on the 'day' field."""
    days = sorted({r["day"] for r in records if "day" in r})
    while len(days) > MAX_DAYS:
        oldest = days.pop(0)
        records = [r for r in records if r.get("day") != oldest]
    return records


# ============================================================
# SENSOR HELPERS
# ============================================================
def get_cpu_temperature():
    """Return CPU temperature in °C, or None if unavailable on this platform."""
    try:
        temps = psutil.sensors_temperatures()
        if not temps:
            return None
        # Pi 5 / Pi 4 expose 'cpu_thermal'; x86 typically 'coretemp'
        for key in ("cpu_thermal", "coretemp", "k10temp", "acpitz"):
            if key in temps and temps[key]:
                return round(temps[key][0].current, 2)
        # Fallback: any first sensor
        first_key = next(iter(temps))
        if temps[first_key]:
            return round(temps[first_key][0].current, 2)
    except Exception:
        pass
    return None


def get_disk_usage_percent(mount_point="/"):
    """Disk usage percent for a given mount point. Returns None on failure."""
    try:
        return round(psutil.disk_usage(mount_point).percent, 2)
    except Exception:
        return None


def measure_lan_throughput(sample_window_sec=0.5):
    """
    Measure instantaneous LAN throughput by sampling net_io_counters twice.
    Returns (upload_kbps, download_kbps, errors_in, errors_out, drops_in, drops_out).
    Values are KB/s. Errors/drops are deltas over the sample window.
    """
    try:
        c1 = psutil.net_io_counters()
        time.sleep(sample_window_sec)
        c2 = psutil.net_io_counters()
        up_kbps = round((c2.bytes_sent - c1.bytes_sent) / 1024 / sample_window_sec, 2)
        down_kbps = round((c2.bytes_recv - c1.bytes_recv) / 1024 / sample_window_sec, 2)
        err_in = max(0, c2.errin - c1.errin)
        err_out = max(0, c2.errout - c1.errout)
        drop_in = max(0, c2.dropin - c1.dropin)
        drop_out = max(0, c2.dropout - c1.dropout)
        return up_kbps, down_kbps, err_in, err_out, drop_in, drop_out
    except Exception as e:
        log.error(f"LAN throughput measurement failed: {e}")
        return None, None, 0, 0, 0, 0


# ============================================================
# RAW COLLECTOR — every 30s
# ============================================================
class RawCollector(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="RawCollector")

    def run(self):
        log.info("RawCollector started.")
        # Prime psutil cpu_percent so the first real call returns a sensible value
        psutil.cpu_percent(interval=None)

        while not _stop_event.is_set():
            try:
                sample = self.collect()

                # Append to raw log
                raw = read_json(RAW_FILE)
                raw.append(sample)
                raw = drop_old_days(raw)
                write_json(RAW_FILE, raw)

                # Refresh latest_status.json for the heartbeat
                self.write_status_snapshot(sample)

                log.debug(f"Raw sample: {sample}")
            except Exception as e:
                log.error(f"RawCollector error: {e}", exc_info=True)

            _stop_event.wait(RAW_INTERVAL_SEC)

        log.info("RawCollector stopped.")

    def collect(self):
        now = datetime.now()
        up_kbps, down_kbps, err_in, err_out, drop_in, drop_out = measure_lan_throughput()

        return {
            "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
            "day": now.strftime("%Y-%m-%d"),
            "cpu_percent": round(psutil.cpu_percent(interval=None), 2),
            "ram_percent": round(psutil.virtual_memory().percent, 2),
            "temp_c": get_cpu_temperature(),
            "disk_percent": get_disk_usage_percent("/"),
            "lan_upload_kbps": up_kbps,
            "lan_download_kbps": down_kbps,
            "net_errors_in": err_in,
            "net_errors_out": err_out,
            "net_drops_in": drop_in,
            "net_drops_out": drop_out,
        }

    def write_status_snapshot(self, sample):
        """
        Write a small JSON object for the heartbeat to read.
        Combines latest raw sample + latest internet speedtest + uptime.
        """
        try:
            speed = get_speed()
            try:
                boot_ts = psutil.boot_time()
                uptime_s = int(time.time() - boot_ts)
            except Exception:
                uptime_s = None

            snapshot = {
                "updated_at": sample["timestamp"],
                "cpu_percent": sample.get("cpu_percent"),
                "ram_percent": sample.get("ram_percent"),
                "temp_c": sample.get("temp_c"),
                "disk_percent": sample.get("disk_percent"),
                "lan_upload_kbps": sample.get("lan_upload_kbps"),
                "lan_download_kbps": sample.get("lan_download_kbps"),
                "internet_download_mbps": speed.get("download_mbps"),
                "internet_upload_mbps": speed.get("upload_mbps"),
                "ping_ms": speed.get("ping_ms"),
                "internet_measured_at": speed.get("measured_at"),
                "uptime_seconds": uptime_s,
            }
            write_json_object(STATUS_FILE, snapshot)
        except Exception as e:
            log.error(f"Failed to write latest_status.json: {e}")


# ============================================================
# SPEEDTEST — every 30 minutes
# ============================================================
class SpeedTester(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="SpeedTester")

    def run(self):
        if speedtest_lib is None:
            log.warning("speedtest-cli not installed; SpeedTester thread exiting.")
            return

        log.info("SpeedTester started.")
        while not _stop_event.is_set():
            try:
                st = speedtest_lib.Speedtest()
                st.get_best_server()
                st.download()
                st.upload()
                r = st.results.dict()

                measured_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                entry = {
                    "timestamp": measured_at,
                    "day": datetime.now().strftime("%Y-%m-%d"),
                    "download_mbps": round(r["download"] / 1e6, 2),
                    "upload_mbps": round(r["upload"] / 1e6, 2),
                    "ping_ms": round(r["ping"], 2),
                    "measured_at": measured_at,
                }

                set_speed(entry)

                log_data = read_json(SPEED_FILE)
                log_data.append(entry)
                log_data = drop_old_days(log_data)
                write_json(SPEED_FILE, log_data)

                log.info(f"SpeedTest OK: {entry}")

            except speedtest_lib.SpeedtestException as e:
                log.error(f"SpeedTest failed (network issue): {e}")
            except Exception as e:
                log.error(f"SpeedTest unexpected error: {e}", exc_info=True)

            _stop_event.wait(SPEED_INTERVAL_MIN * 60)

        log.info("SpeedTester stopped.")


# ============================================================
# AGGREGATOR — every 30 min, half-hour aligned
# ============================================================
class Aggregator(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="Aggregator")

    def run(self):
        log.info("Aggregator started.")
        while not _stop_event.is_set():
            try:
                self.wait_next_slot()
                if not _stop_event.is_set():
                    self.aggregate()
            except Exception as e:
                log.error(f"Aggregator error: {e}", exc_info=True)

        log.info("Aggregator stopped.")

    def wait_next_slot(self):
        """Sleep until the next :00 or :30 wall-clock boundary."""
        now = datetime.now()
        if now.minute < 30:
            next_slot = now.replace(minute=30, second=0, microsecond=0)
        else:
            # Roll to next hour, minute 0
            if now.hour == 23:
                # Next day at 00:00
                next_slot = now.replace(hour=0, minute=0, second=0, microsecond=0)
                next_slot = next_slot.replace(day=now.day) + (
                    datetime.fromtimestamp(now.timestamp() + 3600).replace(
                        minute=0, second=0, microsecond=0
                    ) - now.replace(minute=0, second=0, microsecond=0)
                )
            else:
                next_slot = now.replace(hour=now.hour + 1, minute=0, second=0, microsecond=0)

        wait_secs = max(0, (next_slot - datetime.now()).total_seconds())
        log.debug(f"Aggregator sleeping {wait_secs:.1f}s until {next_slot}")
        _stop_event.wait(timeout=wait_secs)

    def aggregate(self):
        """Compute aggregate for the just-completed 30-min bucket."""
        now = datetime.now()
        bucket_min = (now.minute // 30) * 30
        # bucket_time is the start of the bucket we're closing out.
        # If we're in the :00–:29 minutes, we're closing out the previous :30 bucket.
        # If we're in the :30–:59 minutes, we're closing out the :00 bucket of this hour.
        # But aggregator wakes exactly at boundary, so now.minute is 0 or 30.
        # The bucket we just finished is [bucket_time - 30min, bucket_time).
        # We label the bucket by its start, which is bucket_time - 30 min.
        if now.minute == 0:
            # Closed bucket: HH-1:30 → HH:00; label as HH-1:30
            if now.hour == 0:
                bucket_time = now.replace(hour=23, minute=30, second=0, microsecond=0)
                # day-1 ; quick fix: subtract 1 day via timestamp math
                bucket_time = datetime.fromtimestamp(bucket_time.timestamp() - 86400)
            else:
                bucket_time = now.replace(hour=now.hour - 1, minute=30, second=0, microsecond=0)
        else:
            # now.minute == 30 ; closed bucket HH:00 → HH:30 ; label HH:00
            bucket_time = now.replace(minute=0, second=0, microsecond=0)

        raw = read_json(RAW_FILE)
        records = self._records_in_bucket(raw, bucket_time)

        summary = {
            "timestamp": bucket_time.strftime("%Y-%m-%d %H:%M:%S"),
            "day": bucket_time.strftime("%Y-%m-%d"),
            "samples": len(records),
            "cpu": self._stats(records, "cpu_percent"),
            "ram": self._stats(records, "ram_percent"),
            "temperature": self._stats(records, "temp_c"),
            "disk": self._stats(records, "disk_percent"),
            "upload": self._stats(records, "lan_upload_kbps"),
            "download": self._stats(records, "lan_download_kbps"),
            "net_errors_in": sum(r.get("net_errors_in", 0) or 0 for r in records),
            "net_errors_out": sum(r.get("net_errors_out", 0) or 0 for r in records),
            "net_drops_in": sum(r.get("net_drops_in", 0) or 0 for r in records),
            "net_drops_out": sum(r.get("net_drops_out", 0) or 0 for r in records),
        }

        # Attach internet speed snapshot (point-in-time, not aggregated)
        speed = get_speed()
        summary["internet_download_mbps"] = speed.get("download_mbps")
        summary["internet_upload_mbps"] = speed.get("upload_mbps")
        summary["ping_ms"] = speed.get("ping_ms")
        summary["speed_measured_at"] = speed.get("measured_at")

        agg = read_json(AGG_FILE)
        agg.append(summary)
        agg = drop_old_days(agg)
        write_json(AGG_FILE, agg)

        log.info(
            f"Aggregated bucket {bucket_time}: {summary['samples']} samples, "
            f"cpu_max={summary['cpu']['max']}, ram_max={summary['ram']['max']}, "
            f"temp_max={summary['temperature']['max']}"
        )

    @staticmethod
    def _records_in_bucket(raw, bucket_time):
        """Filter raw samples to those falling inside this 30-min bucket."""
        bucket_half = bucket_time.minute // 30  # 0 or 1
        result = []
        for r in raw:
            ts = r.get("timestamp")
            if not ts:
                continue
            try:
                dt = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
            except (ValueError, TypeError):
                continue
            same_hour = (
                dt.year == bucket_time.year
                and dt.month == bucket_time.month
                and dt.day == bucket_time.day
                and dt.hour == bucket_time.hour
            )
            same_half = (dt.minute // 30) == bucket_half
            if same_hour and same_half:
                result.append(r)
        return result

    @staticmethod
    def _stats(records, key):
        """
        Compute {avg, max, max_at} for a metric across records.
        max_at is the timestamp of the sample that produced max.
        Returns {avg: None, max: None, max_at: None} when no valid samples.
        """
        valid = [
            (r.get("timestamp"), r[key])
            for r in records
            if key in r and r[key] is not None
        ]
        if not valid:
            return {"avg": None, "max": None, "max_at": None}

        values = [v for _, v in valid]
        max_value = max(values)
        # Pick the timestamp of the FIRST occurrence of max (deterministic on ties)
        max_ts = next(ts for ts, v in valid if v == max_value)

        return {
            "avg": round(sum(values) / len(values), 2),
            "max": round(max_value, 2),
            "max_at": max_ts,
        }


# ============================================================
# MAIN
# ============================================================
def main():
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    log.info(f"System monitor starting; outputs in {BASE_DIR}")

    threads = [
        RawCollector(),
        SpeedTester(),
        Aggregator(),
    ]
    for t in threads:
        t.start()

    log.info("Monitor running. Send SIGTERM (systemd stop) or Ctrl+C to exit.")

    try:
        while not _stop_event.is_set():
            _stop_event.wait(timeout=1)
    except KeyboardInterrupt:
        log.info("Shutdown requested, stopping threads...")
        _stop_event.set()

    for t in threads:
        t.join(timeout=5)

    log.info("Monitor exited cleanly.")


if __name__ == "__main__":
    main()
