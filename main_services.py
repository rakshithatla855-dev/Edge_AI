#!/usr/bin/env python3
"""
Service Orchestrator
Runs all backend communication services
Works ALONGSIDE your existing main.py
"""

import asyncio
import signal
import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from core.config_manager import ConfigManager
from core.api_client import APIClient
from services.heartbeat_service import HeartbeatService
#from services.analytics_upload_service import AnalyticsUploadService
from services.metrics_hourly_upload_service import MetricsHourlyUploadService
from services.device_highlight_server import DeviceHighlightServer
from utils.logger import get_logger, DeviceLogger

logger = get_logger('ServiceOrchestrator')

class ServiceOrchestrator:
    """Orchestrates all backend communication services"""
    
    def __init__(self):
        print("\n" + "=" * 60)
        print("THIRD UMPIRE - SERVICE ORCHESTRATOR")
        print("=" * 60)
        
        # Load configuration
        config_path = project_root / 'config' / 'device_config.json'
        self.config_manager = ConfigManager(str(config_path))
        
        # Initialize logger
        log_config = self.config_manager.get('logging', {})
        DeviceLogger(log_config)
        
        # Get hardware UUID
        self.hardware_uuid = self._get_hardware_uuid()
        self.config_manager.set('device.hardware_uuid', self.hardware_uuid)
        
        print(f"Hardware UUID: {self.hardware_uuid}")
        
        # Create API client
        backend_url = self.config_manager.get('backend.url')
        api_version = self.config_manager.get('backend.api_version', 'v1')
        self.api_client = APIClient(backend_url, api_version)
        
        print(f"Backend URL: {backend_url}")
        print("=" * 60)
        
        # Initialize services list
        self.services = []
        self.running = False
        
    def _get_hardware_uuid(self):
        """Get hardware UUID"""
        try:
            from factory.get_uno_q_uuid import get_uno_q_uuid
            uuid = get_uno_q_uuid()
            return uuid if uuid else "TU-UNOQ-UNKNOWN"
        except Exception as e:
            logger.warning(f"Could not get hardware UUID: {e}")
            return "TU-UNOQ-UNKNOWN"
    
    async def start(self):
        """Start all services"""
        logger.info("Initializing services...")
        
        # Create heartbeat service (required for others)
        heartbeat = HeartbeatService(self.config_manager, self.api_client)
        
        # Check which services are enabled
        heartbeat_enabled = self.config_manager.get('services.heartbeat.enabled', True)
        analytics_enabled = self.config_manager.get('services.analytics.enabled', False)
        metrics_hourly_enabled = self.config_manager.get('services.metrics_hourly.enabled', True)
        video_server_enabled = self.config_manager.get('services.device_video_server.enabled', True)
        
        print("\nEnabled Services:")
        print("-" * 60)
        
        # Start heartbeat service
        if heartbeat_enabled:
            print("✅ Heartbeat Service (every 60s)")
            self.services.append(heartbeat.start())
        else:
            print("❌ Heartbeat Service (disabled)")

        # Start analytics upload service
        if analytics_enabled:
            print("✅ Analytics Upload Service")
            analytics = AnalyticsUploadService(
                self.config_manager,
                self.api_client,
                heartbeat,
            )
            self.services.append(analytics.start())
        else:
            print("❌ Analytics Upload Service (disabled)")

        # Hourly device stats: aggregated_metrics.json → POST /devices/metrics/hourly
        if metrics_hourly_enabled:
            grace = int(self.config_manager.get('services.metrics_hourly.grace_minutes', 5))
            print(f'✅ Metrics Hourly Upload Service (:{grace:02d} after each hour)')
            metrics_hourly = MetricsHourlyUploadService(
                self.config_manager,
                self.api_client,
            )
            self.services.append(metrics_hourly.start())
        else:
            print('❌ Metrics Hourly Upload Service (disabled)')

        if video_server_enabled:
            print("✅ Device Highlight HTTP Server (highlights → HTTP on device)")
            try:
                video_server = DeviceHighlightServer(self.config_manager)
                self.services.append(video_server.start())
            except Exception as e:
                logger.error(f"Failed to initialize Device Highlight HTTP Server: {e}")
                print("❌ Device Highlight HTTP Server (failed to initialize)")
        else:
            print("❌ Device Highlight HTTP Server (disabled)")
        
        print("=" * 60)
        print(f"Starting {len(self.services)} service(s)...")
        print("Press Ctrl+C to stop")
        print("=" * 60)
        print()
        
        # Start all services
        self.running = True
        try:
            await asyncio.gather(*self.services)
        except asyncio.CancelledError:
            logger.info("Services cancelled")
        finally:
            self.running = False
    
    async def stop(self):
        """Stop all services"""
        logger.info("Stopping services...")
        self.running = False
        
        # Cancel all tasks
        for task in asyncio.all_tasks():
            task.cancel()
        
        logger.info("All services stopped")

async def main():
    """Main entry point"""
    orchestrator = ServiceOrchestrator()
    
    # Handle Ctrl+C gracefully
    loop = asyncio.get_event_loop()
    
    def signal_handler(sig, frame):
        logger.info("Received stop signal")
        loop.create_task(orchestrator.stop())
        loop.stop()
    
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    # Start services
    await orchestrator.start()

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n✅ Services stopped cleanly")
    except Exception as e:
        print(f"\n❌ Error: {e}")
        import traceback
        traceback.print_exc()