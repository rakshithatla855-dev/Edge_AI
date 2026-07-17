#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import json
import time
import socket
import subprocess
from datetime import datetime


class NetworkMonitor:
    """
    Network status monitor with multiple levels.
    
    Levels:
        - excellent : latency < 20ms, no packet loss
        - good      : latency < 50ms, no packet loss
        - fair      : latency < 100ms, packet loss < 5%
        - weak      : latency < 200ms, packet loss < 20%
        - poor      : latency < 500ms, packet loss < 50%
        - critical  : latency >= 500ms or packet loss >= 50%
        - offline   : no connection
    """

    LEVELS = {
        "excellent": {"icon": "??", "score": 6},
        "good":      {"icon": "??", "score": 5},
        "fair":      {"icon": "??", "score": 4},
        "weak":      {"icon": "??", "score": 3},
        "poor":      {"icon": "??", "score": 2},
        "critical":  {"icon": "??", "score": 1},
        "offline":   {"icon": "?", "score": 0}
    }

    def __init__(self, status_dir="network_status"):
        self.status_dir = status_dir
        self.status_file = os.path.join(status_dir, "device_status.json")
        os.makedirs(status_dir, exist_ok=True)
        
        self._last_update = 0
        self._update_interval = 5  # seconds

    def _ping_host(self, host, count=3, timeout=2):
        """
        Ping a host and return (latency_ms, packet_loss_percent).
        Returns (None, 100) if unreachable.
        """
        try:
            cmd = ["ping", "-c", str(count), "-W", str(timeout), host]
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout * count + 5
            )
            
            output = result.stdout
            
            # Parse packet loss
            packet_loss = 100
            if "% packet loss" in output:
                for part in output.split():
                    if "%" in part:
                        try:
                            packet_loss = float(part.replace("%", "").replace(",", ""))
                            break
                        except:
                            pass
            
            # Parse latency (avg)
            latency = None
            if "min/avg/max" in output or "rtt" in output:
                for line in output.split("\n"):
                    if "avg" in line and "/" in line:
                        parts = line.split("=")[-1].strip().split("/")
                        if len(parts) >= 2:
                            try:
                                latency = float(parts[1])  # avg value
                            except:
                                pass
                        break
            
            return latency, packet_loss
            
        except subprocess.TimeoutExpired:
            return None, 100
        except Exception:
            return None, 100

    def _check_socket_connection(self, host, port, timeout=3):
        """Check if TCP connection is possible."""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            result = sock.connect_ex((host, port))
            sock.close()
            return result == 0
        except:
            return False

    def _calculate_level(self, latency, packet_loss):
        """
        Calculate network level based on latency and packet loss.
        """
        if latency is None or packet_loss >= 100:
            return "offline"
        
        if packet_loss >= 50:
            return "critical"
        
        if latency >= 500 or packet_loss >= 20:
            return "critical"
        
        if latency >= 200 or packet_loss >= 10:
            return "poor"
        
        if latency >= 100 or packet_loss >= 5:
            return "weak"
        
        if latency >= 50 or packet_loss >= 2:
            return "fair"
        
        if latency >= 20:
            return "good"
        
        return "excellent"

    def check_network(self, dvr_ip=None, test_host="8.8.8.8"):
        """
        Check network status.
        
        Args:
            dvr_ip: DVR IP address to check
            test_host: External host to ping (default: Google DNS)
        
        Returns:
            dict with network status details
        """
        # Check internet connectivity
        internet_latency, internet_loss = self._ping_host(test_host, count=3)
        internet_level = self._calculate_level(internet_latency, internet_loss)
        internet_connected = internet_level != "offline"
        
        # Check DVR connectivity
        dvr_connected = False
        dvr_latency = None
        dvr_loss = 100
        dvr_level = "offline"
        
        if dvr_ip:
            dvr_latency, dvr_loss = self._ping_host(dvr_ip, count=2)
            dvr_level = self._calculate_level(dvr_latency, dvr_loss)
            dvr_connected = dvr_level != "offline"
            
            # Also check RTSP port
            if dvr_connected:
                rtsp_ok = self._check_socket_connection(dvr_ip, 554, timeout=2)
                if not rtsp_ok:
                    dvr_level = "poor"
        
        # Overall network level (worst of internet and DVR)
        internet_score = self.LEVELS.get(internet_level, {}).get("score", 0)
        dvr_score = self.LEVELS.get(dvr_level, {}).get("score", 0)
        
        if dvr_ip:
            overall_score = min(internet_score, dvr_score)
        else:
            overall_score = internet_score
        
        # Find level name from score
        overall_level = "offline"
        for level, info in self.LEVELS.items():
            if info["score"] == overall_score:
                overall_level = level
                break
        
        return {
            "level": overall_level,
            "icon": self.LEVELS[overall_level]["icon"],
            "score": overall_score,
            "internet": {
                "connected": internet_connected,
                "level": internet_level,
                "latency_ms": round(internet_latency, 1) if internet_latency else None,
                "packet_loss": round(internet_loss, 1)
            },
            "dvr": {
                "connected": dvr_connected,
                "level": dvr_level,
                "latency_ms": round(dvr_latency, 1) if dvr_latency else None,
                "packet_loss": round(dvr_loss, 1),
                "ip": dvr_ip
            }
        }

    def update_status(self, camera_name, recording=True, dvr_ip=None, crowd_count=0):
        """
        Update device status JSON file.
        
        Args:
            camera_name: Current camera name
            recording: Is recording active
            dvr_ip: DVR IP address
            crowd_count: Current crowd count
        """
        now = time.time()
        
        # Rate limit updates
        if now - self._last_update < self._update_interval:
            return
        
        self._last_update = now
        
        try:
            # Check network
            network_info = self.check_network(dvr_ip=dvr_ip)
            
            status = {
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "network": {
                    "level": network_info["level"],
                    "icon": network_info["icon"],
                    "score": network_info["score"],
                    "internet_connected": network_info["internet"]["connected"],
                    "internet_latency_ms": network_info["internet"]["latency_ms"],
                    "dvr_connected": network_info["dvr"]["connected"],
                    "dvr_latency_ms": network_info["dvr"]["latency_ms"]
                },
                "recording": recording,
                "camera": camera_name,
                "crowd_count": crowd_count
            }
            
            with open(self.status_file, "w") as f:
                json.dump(status, f, indent=2)
                
        except Exception as e:
            print(f"[NetworkMonitor] Error updating status: {e}")

    def get_status(self):
        """Read current status from JSON file."""
        try:
            if os.path.exists(self.status_file):
                with open(self.status_file, "r") as f:
                    return json.load(f)
        except:
            pass
        return None

    def get_level_info(self, level):
        """Get icon and score for a level."""
        return self.LEVELS.get(level, {"icon": "?", "score": 0})