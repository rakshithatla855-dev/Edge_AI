#!/usr/bin/env python3
"""
Device Configurator
Applies backend configuration to device automatically
Replaces manual credential setup
"""

import json
import base64
from pathlib import Path
from datetime import datetime
from urllib.parse import quote

class DeviceConfigurator:
    """
    Applies backend configuration to device
    Replaces manual credential setup with backend-driven config
    """
    
    def __init__(self, data_dir):
        """
        Initialize configurator
        
        Args:
            data_dir: Path to data directory (from config.paths)
        """
        self.data_dir = Path(data_dir)
        self.config_file = self.data_dir / 'backend_config.json'
        self.credentials_file = self.data_dir / 'credentials.json'
        self.last_config_hash = None
    
    def apply_config(self, backend_config):
        """
        Apply configuration from backend heartbeat response
        
        Args:
            backend_config: Dict from heartbeat response
        
        Returns:
            bool: True if config applied successfully
        """
        try:
            # Save full backend config
            self._save_backend_config(backend_config)
            
            # Extract and apply DVR config
            dvr_config = backend_config.get('dvr')
            cameras = backend_config.get('cameras', [])
            
            if dvr_config and cameras:
                success = self._apply_dvr_config(dvr_config, cameras)
                if success:
                    print(f"[CONFIGURATOR] ✅ DVR configuration applied")
                    return True
                else:
                    print(f"[CONFIGURATOR] ⚠️ No enabled cameras found")
                    return False
            else:
                print(f"[CONFIGURATOR] ⏳ Device not configured yet (no DVR or cameras)")
                return False
                
        except Exception as e:
            print(f"[CONFIGURATOR] ❌ Config apply error: {e}")
            import traceback
            traceback.print_exc()
            return False
    
    def _save_backend_config(self, config):
        """Save complete backend config to file"""
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        
        # Add timestamp
        config['_updated_at'] = datetime.now().isoformat()
        
        with open(self.config_file, 'w') as f:
            json.dump(config, f, indent=2)
    
    def _apply_dvr_config(self, dvr_config, cameras):
        """
        Create credentials.json compatible with existing DVR code
        
        Args:
            dvr_config: DVR configuration from backend
            cameras: List of cameras
        
        Returns:
            bool: True if credentials created successfully
        """
        # Decrypt password
        password_encrypted = dvr_config.get('password_encrypted', '')
        if not password_encrypted:
            # Try direct password field (if backend returns decrypted)
            password = dvr_config.get('password', '')
        else:
            try:
                password = base64.b64decode(password_encrypted).decode('utf-8')
            except Exception as e:
                print(f"[CONFIGURATOR] ❌ Password decryption failed: {e}")
                return False
        
        # Find primary camera (first enabled camera)
        primary_camera = next((c for c in cameras if c.get('enabled')), None)
        if not primary_camera:
            print("[CONFIGURATOR] ⚠️ No enabled cameras found")
            return False
        
        # Build RTSP URL
        channel = primary_camera['channel']
        rtsp_url = self._build_rtsp_url(dvr_config, password, channel)
        
        # Create credentials.json (compatible with existing dvr/credentials.py)
        credentials = {
            'ip': dvr_config['ip_address'],
            'user': dvr_config['username'],
            'pwd': password,
            'brand': dvr_config['brand'],
            'channel': channel,
            'rtsp': rtsp_url,
            '_configured_at': datetime.now().isoformat(),
            '_configured_from_backend': True
        }
        
        # Save credentials
        with open(self.credentials_file, 'w') as f:
            json.dump(credentials, f, indent=2)
        
        print(f"[CONFIGURATOR] ✅ Credentials saved for {dvr_config['brand']} @ {dvr_config['ip_address']}")
        print(f"[CONFIGURATOR] ✅ Primary camera: Channel {channel}")
        
        return True
    
    def _build_rtsp_url(self, dvr_config, password, channel):
        """
        Build RTSP URL from DVR config
        
        Args:
            dvr_config: DVR config dict
            password: Decrypted password
            channel: Camera channel number
        
        Returns:
            str: Complete RTSP URL
        """
        # Import rtsp_path function from existing dvr module
        try:
            from dvr.rtsp import rtsp_path
        except ImportError:
            # Fallback to generic path if import fails
            def rtsp_path(brand, ch):
                return f"/Streaming/Channels/{ch}01"
        
        user = quote(dvr_config['username'], safe='')
        pwd = quote(password, safe='')
        ip = dvr_config['ip_address']
        port = dvr_config.get('port', 554)
        brand = dvr_config['brand']
        
        # Use existing rtsp_path function for brand-specific paths
        path = rtsp_path(brand, channel)
        
        return f"rtsp://{user}:{pwd}@{ip}:{port}{path}"
    
    def has_config(self):
        """
        Check if backend config exists
        
        Returns:
            bool: True if config file exists
        """
        return self.config_file.exists()
    
    def has_credentials(self):
        """
        Check if credentials file exists
        
        Returns:
            bool: True if credentials file exists
        """
        return self.credentials_file.exists()
    
    def get_config(self):
        """
        Get current backend config
        
        Returns:
            dict or None: Config dict or None if not found
        """
        if not self.has_config():
            return None
        
        try:
            with open(self.config_file, 'r') as f:
                return json.load(f)
        except Exception as e:
            print(f"[CONFIGURATOR] ❌ Error reading config: {e}")
            return None
    
    def get_credentials(self):
        """
        Get current credentials
        
        Returns:
            dict or None: Credentials dict or None if not found
        """
        if not self.has_credentials():
            return None
        
        try:
            with open(self.credentials_file, 'r') as f:
                return json.load(f)
        except Exception as e:
            print(f"[CONFIGURATOR] ❌ Error reading credentials: {e}")
            return None
    
    def is_configured(self):
        """
        Check if device is fully configured
        
        Returns:
            bool: True if both backend config and credentials exist
        """
        return self.has_config() and self.has_credentials()
    
    def clear_config(self):
        """Clear all configuration files (for testing)"""
        if self.config_file.exists():
            self.config_file.unlink()
        if self.credentials_file.exists():
            self.credentials_file.unlink()
        print("[CONFIGURATOR] 🗑️ Configuration cleared")


