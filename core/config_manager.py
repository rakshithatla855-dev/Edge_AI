#!/usr/bin/env python3
"""
Configuration Manager
Loads and manages device configuration
"""

import json
from pathlib import Path

class ConfigManager:
    def __init__(self, config_path=None):
        """
        Initialize ConfigManager
        
        Args:
            config_path: Path to device_config.json
                        If None, defaults to ../config/device_config.json
        """
        if config_path is None:
            # Default: edge_video_analytics/config/device_config.json
            # We're in core/, so go up one level, then into config/
            config_path = Path(__file__).parent.parent / 'config' / 'device_config.json'
        
        self.config_path = Path(config_path)
        self.config = self.load_config()
    
    def load_config(self):
        """Load configuration from file"""
        if not self.config_path.exists():
            # Create default config
            default_config = self._get_default_config()
            self.save_config(default_config)
            return default_config
        
        with open(self.config_path, 'r') as f:
            return json.load(f)
    
    def save_config(self, config):
        """Save configuration to file"""
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.config_path, 'w') as f:
            json.dump(config, f, indent=2)
    
    def get(self, key, default=None):
        """Get configuration value using dot notation"""
        keys = key.split('.')
        value = self.config
        for k in keys:
            if isinstance(value, dict):
                value = value.get(k, default)
            else:
                return default
        return value
    
    def set(self, key, value):
        """Set configuration value using dot notation"""
        keys = key.split('.')
        config = self.config
        for k in keys[:-1]:
            config = config.setdefault(k, {})
        config[keys[-1]] = value
        self.save_config(self.config)
    
    def _get_default_config(self):
        """Get default configuration"""
        return {
            "device": {
                "hardware_uuid": "TU-UNOQ-UNKNOWN",
                "name": "Third Umpire Device"
            },
            "backend": {
                "url": "http://91.108.111.201",
                "api_version": "v1"
            },
            "services": {
                "heartbeat": {
                    "enabled": True,
                    "interval_seconds": 60
                },
                "analytics": {
                    "enabled": True,
                    "interval_seconds": 3600
                },
                "device_video_server": {
                    "enabled": True,
                    "host": "0.0.0.0",
                    "port": 8090,
                    "max_videos": 50
                }
            },
            "logging": {
                "level": "INFO",
                "file": "logs/device.log"
            }
        }