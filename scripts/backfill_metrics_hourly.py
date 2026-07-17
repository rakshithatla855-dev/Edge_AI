#!/usr/bin/env python3
"""
One-off backfill: re-upload hourly device metrics from aggregated_metrics.json.

Use when DB rows were created from only the first 30-min bucket (race at :00).
The backend upserts on (device_id, hour_start), so re-sending correct rows
overwrites bad data without deleting anything.

Run on the edge device (where aggregated_metrics.json lives):

  cd /opt/third-umpire/edge_video_analytics   # adjust path
  python3 scripts/backfill_metrics_hourly.py --dry-run
  python3 scripts/backfill_metrics_hourly.py --from 2026-06-01 --to 2026-06-15

Requires: device_config.json with backend.url and device.hardware_uuid
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

# Project root on path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.api_client import APIClient
from core.config_manager import ConfigManager
from config.paths import SYSTEM_METRICS_JSON
from services.metrics_hourly_upload_service import (
    _best_entry_per_hour,
    _parse_timestamp,
    _row_for_api,
)


def _entries_by_hour(raw: list) -> dict:
    """Map hour_start -> list of 30-min JSON entries (0, 1, or 2 items)."""
    grouped: dict = {}
    for item in raw:
        ts_raw = item.get('timestamp')
        if isinstance(ts_raw, dict):
            continue
        dt = _parse_timestamp(ts_raw) if ts_raw else None
        if not dt:
            continue
        bucket = dt.replace(minute=0, second=0, microsecond=0)
        grouped.setdefault(bucket, []).append(item)
    return grouped


def build_rows(
    raw: list,
    *,
    from_date: str | None,
    to_date: str | None,
    require_both: bool,
) -> tuple[list[dict], dict]:
    """
    Build API rows for backfill.
    Returns (rows, stats dict).
    """
    if not isinstance(raw, list):
        raise ValueError('aggregated_metrics.json must be a JSON array')

    by_hour = _entries_by_hour(raw)
    best = _best_entry_per_hour(raw)
    current_hour = datetime.now().replace(minute=0, second=0, microsecond=0)

    stats = {
        'hours_total': 0,
        'hours_skipped_in_progress': 0,
        'hours_skipped_range': 0,
        'hours_skipped_one_bucket': 0,
        'hours_with_two_buckets': 0,
        'hours_with_one_bucket': 0,
    }

    rows: list[dict] = []
    for bucket in sorted(best.keys()):
        if bucket >= current_hour:
            stats['hours_skipped_in_progress'] += 1
            continue

        day = bucket.strftime('%Y-%m-%d')
        if from_date and day < from_date:
            stats['hours_skipped_range'] += 1
            continue
        if to_date and day > to_date:
            stats['hours_skipped_range'] += 1
            continue

        group = by_hour.get(bucket, [])
        n = len(group)
        if n >= 2:
            stats['hours_with_two_buckets'] += 1
        elif n == 1:
            stats['hours_with_one_bucket'] += 1
            if require_both:
                stats['hours_skipped_one_bucket'] += 1
                continue

        stats['hours_total'] += 1
        rows.append(_row_for_api(bucket, best[bucket]))

    return rows, stats


def post_batches(api: APIClient, hardware_uuid: str, rows: list[dict], batch_size: int) -> int:
    uploaded = 0
    for i in range(0, len(rows), batch_size):
        chunk = rows[i : i + batch_size]
        if api.upload_metrics_hourly(hardware_uuid, chunk):
            uploaded += len(chunk)
        else:
            raise RuntimeError(f'Upload failed at batch offset {i} ({len(chunk)} rows)')
    return uploaded


def main() -> int:
    parser = argparse.ArgumentParser(description='Backfill device_metrics_hourly on VPS from local JSON')
    parser.add_argument('--dry-run', action='store_true', help='Print summary only; do not POST')
    parser.add_argument('--from', dest='from_date', metavar='YYYY-MM-DD', help='Start date (inclusive)')
    parser.add_argument('--to', dest='to_date', metavar='YYYY-MM-DD', help='End date (inclusive)')
    parser.add_argument(
        '--require-both',
        action='store_true',
        help='Skip hours that only have one 30-min bucket (device was partially down)',
    )
    parser.add_argument('--batch-size', type=int, default=48, help='Rows per HTTP request (default 48)')
    parser.add_argument(
        '--metrics-json',
        type=Path,
        default=SYSTEM_METRICS_JSON,
        help=f'Path to aggregated_metrics.json (default: {SYSTEM_METRICS_JSON})',
    )
    args = parser.parse_args()

    config_path = ROOT / 'config' / 'device_config.json'
    if not config_path.exists():
        print(f'ERROR: config not found: {config_path}', file=sys.stderr)
        return 1

    if not args.metrics_json.exists():
        print(f'ERROR: metrics file not found: {args.metrics_json}', file=sys.stderr)
        return 1

    cm = ConfigManager(str(config_path))
    hardware_uuid = cm.get('device.hardware_uuid')
    backend_url = cm.get('backend.url')
    if not hardware_uuid or not backend_url:
        print('ERROR: device.hardware_uuid and backend.url required in device_config.json', file=sys.stderr)
        return 1

    with open(args.metrics_json, 'r', encoding='utf-8') as f:
        raw = json.load(f)

    rows, stats = build_rows(
        raw,
        from_date=args.from_date,
        to_date=args.to_date,
        require_both=args.require_both,
    )

    print(f'Metrics file: {args.metrics_json} ({len(raw)} entries)')
    print(f'Device: {hardware_uuid}')
    print(f'Backend: {backend_url}')
    print('---')
    print(f'Hours to upload:     {stats["hours_total"]}')
    print(f'  with 2 buckets:    {stats["hours_with_two_buckets"]}')
    print(f'  with 1 bucket:     {stats["hours_with_one_bucket"]}')
    print(f'Skipped in-progress: {stats["hours_skipped_in_progress"]}')
    print(f'Skipped date range:  {stats["hours_skipped_range"]}')
    print(f'Skipped 1-bucket:    {stats["hours_skipped_one_bucket"]}')

    if not rows:
        print('Nothing to upload.')
        return 0

    if args.dry_run:
        print('---')
        print('Sample rows (first 3):')
        for r in rows[:3]:
            print(f'  {r["hour_start"]}  source_ts={r.get("source_ts")}  cpu_max={r.get("cpu_max")}')
        print('Dry run — no data sent.')
        return 0

    api = APIClient(backend_url, cm.get('backend.api_version', 'v1'))
    try:
        n = post_batches(api, hardware_uuid, rows, args.batch_size)
    except RuntimeError as e:
        print(f'ERROR: {e}', file=sys.stderr)
        return 1

    print(f'Uploaded {n} hour row(s). DB rows were upserted (existing hours updated).')
    print('Tip: check source_ts in DB — :30:00 means second half had the higher peak.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
