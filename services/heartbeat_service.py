#!/usr/bin/env python3
"""
Heartbeat Service — Phase 1
Sends periodic heartbeats to backend.
Receives and applies device configuration automatically.
Sends operating hours (time_window) from runtime_config.json when present.

Phase 1 changes:
  - Reads cpu/ram/temp/disk/lan/internet from system_monitor/monitor_data/latest_status.json
    (refreshed every 30s by system_monitor/sys.py)
  - Falls back to raw_samples.json (latest row) if latest_status is stale or missing
  - Falls back to live psutil call as last resort (so heartbeat never silently lies)
  - Adds: uptime_seconds, internet snapshot, service health, disk
"""

import asyncio
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Dict, Optional

from core.device_configurator import DeviceConfigurator
from config.paths import DATA_DIR, LATEST_STATUS_JSON, RAW_SAMPLES_JSON

try:
    from utils.logger import get_logger
    logger = get_logger('Heartbeat')
except ImportError:
    import logging
    logging.basicConfig(level=logging.INFO)
    logger = logging.getLogger('Heartbeat')

try:
    import psutil
except ImportError:
    psutil = None
    logger.warning("psutil not available; heartbeat will rely on file-based metrics only")

try:
    from core.api_client import APIClient
    from core.config_manager import ConfigManager
except ImportError:
    APIClient = None
    ConfigManager = None
    logger.warning("APIClient and ConfigManager not found - will need to import from crowd_app_modular")


DEVICE_VERSION_FILE = Path('/opt/third-umpire/VERSION')

# Services we want the heartbeat to report status for.
# 'self' is special and always reports as 'active' (we're inside it).
MONITORED_SERVICES = [
    "third_umpire.service",
    "system_monitor.service",
]

# Treat latest_status.json as fresh if updated within this many seconds.
# Status is rewritten every 30s by sys.py, so 90s gives 3x slack.
STATUS_FRESH_WINDOW_SEC = 90


def get_device_software_version() -> str:
    """Read device software version from VERSION file."""
    try:
        if DEVICE_VERSION_FILE.exists():
            version = DEVICE_VERSION_FILE.read_text(encoding='utf-8').strip()
            if version and len(version) < 50:
                return version
        return 'unknown'
    except Exception as exc:
        logger.error(f"Error reading VERSION file at {DEVICE_VERSION_FILE}: {exc}")
        return 'unknown'


