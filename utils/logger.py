#!/usr/bin/env python3
"""
Logging System
Centralized logging for all services
"""

import logging
import logging.handlers
import sys
from pathlib import Path

class DeviceLogger:
    _instance = None
    
    def __new__(cls, config=None):
        if cls._instance is None:
            cls._instance = super(DeviceLogger, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance
    
    def __init__(self, config=None):
        if self._initialized:
            return
        
        self._initialized = True
        self.config = config or {}
        self._setup_logger()
    
    def _setup_logger(self):
        """Setup logging configuration"""
        log_file = self.config.get('file', 'logs/device.log')
        log_level = self.config.get('level', 'INFO')
        max_bytes = self.config.get('max_bytes', 10 * 1024 * 1024)  # 10MB
        backup_count = self.config.get('backup_count', 5)
        
        # Create logs directory
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        
        # Create logger
        self.logger = logging.getLogger('ThirdUmpire')
        self.logger.setLevel(getattr(logging, log_level))
        
        # Clear existing handlers
        self.logger.handlers.clear()
        
        # File handler with rotation (UTF-8 encoding)
        file_handler = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding='utf-8'  # ← FIX: UTF-8 encoding for emojis
        )
        file_handler.setLevel(getattr(logging, log_level))
        
        # Console handler with UTF-8 encoding (Windows fix)
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(getattr(logging, log_level))
        
        # Set UTF-8 for console on Windows
        if sys.platform == 'win32':
            # Reconfigure stdout to use UTF-8
            sys.stdout.reconfigure(encoding='utf-8')
        
        # Formatter
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        file_handler.setFormatter(formatter)
        console_handler.setFormatter(formatter)
        
        # Add handlers
        self.logger.addHandler(file_handler)
        self.logger.addHandler(console_handler)
    
    def get_logger(self, name):
        """Get logger for specific module"""
        return logging.getLogger(f'ThirdUmpire.{name}')

# Global logger instance
def get_logger(name):
    """Get logger for module"""
    device_logger = DeviceLogger()
    return device_logger.get_logger(name)

# Example usage
if __name__ == '__main__':
    print("=" * 60)
    print("LOGGER TEST")
    print("=" * 60)
    
    # Initialize logger
    log_config = {
        'file': 'logs/test.log',
        'level': 'INFO'
    }
    DeviceLogger(log_config)
    
    # Get logger
    logger = get_logger('Test')
    
    # Test logging
    logger.info("Logger initialized successfully")
    logger.warning("This is a warning")
    logger.error("This is an error")
    
    print("\nCheck logs/test.log for output")
    print("=" * 60)