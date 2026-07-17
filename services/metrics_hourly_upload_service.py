#!/usr/bin/env python3
"""
Hourly device metrics upload — Phase 1
Reads system_monitor/monitor_data/aggregated_metrics.json (30-min buckets,
nested schema) and uploads one row per CLOCK HOUR to the backend.

Upload timing (grace period):
  - Waits until HH:GRACE (default :05) after each hour ends before uploading
    that hour, so the :30 aggregator bucket is usually present (avoids :00 race).
  - If only one 30-min bucket exists after grace (device was partially down),
    uploads partial data for that hour.
  - Re-upserts the last uploaded hour when a second bucket appears (correction).

When both :00 and :30 buckets exist, the row with the higher cpu peak is chosen
(tiebreaker: higher ram peak, then later timestamp).
"""

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from utils.logger import get_logger
from core.config_manager import ConfigManager
from core.api_client import APIClient
from config.paths import SYSTEM_METRICS_JSON

logger = get_logger('MetricsHourlyUpload')

DEFAULT_GRACE_MINUTES = 5


# ============================================================
# Helpers
# ============================================================
def _parse_timestamp(s: Any) -> Optional[datetime]:
    if not s or not isinstance(s, str):
        return None
    s = s.strip()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'):
        try:
            return datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    return None


def _stat_block(item: Dict[str, Any], key: str) -> Dict[str, Any]:
    """Safely pull a nested {avg, max, max_at} block."""
    block = item.get(key)
    if not isinstance(block, dict):
        return {}
    return block


def _peak_score(item: Dict[str, Any]) -> Tuple[float, float, float]:
    """
    Score for picking which 30-min bucket to keep when collapsing to hourly.
    Higher cpu_max wins; tiebreaker is ram_max, then timestamp epoch.
    """
    cpu = _stat_block(item, 'cpu')
    ram = _stat_block(item, 'ram')

    def _f(v):
        return float(v) if isinstance(v, (int, float)) else -1.0

    dt = _parse_timestamp(item.get('timestamp'))
    ts_epoch = dt.timestamp() if dt else 0.0

    return (_f(cpu.get('max')), _f(ram.get('max')), ts_epoch)


def _entries_by_hour(entries: List[Dict[str, Any]]) -> Dict[datetime, List[Dict[str, Any]]]:
    """Group 30-min JSON entries by clock hour (key = HH:00:00)."""
    buckets: Dict[datetime, List[Dict[str, Any]]] = {}
    for item in entries:
        ts_raw = item.get('timestamp')
        if isinstance(ts_raw, dict):
            continue
        dt = _parse_timestamp(ts_raw) if ts_raw else None
        if not dt:
            continue
        bucket = dt.replace(minute=0, second=0, microsecond=0)
        buckets.setdefault(bucket, []).append(item)
    return buckets


def _best_entry_per_hour(entries: List[Dict[str, Any]]) -> Dict[datetime, Dict[str, Any]]:
    """
    Group 30-min entries by clock hour; return the higher-peak row per hour.
    Keys are datetime objects representing HH:00:00 of each hour.
    """
    buckets = _entries_by_hour(entries)
    out: Dict[datetime, Dict[str, Any]] = {}
    for bucket, group in buckets.items():
        if not group:
            continue
        out[bucket] = max(group, key=_peak_score)
    return out


def _row_for_api(bucket: datetime, item: Dict[str, Any]) -> Dict[str, Any]:
    """Build the API row from a 30-min aggregated_metrics entry."""
    cpu = _stat_block(item, 'cpu')
    ram = _stat_block(item, 'ram')
    temp = _stat_block(item, 'temperature')

    return {
        'hour_start': bucket.strftime('%Y-%m-%d %H:%M:%S'),
        'cpu_avg':    cpu.get('avg'),
        'cpu_max':    cpu.get('max'),
        'cpu_max_at': cpu.get('max_at'),
        'ram_avg':    ram.get('avg'),
        'ram_max':    ram.get('max'),
        'ram_max_at': ram.get('max_at'),
        'temp_avg':    temp.get('avg'),
        'temp_max':    temp.get('max'),
        'temp_max_at': temp.get('max_at'),
        'source_ts': item.get('timestamp'),
    }


def _upload_not_before(hour_bucket: datetime, grace_minutes: int) -> datetime:
    """Earliest wall time we may upload a completed hour (end of hour + grace)."""
    return hour_bucket + timedelta(hours=1, minutes=grace_minutes)


def _next_upload_slot(now: datetime, grace_minutes: int) -> datetime:
    """Next scheduled upload wake time (HH:GRACE each hour)."""
    slot = now.replace(minute=grace_minutes, second=0, microsecond=0)
    if now >= slot:
        base = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        slot = base.replace(minute=grace_minutes)
    return slot


def _hour_ready_to_upload(
    hour_bucket: datetime,
    group: List[Dict[str, Any]],
    now: datetime,
    grace_minutes: int,
) -> bool:
    """
    Hour H may upload when now >= H+1h+grace AND (2 buckets OR grace expired).
    Before grace end with only 1 bucket: wait for the :30 aggregator write.
    """
    if not group:
        return False
    not_before = _upload_not_before(hour_bucket, grace_minutes)
    if now < not_before:
        return False
    return True


def _should_include_hour(
    hour_bucket: datetime,
    group: List[Dict[str, Any]],
    now: datetime,
    grace_minutes: int,
    last_uploaded_hour: Optional[datetime],
) -> bool:
    """Decide whether this hour should be included in the next upload batch."""
    if not _hour_ready_to_upload(hour_bucket, group, now, grace_minutes):
        return False

    if last_uploaded_hour is None:
        return True
    if hour_bucket > last_uploaded_hour:
        return True
    if hour_bucket < last_uploaded_hour:
        return False
    # Same hour as last upload: re-upsert only when a second bucket is now available
    return len(group) >= 2