def _read_latest_status() -> Optional[Dict]:
    """
    Read the small status snapshot written by sys.py every 30s.
    Returns None if missing, corrupt, or stale (>STATUS_FRESH_WINDOW_SEC old).
    """
    try:
        if not LATEST_STATUS_JSON.exists():
            return None
        with open(LATEST_STATUS_JSON, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None

        # Freshness check via mtime — robust even if internal timestamps are off
        mtime = LATEST_STATUS_JSON.stat().st_mtime
        if (time.time() - mtime) > STATUS_FRESH_WINDOW_SEC:
            logger.debug(f"latest_status.json is stale ({int(time.time() - mtime)}s old)")
            return None
        return data
    except Exception as e:
        logger.warning(f"Could not read latest_status.json: {e}")
        return None


def _read_latest_raw_sample() -> Optional[Dict]:
    """Fallback: pull the most recent row from raw_samples.json."""
    try:
        if not RAW_SAMPLES_JSON.exists():
            return None
        with open(RAW_SAMPLES_JSON, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, list) or not data:
            return None
        return data[-1]
    except Exception as e:
        logger.warning(f"Could not read raw_samples.json: {e}")
        return None


def _live_psutil_snapshot() -> Dict:
    """Last-resort live psutil call. Used when both files are unavailable."""
    if psutil is None:
        return {}
    try:
        # Note: cpu_percent with interval=None uses the cumulative timer,
        # so the very first call may return 0.0. That's acceptable for a fallback.
        return {
            'cpu_percent': round(psutil.cpu_percent(interval=None), 2),
            'ram_percent': round(psutil.virtual_memory().percent, 2),
            'disk_percent': round(psutil.disk_usage('/').percent, 2),
        }
    except Exception as e:
        logger.error(f"Live psutil snapshot failed: {e}")
        return {}


def _get_uptime_seconds() -> Optional[int]:
    if psutil is None:
        return None
    try:
        return int(time.time() - psutil.boot_time())
    except Exception:
        return None


def _check_service_status(service_name: str) -> str:
    """
    Return systemd-style state string: 'active' / 'inactive' / 'failed' /
    'activating' / 'unknown'. Uses `systemctl is-active` (cheap, read-only,
    doesn't require root). Falls back to psutil process scan if systemctl
    is unavailable or returns unexpected output.
    """
    try:
        result = subprocess.run(
            ['systemctl', 'is-active', service_name],
            capture_output=True, text=True, timeout=3,
        )
        # is-active returns the state on stdout; exit code is 0 only for 'active'
        state = (result.stdout or '').strip()
        if state in ('active', 'inactive', 'failed', 'activating', 'deactivating', 'reloading'):
            return state
        # Some systemctl versions return 'unknown' for non-existent units
        return state or 'unknown'
    except (subprocess.TimeoutExpired, FileNotFoundError):
        # systemctl not found or hung; fall back to process-name scan
        if psutil is None:
            return 'unknown'
        try:
            target = service_name.replace('.service', '').lower()
            for proc in psutil.process_iter(['name', 'cmdline']):
                try:
                    name = (proc.info.get('name') or '').lower()
                    cmdline = ' '.join(proc.info.get('cmdline') or []).lower()
                    if target in name or target in cmdline:
                        return 'active'
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            return 'inactive'
        except Exception:
            return 'unknown'
    except Exception as e:
        logger.debug(f"systemctl is-active failed for {service_name}: {e}")
        return 'unknown'


def _collect_service_health() -> Dict[str, str]:
    """Return a dict of service_name -> state."""
    return {svc: _check_service_status(svc) for svc in MONITORED_SERVICES}


def build_heartbeat_metrics() -> Dict:
    """
    Assemble the full metrics dict for the heartbeat payload.
    Resolution order for cpu/ram/temp/disk/lan/internet:
      1. latest_status.json (refreshed every 30s by sys.py)
      2. raw_samples.json (latest row)
      3. live psutil call
    """
    # ----- Primary: status snapshot from sys.py -----
    status = _read_latest_status()

    if status:
        cpu = status.get('cpu_percent')
        ram = status.get('ram_percent')
        temp = status.get('temp_c')
        disk = status.get('disk_percent')
        lan_up = status.get('lan_upload_kbps')
        lan_down = status.get('lan_download_kbps')
        inet_down = status.get('internet_download_mbps')
        inet_up = status.get('internet_upload_mbps')
        ping = status.get('ping_ms')
        inet_at = status.get('internet_measured_at')
        uptime = status.get('uptime_seconds')
        source = 'latest_status'
    else:
        # ----- Fallback 1: raw_samples.json latest row -----
        raw = _read_latest_raw_sample()
        if raw:
            cpu = raw.get('cpu_percent')
            ram = raw.get('ram_percent')
            temp = raw.get('temp_c')
            disk = raw.get('disk_percent')
            lan_up = raw.get('lan_upload_kbps')
            lan_down = raw.get('lan_download_kbps')
            source = 'raw_samples'
        else:
            # ----- Fallback 2: live psutil -----
            live = _live_psutil_snapshot()
            cpu = live.get('cpu_percent')
            ram = live.get('ram_percent')
            disk = live.get('disk_percent')
            temp = None
            lan_up = lan_down = None
            source = 'live_psutil'

        # Internet/uptime data is only in latest_status, not in raw rows
        inet_down = inet_up = ping = inet_at = None
        uptime = _get_uptime_seconds()

    # ----- Service health (always live) -----
    services = _collect_service_health()

    # ----- Build the dict in a shape backwards-compatible with the existing
    #       backend devices.py realtime endpoint, which already accepts
    #       both flat 'cpu_percent' and nested 'ram_usage'.{percent} forms.
    return {
        # Existing fields the backend already understands
        'cpu_percent': cpu,
        'ram_percent': ram,
        'ram_usage': {'percent': ram},  # legacy compat
        'temperature': temp,
        'temperature_c': temp,           # explicit naming
        'storage_usage': {'percent': disk},
        'storage_percent': disk,
        # New fields (Phase 1)
        'lan_upload_kbps': lan_up,
        'lan_download_kbps': lan_down,
        'internet_download_mbps': inet_down,
        'internet_upload_mbps': inet_up,
        'ping_ms': ping,
        'internet_measured_at': inet_at,
        'uptime_seconds': uptime,
        'services': services,
        # Diagnostics
        'metrics_source': source,
    }


class HeartbeatService:
    """Heartbeat service with auto-configuration."""

    def __init__(self, config_manager, api_client):
        self.config_manager = config_manager
        self.api_client = api_client
        self.interval = (
            config_manager.get('services.heartbeat.interval_seconds', 60)
            if config_manager else 60
        )
        self.hardware_uuid = (
            config_manager.get('device.hardware_uuid') if config_manager else None
        )
        self.device_config = {}

        self.configurator = DeviceConfigurator(DATA_DIR)
        self.runtime_config_path = DATA_DIR / "runtime_config.json"

        logger.info(f"Heartbeat service initialized (UUID: {self.hardware_uuid})")

    def _load_runtime_config(self) -> Dict:
        """Load runtime_config.json to get time_window settings (HH:MM validated)."""
        try:
            if not self.runtime_config_path.exists():
                logger.debug("runtime_config.json not found")
                return {}
            with open(self.runtime_config_path, 'r') as f:
                config = json.load(f)
            time_window = config.get('time_window', {})
            if not time_window:
                return config
            start = time_window.get('start', '')
            stop = time_window.get('stop', '')
            pattern = re.compile(r'^([0-1]?\d|2[0-3]):[0-5]\d$')
            if not (pattern.match(start) and pattern.match(stop)):
                logger.warning(f"Invalid time_window format: {time_window}")
                return {}
            return config
        except Exception as e:
            logger.error(f"Error loading runtime_config.json: {e}")
            return {}

    async def start(self):
        """Start heartbeat service main loop."""
        logger.info(f"Starting heartbeat service (interval: {self.interval}s)")

        if self.configurator.is_configured():
            logger.info("✅ Device already configured from backend")
        else:
            logger.info("⏳ Device not configured - waiting for backend config")

        while True:
            try:
                await self._send_heartbeat()
            except Exception as e:
                logger.error(f"Heartbeat loop error: {e}")
            await asyncio.sleep(self.interval)

    async def _send_heartbeat(self):
        """Send single heartbeat and apply configuration."""
        metrics = build_heartbeat_metrics()

        # Operating hours from runtime_config.json
        operating_hours = None
        runtime_config = self._load_runtime_config()
        time_window = runtime_config.get('time_window', {})
        if time_window and 'start' in time_window and 'stop' in time_window:
            operating_hours = {
                'start': time_window['start'],
                'stop': time_window['stop'],
            }
            logger.debug(f"Sending operating hours: {operating_hours}")
        elif time_window:
            logger.warning("time_window incomplete - both start and stop required")

        device_version = get_device_software_version()
        logger.debug(
            f"Sending heartbeat (source={metrics.get('metrics_source')}, "
            f"cpu={metrics.get('cpu_percent')}, ram={metrics.get('ram_percent')}, "
            f"temp={metrics.get('temperature_c')}, "
            f"services={metrics.get('services')}, "
            f"version={device_version})"
        )

        response = self.api_client.heartbeat(
            hardware_uuid=self.hardware_uuid,
            status='online',
            metrics=metrics,
            operating_hours=operating_hours,
            device_version=device_version,
        ) if self.api_client else None

        if response:
            self.device_config = response.get('device_config', {})
            logger.debug(f"Received config with {len(self.device_config)} keys")

            if self.device_config:
                previous_config = self.configurator.get_config()
                config_changed = (previous_config != self.device_config)

                if config_changed or not self.configurator.is_configured():
                    logger.info("📥 Applying backend configuration...")
                    success = self.configurator.apply_config(self.device_config)

                    if success:
                        logger.info("✅ Device configured successfully from backend")
                        logger.info(f"   Site: {self.device_config.get('site', {}).get('name', 'N/A')}")
                        logger.info(f"   DVR: {self.device_config.get('dvr', {}).get('brand', 'N/A')}")
                        logger.info(f"   Cameras: {len(self.device_config.get('cameras', []))}")
                        logger.info(f"   ML Models: {len(self.device_config.get('ml_models', []))}")
                    else:
                        logger.warning("⚠️ Configuration incomplete (waiting for DVR/camera setup)")
                else:
                    logger.debug("ℹ️ Config unchanged, skipping apply")
            else:
                logger.debug("⏳ No config received (device not claimed yet)")
        else:
            logger.warning("❌ Heartbeat failed, using cached config")

    def get_device_config(self) -> Dict:
        return self.device_config

    def is_device_configured(self) -> bool:
        return self.configurator.is_configured()
