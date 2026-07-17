#!/usr/bin/env python3
"""
Get Arduino UNO Q hardware UUID
Uses MAC address as unique identifier
"""

import subprocess
import re
import sys
import os
from pathlib import Path

def get_mac_from_interface(interface):
    """
    Try to get MAC address from a network interface
    Returns MAC address string or None
    """
    # Skip loopback and virtual interfaces
    if interface == 'lo' or interface.startswith('docker') or interface.startswith('l4tbr') or interface.startswith('tailscale'):
        return None
    
    try:
        # Method 1: Try /sys/class/net/{interface}/address
        mac_file = Path(f'/sys/class/net/{interface}/address')
        if mac_file.exists():
            mac = mac_file.read_text().strip()
            # Validate MAC format (XX:XX:XX:XX:XX:XX)
            if re.match(r'^([0-9a-f]{2}:){5}[0-9a-f]{2}$', mac, re.IGNORECASE):
                return mac.upper()
    except Exception:
        pass
    
    try:
        # Method 2: Try ip link show
        result = subprocess.run(
            ['ip', 'link', 'show', interface],
            capture_output=True,
            text=True
        )
        
        if result.returncode == 0:
            # Extract MAC address
            match = re.search(r'link/ether ([0-9a-f:]{17})', result.stdout)
            if match:
                mac = match.group(1)
                if re.match(r'^([0-9a-f]{2}:){5}[0-9a-f]{2}$', mac, re.IGNORECASE):
                    return mac.upper()
    except Exception:
        pass
    
    return None

def get_uno_q_uuid():
    """
    Get Arduino UNO Q unique identifier
    Uses MAC address from first available network interface
    """
    # Priority order: WiFi interfaces first, then Ethernet
    priority_interfaces = [
        'wlan0', 'wlan1', 'wlP1p1s0', 'wlP1p1s1',  # WiFi
        'eth0', 'enP8p1s0', 'enp0s0',  # Ethernet
    ]
    
    # First, try priority interfaces
    for interface in priority_interfaces:
        mac = get_mac_from_interface(interface)
        if mac:
            mac_clean = mac.replace(':', '').upper()
            return f"TU-UNOQ-{mac_clean[-8:]}"
    
    # If no priority interface found, scan all interfaces
    try:
        result = subprocess.run(
            ['ip', 'link', 'show'],
            capture_output=True,
            text=True
        )
        
        if result.returncode == 0:
            # Extract all interface names
            interfaces = re.findall(r'^\d+:\s+([^:]+):', result.stdout, re.MULTILINE)
            
            for interface in interfaces:
                interface = interface.strip()
                mac = get_mac_from_interface(interface)
                if mac:
                    mac_clean = mac.replace(':', '').upper()
                    return f"TU-UNOQ-{mac_clean[-8:]}"
    except Exception:
        pass
    
    return None

if __name__ == '__main__':
    uuid = get_uno_q_uuid()
    if uuid:
        # Print just the UUID (for script parsing)
        print(uuid)
    else:
        print("❌ Could not get UUID", file=sys.stderr)
        sys.exit(1)