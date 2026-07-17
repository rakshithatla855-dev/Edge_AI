#!/usr/bin/env python3
"""
Analytics Upload Service
Uploads hourly crowd analytics summaries to backend
Matches CSV uploader logic: 1 record per hour
"""

import asyncio
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional
from utils.logger import get_logger
from core.api_client import APIClient
from core.config_manager import ConfigManager
from services.heartbeat_service import HeartbeatService
from config.paths import CROWD_JSON

logger = get_logger('AnalyticsUpload')

class AnalyticsUploadService:
    """
    Uploads hourly analytics summaries
    - Runs every hour (aligned to clock: XX:00)
    - Uploads 1 record per hour (summarized)
    - Handles both finalized and live-only hours
    """
    
    def __init__(
        self, 
        config_manager: ConfigManager, 
        api_client: APIClient,
        heartbeat_service: HeartbeatService
    ):
        self.config_manager = config_manager
        self.api_client = api_client
        self.heartbeat_service = heartbeat_service
        
        # Upload every hour (3600 seconds)
        self.interval = config_manager.get('services.analytics.interval_seconds', 3600)
        
        # Path to YOUR crowd JSON file (use standardized path from config.paths)
        # CROWD_JSON may be a string or a Path; normalize to Path
        self.crowd_json = Path(CROWD_JSON)
        
        # Track last uploaded hour (store alongside the crowd JSON)
        self.tracking_file = self.crowd_json.parent / 'analytics_upload_tracking.json'
        self.last_uploaded_hour = self._load_last_uploaded_hour()
        
        # Track max cameras seen
        self.max_cameras = 8  # Start with 8, will auto-expand
        
    def _load_last_uploaded_hour(self) -> Optional[datetime]:
        """Load last uploaded hour from tracking file"""
        try:
            if self.tracking_file.exists():
                with open(self.tracking_file, 'r') as f:
                    data = json.load(f)
                hour_str = data.get('last_uploaded_hour')
                if hour_str:
                    return datetime.strptime(hour_str, '%Y-%m-%d %H:00')
        except Exception as e:
            logger.warning(f"Could not load tracking file: {e}")
        return None
    
    def _save_last_uploaded_hour(self, hour: datetime):
        """Save last uploaded hour to tracking file"""
        try:
            self.tracking_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.tracking_file, 'w') as f:
                json.dump({
                    'last_uploaded_hour': hour.strftime('%Y-%m-%d %H:00')
                }, f, indent=2)
        except Exception as e:
            logger.error(f"Could not save tracking file: {e}")
    
    async def start(self):
        """Start analytics upload service"""
        logger.info(f"Starting analytics upload service (every {self.interval//3600}h)")
        
        # Upload existing data immediately on startup
        try:
            logger.info("📤 Uploading existing analytics data...")
            await self._upload_analytics()
        except Exception as e:
            logger.error(f"Error uploading existing analytics: {e}")
        
        # Now align to next hour boundary for regular uploads
        await self._align_to_next_hour()
        
        while True:
            try:
                await self._upload_analytics()
            except Exception as e:
                logger.error(f"Analytics upload error: {e}")
            
            # Wait until next hour
            await self._align_to_next_hour()
    
    async def _align_to_next_hour(self):
        """Sleep until the next hour (XX:00:00)"""
        now = datetime.now()
        next_hour = (now.replace(minute=0, second=0, microsecond=0) + 
                    timedelta(hours=1))
        wait_seconds = (next_hour - now).total_seconds()
        
        # If we're already at or past the target hour, wait until the next hour
        if wait_seconds <= 0:
            next_hour = next_hour + timedelta(hours=1)
            wait_seconds = (next_hour - now).total_seconds()
        
        # Ensure minimum 1 second wait to prevent tight loops
        wait_seconds = max(1, int(wait_seconds))
        
        logger.info(f"Next upload in {wait_seconds}s (at {next_hour.strftime('%H:%M')})")
        await asyncio.sleep(wait_seconds)
    
    async def _upload_analytics(self):
        """Upload hourly analytics summaries"""
        try:
            # Check if crowd JSON exists
            if not self.crowd_json.exists():
                logger.debug("Crowd JSON not found yet (waiting for main.py)")
                return
            
            # Load crowd data
            with open(self.crowd_json, 'r') as f:
                data = json.load(f)
            
            # Process all hours
            upload_count = 0
            
            for hour_key, hour_data in sorted(data.items()):
                # Parse hour key
                hour_dt = self._parse_hour_key(hour_key)
                if not hour_dt:
                    continue
                
                # Skip if already uploaded
                if self.last_uploaded_hour and hour_dt <= self.last_uploaded_hour:
                    continue
                
                # Skip if current ongoing hour
                current_hour = datetime.now().replace(minute=0, second=0, microsecond=0)
                if hour_dt >= current_hour:
                    logger.debug(f"Skipping ongoing hour: {hour_key}")
                    continue
                
                # Upload this hour
                success = await self._upload_hour(hour_key, hour_dt, hour_data)
                
                if success:
                    upload_count += 1
                    self.last_uploaded_hour = hour_dt
                    self._save_last_uploaded_hour(hour_dt)
            
            if upload_count > 0:
                logger.info(f"Uploaded {upload_count} hour(s)")
            else:
                logger.debug("No new hours to upload")
            
        except Exception as e:
            logger.error(f"Error processing analytics: {e}")
    
    def _parse_hour_key(self, hour_key: str) -> Optional[datetime]:
        """Parse hour key to datetime"""
        try:
            # Match "YYYY-MM-DD HH:MM" or "YYYY-MM-DD HH:MM:SS"
            m = re.search(r'(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}(?::\d{2})?)', hour_key)
            if not m:
                return None
            
            dt_str = f"{m.group(1)} {m.group(2)}"
            
            # Try parsing with different formats
            for fmt in ['%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M']:
                try:
                    return datetime.strptime(dt_str, fmt)
                except ValueError:
                    continue
            
            return None
        except Exception:
            return None
    
    async def _upload_hour(self, hour_key: str, hour_dt: datetime, hour_data: Dict) -> bool:
        """Upload single hour (finalized or summarized from live)
        
        Supports two formats:
        - New JSON from crowd/logger.py:
            {
              "2026-01-21 10:00": {
                  "peak": {
                      "PeakTime": "10:48:07",
                      "Total": 11,
                      "CPU": 51.2,
                      "RAM": 57.3,
                      "CameraName": "...",
                      "CameraChannel": 8
                  }
              }
            }
        - Legacy formats with 'PeakTime' or 'live' at the top level
        """
        try:
            # CASE 1: Our current format from crowd/logger.py -> use "peak" object
            if 'peak' in hour_data and isinstance(hour_data['peak'], dict):
                return await self._upload_finalized_hour(hour_key, hour_dt, hour_data['peak'])
            
            # CASE 2: Finalized hour with PeakTime at top level
            if 'PeakTime' in hour_data:
                return await self._upload_finalized_hour(hour_key, hour_dt, hour_data)
            
            # CASE 3: Live-only hour (summarize peak from live entries)
            if 'live' in hour_data and isinstance(hour_data['live'], list):
                return await self._upload_live_hour(hour_key, hour_dt, hour_data)
            
            logger.warning(f"Hour {hour_key} has no valid data (no peak/PeakTime or live)")
            return False
            
        except Exception as e:
            logger.error(f"Error uploading hour {hour_key}: {e}")
            return False
    
    def _get_camera_id(self) -> Optional[int]:
        """
        Get camera_id from backend config
        Returns first enabled camera's ID, or None if not configured
        """
        try:
            device_config = self.heartbeat_service.device_config if self.heartbeat_service else {}
            cameras = device_config.get('cameras', [])
            
            if not cameras:
                logger.warning("No cameras in backend config - cannot determine camera_id")
                return None
            
            # Get first enabled camera
            for camera in cameras:
                if camera.get('enabled', True):
                    camera_id = camera.get('id')
                    if camera_id:
                        return camera_id
            
            # If no enabled camera, use first camera
            if cameras:
                camera_id = cameras[0].get('id')
                if camera_id:
                    logger.warning(f"No enabled cameras, using first camera ID: {camera_id}")
                    return camera_id
            
            return None
        except Exception as e:
            logger.error(f"Error getting camera_id: {e}")
            return None
    
    async def _upload_finalized_hour(self, hour_key: str, hour_dt: datetime, hour_data: Dict) -> bool:
        """Upload finalized hour (has PeakTime and Total)
        
        Expects a dict like the inner "peak" object from crowd/logger.py:
            {
                "PeakTime": "10:48:07",
                "Total": 11,
                "CPU": 51.2,
                "RAM": 57.3,
                "CameraName": "...",
                "CameraChannel": 8
            }
        """
        try:
            peak_time = hour_data.get('PeakTime')
            total = hour_data.get('Total', 0)
            camera_channel = hour_data.get('CameraChannel')
            
            if not peak_time:
                return False
            
            # Get camera_id from backend config
            camera_id = self._get_camera_id()
            if not camera_id:
                logger.warning(f"Skipping upload for {hour_key}: No camera_id available (device not configured)")
                return False
            
            # Build timestamp
            date_str = hour_dt.strftime('%Y-%m-%d')
            timestamp = f"{date_str} {peak_time}"
            
            # Build simple per-camera map if we have a channel
            cameras_map: Dict[str, int] = {}
            if camera_channel is not None:
                try:
                    ch = int(camera_channel)
                    cameras_map[f"Cam{ch}"] = total
                except (TypeError, ValueError):
                    cameras_map = {}
            
            # Build analytics data
            analytics_data = {
                'crowd_count': total,
                'density': total / 100.0,
                'timestamp': timestamp,
                'cameras': self._normalize_cameras(cameras_map)
            }
            
            # Upload to backend
            success = self.api_client.upload_analytics(
                camera_id=camera_id,
                event_type='crowd_density_hourly',
                data=analytics_data
            )
            
            if success:
                logger.info(f"Uploaded finalized hour {hour_key}: {total} people at {peak_time} (camera_id: {camera_id})")
            
            return success
            
        except Exception as e:
            logger.error(f"Error uploading finalized hour: {e}")
            return False
    
    async def _upload_live_hour(self, hour_key: str, hour_dt: datetime, hour_data: Dict) -> bool:
        """Upload live-only hour (summarize peak from live entries)"""
        try:
            live_entries = hour_data.get('live', [])
            
            if not live_entries:
                return False
            
            # Find peak entry
            peak_entry = max(live_entries, key=lambda x: x.get('total', 0))
            peak_time = peak_entry.get('time')
            peak_total = peak_entry.get('total', 0)
            cameras = peak_entry.get('cameras', {})
            
            if not peak_time:
                return False
            
            # Get camera_id from backend config
            camera_id = self._get_camera_id()
            if not camera_id:
                logger.warning(f"Skipping upload for {hour_key}: No camera_id available (device not configured)")
                return False
            
            # Build timestamp
            date_str = hour_dt.strftime('%Y-%m-%d')
            timestamp = f"{date_str} {peak_time}"
            
            # Build analytics data
            analytics_data = {
                'crowd_count': peak_total,
                'density': peak_total / 100.0,
                'timestamp': timestamp,
                'cameras': self._normalize_cameras(cameras)
            }
            
            # Upload to backend
            success = self.api_client.upload_analytics(
                camera_id=camera_id,
                event_type='crowd_density_hourly',
                data=analytics_data
            )
            
            if success:
                logger.info(f"Uploaded live hour {hour_key}: {peak_total} people at {peak_time} (from {len(live_entries)} entries, camera_id: {camera_id})")
            
            return success
            
        except Exception as e:
            logger.error(f"Error uploading live hour: {e}")
            return False
    
    def _normalize_cameras(self, cameras: Dict) -> Dict:
        """Normalize camera counts (Cam 1 → Cam1, extract numbers, etc.)"""
        normalized = {}
        
        for cam_name, count in cameras.items():
            # Extract camera number
            m = re.search(r'(\d+)', str(cam_name))
            if not m:
                continue
            
            cam_num = int(m.group(1))
            cam_key = f"Cam{cam_num}"
            normalized[cam_key] = count
            
            # Track max cameras
            if cam_num > self.max_cameras:
                self.max_cameras = cam_num
        
        # Fill missing cameras with 0
        for i in range(1, self.max_cameras + 1):
            cam_key = f"Cam{i}"
            if cam_key not in normalized:
                normalized[cam_key] = 0
        
        return normalized