# ============================================================
# Service
# ============================================================
class MetricsHourlyUploadService:
    def __init__(self, config_manager: ConfigManager, api_client: APIClient):
        self.config_manager = config_manager
        self.api_client = api_client
        self.interval = config_manager.get('services.metrics_hourly.interval_seconds', 3600)
        self.grace_minutes = int(
            config_manager.get('services.metrics_hourly.grace_minutes', DEFAULT_GRACE_MINUTES)
        )

        project_root = Path(__file__).resolve().parent.parent
        legacy_v2 = project_root / 'system_monitor' / 'system_metrics.json'
        legacy_v1 = project_root / 'sys_monitor' / 'system_metrics.json'

        if SYSTEM_METRICS_JSON.exists():
            default_json = SYSTEM_METRICS_JSON
        elif legacy_v2.exists():
            default_json = legacy_v2
        else:
            default_json = legacy_v1

        path_str = config_manager.get('services.metrics_hourly.json_path')
        if path_str and str(path_str).lower() != 'null':
            self.metrics_json = Path(path_str)
        else:
            self.metrics_json = default_json

        self.tracking_file = self.metrics_json.parent / 'metrics_hourly_upload_tracking.json'
        self.last_uploaded_hour: Optional[datetime] = self._load_last_uploaded_hour()
        self.hardware_uuid = config_manager.get('device.hardware_uuid')

    def _load_last_uploaded_hour(self) -> Optional[datetime]:
        try:
            if self.tracking_file.exists():
                with open(self.tracking_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                hour_str = data.get('last_uploaded_hour')
                if hour_str:
                    return datetime.strptime(hour_str[:16], '%Y-%m-%d %H:%M')
        except Exception as e:
            logger.warning('Could not load metrics hourly tracking file: %s', e)
        return None

    def _save_last_uploaded_hour(self, hour: datetime) -> None:
        try:
            self.tracking_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.tracking_file, 'w', encoding='utf-8') as f:
                json.dump(
                    {'last_uploaded_hour': hour.strftime('%Y-%m-%d %H:%M:%S')},
                    f,
                    indent=2,
                )
        except Exception as e:
            logger.error('Could not save metrics hourly tracking file: %s', e)

    async def start(self) -> None:
        logger.info(
            'Starting metrics hourly upload (grace=%dm after each hour), json=%s',
            self.grace_minutes, self.metrics_json,
        )

        try:
            await self._upload_pending()
        except Exception as e:
            logger.error('Error uploading existing metrics hourly: %s', e)

        await self._align_to_next_upload_slot()

        while True:
            try:
                await self._upload_pending()
            except Exception as e:
                logger.error('Metrics hourly upload error: %s', e)
            await self._align_to_next_upload_slot()

    async def _align_to_next_upload_slot(self) -> None:
        now = datetime.now()
        next_slot = _next_upload_slot(now, self.grace_minutes)
        wait_seconds = max(1, int((next_slot - now).total_seconds()))
        logger.info(
            'Next metrics hourly upload in %ss (at %s)',
            wait_seconds, next_slot.strftime('%Y-%m-%d %H:%M'),
        )
        await asyncio.sleep(wait_seconds)

    async def _upload_pending(self) -> None:
        if not self.hardware_uuid:
            logger.warning('No device.hardware_uuid — skip metrics hourly upload')
            return

        if not self.metrics_json.exists():
            logger.debug('metrics file not found yet: %s', self.metrics_json)
            return

        try:
            with open(self.metrics_json, 'r', encoding='utf-8') as f:
                raw = json.load(f)
        except Exception as e:
            logger.error('Failed to read %s: %s', self.metrics_json, e)
            return

        if not isinstance(raw, list):
            logger.warning('metrics file must be a JSON array: %s', self.metrics_json)
            return

        now = datetime.now()
        current_hour = now.replace(minute=0, second=0, microsecond=0)
        by_hour = _entries_by_hour(raw)
        best_by_hour = _best_entry_per_hour(raw)

        rows: List[Dict[str, Any]] = []
        for bucket in sorted(best_by_hour.keys()):
            if bucket >= current_hour:
                continue

            group = by_hour.get(bucket, [])
            if not _should_include_hour(bucket, group, now, self.grace_minutes, self.last_uploaded_hour):
                continue

            row = _row_for_api(bucket, best_by_hour[bucket])
            rows.append(row)

            n_buckets = len(group)
            if (
                self.last_uploaded_hour
                and bucket == self.last_uploaded_hour
                and n_buckets >= 2
            ):
                logger.info(
                    'Re-upserting hour %s with both 30-min buckets (source_ts=%s)',
                    row['hour_start'], row.get('source_ts'),
                )
            elif n_buckets == 1:
                logger.info(
                    'Partial hour upload %s (1 bucket only, device may have been down)',
                    row['hour_start'],
                )

        if not rows:
            logger.debug('No hourly metrics ready to upload')
            return

        ok = self.api_client.upload_metrics_hourly(self.hardware_uuid, rows)
        if ok:
            last_hs = rows[-1].get('hour_start')
            last_dt = _parse_timestamp(last_hs) if last_hs else None
            if last_dt:
                self.last_uploaded_hour = last_dt.replace(minute=0, second=0, microsecond=0)
                self._save_last_uploaded_hour(self.last_uploaded_hour)
            logger.info('Uploaded %d hourly metric row(s)', len(rows))
        else:
            logger.warning('Metrics hourly upload failed (will retry next cycle)')
