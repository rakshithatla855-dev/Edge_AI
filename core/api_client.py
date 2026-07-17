#!/usr/bin/env python3
"""
API Client (FIXED)
------------------

Fixes:
1. Proper file handle management in video uploads
2. Complete file reading before upload
3. Better error handling
"""

import sys
from pathlib import Path

# Add project root to Python path
project_root = Path(__file__).parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

import requests
import json
import os
from typing import Dict, Any, Optional, List
from utils.logger import get_logger

logger = get_logger('APIClient')

class APIClient:
    """
    API Client for Third Umpire Backend
    Handles all HTTP requests to Flask server
    """
    
    def __init__(self, base_url: str, api_version: str = 'v1'):
        """
        Initialize API client
        
        Args:
            base_url: Backend URL (e.g., http://localhost:5000)
            api_version: API version (default: v1)
        """
        self.base_url = base_url.rstrip('/')
        self.api_version = api_version
        self.session = requests.Session()
        
        # Set default headers
        self.session.headers.update({
            'Content-Type': 'application/json',
            'User-Agent': 'ThirdUmpire-Device/1.0'
        })
    
    def _url(self, endpoint: str) -> str:
        """Build full URL for endpoint"""
        endpoint = endpoint.lstrip('/')
        return f"{self.base_url}/api/{self.api_version}/{endpoint}"
    
    def heartbeat(
        self,
        hardware_uuid: str,
        status: str,
        metrics: Dict,
        operating_hours: Optional[Dict] = None,
        device_version: Optional[str] = None,
    ) -> Optional[Dict]:
        """
        Send heartbeat to backend.

        Args:
            hardware_uuid: Device hardware UUID
            status: Device status ('online', 'offline', etc.)
            metrics: System metrics dict
            operating_hours: Optional dict with 'start' and 'stop' times (e.g. {'start': '09:00', 'stop': '22:00'})
            device_version: Optional semantic version string (e.g. 'v1.5.0') for the complete device software package

        Returns:
            Response dict with device_config, or None on failure
        """
        try:
            payload = {
                'hardware_uuid': hardware_uuid,
                'status': status,
                'metrics': metrics,
            }
            if operating_hours:
                payload['operating_hours'] = operating_hours
            if device_version:
                payload['device_version'] = device_version
            response = self.session.post(
                self._url('heartbeat'),
                json=payload,
                timeout=10
            )
            
            if response.status_code == 200:
                logger.debug(f"Heartbeat sent successfully")
                return response.json()
            else:
                logger.warning(
                    'Heartbeat failed: %s - %s',
                    response.status_code,
                    response.text[:200],
                )
                return None
                
        except requests.exceptions.Timeout:
            logger.error("Heartbeat timeout (>10s)")
            return None
        except requests.exceptions.ConnectionError:
            logger.error(f"Cannot connect to backend: {self.base_url}")
            return None
        except Exception as e:
            logger.error(f"Heartbeat error: {e}")
            return None

    def upload_metrics_hourly(self, hardware_uuid: str, rows: List[Dict[str, Any]]) -> bool:
        """
        Upload hourly device metrics to backend (POST /devices/metrics/hourly).

        Backend upserts on (device_id, hour_start), so re-sending the same hour
        updates existing rows (used for backfill and second-bucket correction).

        Returns:
            True if upload succeeded (HTTP 200/201), False otherwise.
        """
        try:
            payload = {
                'hardware_uuid': hardware_uuid,
                'rows': rows,
            }
            response = self.session.post(
                self._url('devices/metrics/hourly'),
                json=payload,
                timeout=15,
            )

            if response.status_code in (200, 201):
                logger.debug('Metrics hourly uploaded: %d row(s)', len(rows))
                return True

            logger.warning(
                'Metrics hourly upload failed: %s - %s',
                response.status_code,
                response.text[:200],
            )
            return False

        except requests.exceptions.Timeout:
            logger.error('Metrics hourly upload timeout (>15s)')
            return False
        except requests.exceptions.ConnectionError:
            logger.error('Cannot connect to backend: %s', self.base_url)
            return False
        except Exception as e:
            logger.error('Metrics hourly upload error: %s', e)
            return False

    def upload_analytics(self, camera_id: int, event_type: str, data: Dict) -> bool:
        """Upload analytics event to backend"""
        try:
            response = self.session.post(
                self._url('analytics/events'),
                json={
                    'camera_id': camera_id,
                    'event_type': event_type,
                    'crowd_count': data.get('crowd_count', 0),
                    'density': data.get('density', 0.0),
                    'data': data
                },
                timeout=5
            )
            
            if response.status_code in [200, 201]:
                logger.debug(f"Analytics uploaded: {event_type} (camera {camera_id})")
                return True
            else:
                logger.warning(f"Analytics upload failed: {response.status_code}")
                return False
                
        except requests.exceptions.Timeout:
            logger.error("Analytics upload timeout (>5s)")
            return False
        except requests.exceptions.ConnectionError:
            logger.error(f"Cannot connect to backend: {self.base_url}")
            return False
        except Exception as e:
            logger.error(f"Analytics upload error: {e}")
            return False
    
    def upload_video_summary_file(
        self, 
        camera_id: int, 
        video_path: str, 
        metadata: Dict
    ) -> Optional[int]:
        """
        Upload a highlight video file to the backend.
        
        FIXED: Proper file handling with context manager and progress tracking
        
        Args:
            camera_id: Backend camera ID
            video_path: Path to video file
            metadata: Optional metadata dict
            
        Returns:
            Video summary ID if successful, None otherwise
        """
        try:
            if not os.path.exists(video_path):
                logger.error(f"Video file not found: {video_path}")
                return None
            
            file_size = os.path.getsize(video_path)
            file_name = os.path.basename(video_path)
            
            logger.info(
                f"Starting upload: {file_name} ({file_size / (1024*1024):.1f} MB)"
            )
            
            # Progress tracking wrapper
            class ProgressFileWrapper:
                """Wrapper that tracks upload progress"""
                def __init__(self, file_obj, total_size, filename):
                    self.file = file_obj
                    self.total = max(total_size, 1)
                    self.filename = filename
                    self.bytes_sent = 0
                    self.last_percent = 0
                
                def read(self, size=-1):
                    chunk = self.file.read(size)
                    if chunk:
                        self.bytes_sent += len(chunk)
                        percent = int((self.bytes_sent * 100) / self.total)
                        
                        # Log every 25% to avoid spam
                        if percent // 25 > self.last_percent // 25:
                            mb_sent = self.bytes_sent / (1024 * 1024)
                            mb_total = self.total / (1024 * 1024)
                            logger.info(
                                f"  Upload progress: {percent}% "
                                f"({mb_sent:.1f}/{mb_total:.1f} MB)"
                            )
                            self.last_percent = percent
                    
                    return chunk
                
                def __len__(self):
                    return self.total
            
            # Open file and wrap with progress tracker
            with open(video_path, 'rb') as f:
                wrapped_file = ProgressFileWrapper(f, file_size, file_name)
                
                # Prepare multipart upload
                files = {
                    'video': (file_name, wrapped_file, 'video/mp4')
                }
                
                data = {
                    'camera_id': str(camera_id),
                    'metadata': json.dumps(metadata or {}),
                }
                
                # Use requests.post directly (not session) to avoid 
                # Content-Type: application/json header
                response = requests.post(
                    self._url('video-summaries/upload'),
                    files=files,
                    data=data,
                    timeout=120,  # Longer timeout for large files
                    headers={
                        'User-Agent': 'ThirdUmpire-Device/1.0',
                    },
                )
            
            # File is now closed (exited context manager)
            
            if response.status_code in [200, 201]:
                result = response.json()
                summary_id = result.get('id')
                logger.info(
                    f"✅ Upload complete: {file_name} → Summary ID {summary_id}"
                )
                return summary_id
            else:
                logger.error(
                    f"❌ Upload failed: {response.status_code} - {response.text[:200]}"
                )
                return None
                
        except requests.exceptions.Timeout:
            logger.error(f"Upload timeout (>120s): {file_name}")
            return None
        except requests.exceptions.ConnectionError as e:
            logger.error(f"Connection error during upload: {e}")
            return None
        except Exception as e:
            logger.error(f"Upload error: {e}", exc_info=True)
            return None
    
    def test_connection(self) -> bool:
        """Test connection to backend API health endpoint."""
        try:
            response = self.session.get(self._url('health'), timeout=5)
            return response.status_code == 200
        except Exception:
            return False


# Example usage
if __name__ == '__main__':
    print("=" * 60)
    print("API CLIENT TEST")
    print("=" * 60)
    
    # Initialize API client
    api = APIClient('http://localhost:5000')
    
    print(f"\nBackend URL: {api.base_url}")
    print(f"API Version: {api.api_version}")
    
    # Test connection
    print("\nTesting connection to backend...")
    if api.test_connection():
        print("✅ Backend is reachable")
    else:
        print("❌ Cannot connect to backend (is Flask running?)")
    
    print("\n" + "=" * 60)