# Example usage
if __name__ == '__main__':
    print("=" * 60)
    print("ANALYTICS UPLOAD SERVICE TEST")
    print("=" * 60)
    
    import sys
    from pathlib import Path
    
    # Add parent to path
    sys.path.insert(0, str(Path(__file__).parent.parent))
    
    from core.config_manager import ConfigManager
    from core.api_client import APIClient
    from services.heartbeat_service import HeartbeatService
    from utils.logger import DeviceLogger
    
    # Initialize
    DeviceLogger({'file': 'logs/test_analytics.log', 'level': 'INFO'})
    config = ConfigManager()
    api = APIClient(config.get('backend.url'))
    
    # Create mock heartbeat
    class MockHeartbeat:
        def get_device_config(self):
            return {}
    
    heartbeat = MockHeartbeat()
    
    # Create service
    service = AnalyticsUploadService(config, api, heartbeat)
    
    print(f"\nCrowd JSON: {service.crowd_json}")
    print(f"Upload interval: Every {service.interval//3600} hour(s)")
    print(f"Last uploaded: {service.last_uploaded_hour or 'None'}")
    
    # Test single upload
    async def test():
        print("\nRunning single upload cycle...")
        await service._upload_analytics()
        print("\nTest completed! Check logs/test_analytics.log")
    
    asyncio.run(test())
    
    print("=" * 60)