# Example usage if run directly
if __name__ == '__main__':
    print("=" * 60)
    print("DEVICE CONFIGURATOR TEST")
    print("=" * 60)
    
    from config.paths import DATA_DIR
    
    # Initialize configurator
    configurator = DeviceConfigurator(DATA_DIR)
    
    # Test backend config
    test_config = {
        "site": {
            "id": 1,
            "name": "Test Store"
        },
        "dvr": {
            "id": 1,
            "brand": "hikvision",
            "ip_address": "192.168.1.100",
            "port": 554,
            "username": "admin",
            "password_encrypted": base64.b64encode(b"admin123").decode()
        },
        "cameras": [
            {
                "id": 1,
                "name": "Test Camera",
                "channel": 1,
                "enabled": True
            }
        ]
    }
    
    print("\n📋 Applying test configuration...")
    success = configurator.apply_config(test_config)
    
    if success:
        print("\n✅ Configuration applied successfully!")
        print("\n📁 Checking files...")
        print(f" Backend config: {configurator.has_config()}")
        print(f" Credentials: {configurator.has_credentials()}")
        print(f" Is configured: {configurator.is_configured()}")
        
        print("\n🔍 Reading credentials...")
        creds = configurator.get_credentials()
        if creds:
            print(f" IP: {creds['ip']}")
            print(f" Brand: {creds['brand']}")
            print(f" Channel: {creds['channel']}")
            print(f" RTSP: {creds['rtsp']}")
    else:
        print("\n❌ Configuration failed")
    
    print("\n" + "=" * 60)
