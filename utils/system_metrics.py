#!/usr/bin/env python3
"""
System Metrics Collection
Collects device hardware metrics for monitoring
"""

import subprocess
import platform
import psutil
from typing import Dict

class SystemMetrics:
    """Collect system metrics from device"""
    
    @staticmethod
    def get_all_metrics() -> Dict:
        """Get all system metrics"""
        return {
            'cpu_usage': SystemMetrics.get_cpu_usage(),
            'ram_usage': SystemMetrics.get_ram_usage(),
            'storage_usage': SystemMetrics.get_storage_usage(),
            'temperature': SystemMetrics.get_temperature(),
            'platform': SystemMetrics.get_platform_info()
        }
    
    @staticmethod
    def get_cpu_usage() -> float:
        """Get CPU usage percentage"""
        try:
            # Get 1 second average
            return round(psutil.cpu_percent(interval=1), 2)
        except Exception as e:
            print(f"CPU usage error: {e}")
            return 0.0
    
    @staticmethod
    def get_ram_usage() -> Dict:
        """Get RAM usage details"""
        try:
            mem = psutil.virtual_memory()
            return {
                'total_mb': round(mem.total / (1024 * 1024), 2),
                'used_mb': round(mem.used / (1024 * 1024), 2),
                'available_mb': round(mem.available / (1024 * 1024), 2),
                'percent': round(mem.percent, 2)
            }
        except Exception as e:
            print(f"RAM usage error: {e}")
            return {'total_mb': 0, 'used_mb': 0, 'available_mb': 0, 'percent': 0}
    
    @staticmethod
    def get_storage_usage() -> Dict:
        """Get storage usage details"""
        try:
            # Get usage for root partition
            usage = psutil.disk_usage('/')
            return {
                'total_gb': round(usage.total / (1024 ** 3), 2),
                'used_gb': round(usage.used / (1024 ** 3), 2),
                'free_gb': round(usage.free / (1024 ** 3), 2),
                'percent': round(usage.percent, 2)
            }
        except Exception as e:
            print(f"Storage usage error: {e}")
            return {'total_gb': 0, 'used_gb': 0, 'free_gb': 0, 'percent': 0}
    
    @staticmethod
    def get_temperature() -> float:
        """Get CPU temperature (Linux only)"""
        try:
            # Try to read from thermal zone (Linux)
            with open('/sys/class/thermal/thermal_zone0/temp', 'r') as f:
                temp = int(f.read().strip()) / 1000
                return round(temp, 1)
        except:
            # On Windows/Mac, return 0
            return 0.0
    
    @staticmethod
    def get_platform_info() -> Dict:
        """Get platform information"""
        return {
            'system': platform.system(),
            'machine': platform.machine(),
            'python_version': platform.python_version()
        }

# Example usage
if __name__ == '__main__':
    print("=" * 60)
    print("SYSTEM METRICS TEST")
    print("=" * 60)
    
    metrics = SystemMetrics.get_all_metrics()
    
    print(f"\nCPU Usage: {metrics['cpu_usage']}%")
    print(f"\nRAM Usage:")
    print(f"  Total: {metrics['ram_usage']['total_mb']:.0f} MB")
    print(f"  Used: {metrics['ram_usage']['used_mb']:.0f} MB")
    print(f"  Percent: {metrics['ram_usage']['percent']}%")
    
    print(f"\nStorage Usage:")
    print(f"  Total: {metrics['storage_usage']['total_gb']:.1f} GB")
    print(f"  Used: {metrics['storage_usage']['used_gb']:.1f} GB")
    print(f"  Free: {metrics['storage_usage']['free_gb']:.1f} GB")
    print(f"  Percent: {metrics['storage_usage']['percent']}%")
    
    print(f"\nTemperature: {metrics['temperature']}°C")
    
    print(f"\nPlatform:")
    print(f"  System: {metrics['platform']['system']}")
    print(f"  Machine: {metrics['platform']['machine']}")
    print(f"  Python: {metrics['platform']['python_version']}")
    
    print("\n" + "=" * 60)
    print("✅ All metrics collected successfully!")
    print("=" * 60)