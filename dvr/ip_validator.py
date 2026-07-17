#!/usr/bin/env python3

import socket
import subprocess
import time
import cv2
from urllib.parse import quote


class DVRIPValidator:

    def __init__(self, username, password, port, brand="hikvision"):
        self.username = username
        self.password = password
        self.port = port
        self.brand = brand.lower() if brand else "hikvision"
        self.decoder = None

    def set_decoder(self, decoder):
        self.decoder = decoder

    def ping_host(self, ip, timeout=2):
        try:
            result = subprocess.run(
                ["ping", "-c", "1", "-W", str(timeout), ip],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout + 1
            )
            return result.returncode == 0
        except Exception:
            return False

    def check_rtsp_port(self, ip, timeout=2):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            result = sock.connect_ex((ip, int(self.port)))
            sock.close()
            return result == 0
        except Exception:
            return False

    def build_rtsp_patterns(self, ip, channel=1):
        user = quote(self.username, safe="")
        pwd = quote(self.password, safe="")

        patterns = []

        # Hikvision:
        # Main stream: /Streaming/Channels/101
        # Sub stream : /Streaming/Channels/102
        # Channel 8 main/sub: 801 / 802
        hikvision_patterns = [
            f"rtsp://{user}:{pwd}@{ip}:{self.port}/Streaming/Channels/{channel}01",
            f"rtsp://{user}:{pwd}@{ip}:{self.port}/Streaming/Channels/{channel}02",
        ]

        # Dahua / CP Plus:
        dahua_patterns = [
            f"rtsp://{user}:{pwd}@{ip}:{self.port}/cam/realmonitor?channel={channel}&subtype=0",
            f"rtsp://{user}:{pwd}@{ip}:{self.port}/cam/realmonitor?channel={channel}&subtype=1",
        ]

        generic_patterns = [
            f"rtsp://{user}:{pwd}@{ip}:{self.port}/stream{channel}",
            f"rtsp://{user}:{pwd}@{ip}:{self.port}/",
        ]

        if self.brand == "hikvision":
            patterns.extend(hikvision_patterns)
            patterns.extend(dahua_patterns)
            patterns.extend(generic_patterns)

        elif self.brand in ("dahua", "cpplus", "cp_plus"):
            patterns.extend(dahua_patterns)
            patterns.extend(hikvision_patterns)
            patterns.extend(generic_patterns)

        else:
            patterns.extend(hikvision_patterns)
            patterns.extend(dahua_patterns)
            patterns.extend(generic_patterns)

        return patterns

    def verify_rtsp_stream(self, ip, channel=1, timeout=8):
        patterns = self.build_rtsp_patterns(ip, channel)

        for url in patterns:
            print(f"[DVR-VALIDATOR] Testing RTSP: {url}")

            cap = None

            try:
                cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)

                if cap is None or not cap.isOpened():
                    if cap:
                        cap.release()
                    continue

                start = time.time()

                while time.time() - start < timeout:
                    ok, frame = cap.read()

                    if ok and frame is not None:
                        cap.release()
                        print(f"[DVR-VALIDATOR] ✅ Working RTSP URL: {url}")
                        return True, url

                    time.sleep(0.3)

                cap.release()

            except Exception as e:
                print(f"[DVR-VALIDATOR] RTSP test failed: {e}")

                if cap:
                    try:
                        cap.release()
                    except Exception:
                        pass

                continue

        return False, None

    def is_old_ip_working(self, old_ip, channel=1, retries=3):

        print(f"[DVR-VALIDATOR] Checking if old IP {old_ip} is still working...")

        for attempt in range(retries):

            if self.ping_host(old_ip):

                if self.check_rtsp_port(old_ip):

                    working, _ = self.verify_rtsp_stream(old_ip, channel)

                    if working:
                        print(f"[DVR-VALIDATOR] ✅ Old IP {old_ip} is WORKING")
                        return True

                else:
                    print(f"[DVR-VALIDATOR] RTSP port closed on old IP {old_ip}")

            else:
                print(f"[DVR-VALIDATOR] Ping failed for old IP {old_ip}")

            if attempt < retries - 1:
                print(f"[DVR-VALIDATOR] Retry {attempt + 2}/{retries}...")
                time.sleep(2)

        print(f"[DVR-VALIDATOR] ❌ Old IP {old_ip} is NOT working")
        return False

    def validate_new_ip(self, new_ip, channel=1):

        print(f"[DVR-VALIDATOR] Validating new IP {new_ip}...")

        if not self.ping_host(new_ip):
            print(f"[DVR-VALIDATOR] ❌ Ping failed for {new_ip}")
            return False, None

        if not self.check_rtsp_port(new_ip):
            print(f"[DVR-VALIDATOR] ❌ RTSP port closed on {new_ip}")
            return False, None

        working, rtsp_url = self.verify_rtsp_stream(new_ip, channel)

        if working:
            print(f"[DVR-VALIDATOR] ✅ {new_ip} is a valid DVR")
            return True, rtsp_url

        print(f"[DVR-VALIDATOR] ❌ {new_ip} is NOT a valid DVR RTSP source")
        return False, None

    def safe_switch_ip(self, old_ip, new_ip, channel=1):

        if old_ip == new_ip:
            return False, None, "Same IP"

        print("\n" + "=" * 60)
        print("[DVR-VALIDATOR] IP SWITCH REQUEST")
        print("Old:", old_ip)
        print("New:", new_ip)
        print("Brand:", self.brand)
        print("Channel:", channel)
        print("=" * 60)

        if self.is_old_ip_working(old_ip, channel):
            return False, None, "Old IP still working"

        valid, rtsp = self.validate_new_ip(new_ip, channel)

        if not valid:
            return False, None, "New IP not DVR"

        print("[DVR-VALIDATOR] ✅ Switch approved")

        return True, rtsp, "Switch OK"


def load_blocked_ips():

    blocked = {
        "192.168.0.1",
        "192.168.1.1",
        "172.16.0.1"
    }

    try:
        with open("blocked_ips.txt") as f:
            for line in f:
                line = line.strip()

                if line and not line.startswith("#"):
                    blocked.add(line)

    except Exception:
        pass

    return blocked


def scan_for_dvr_ips(port=554, timeout=0.5):

    blocked = load_blocked_ips()
    potential = []

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))

        local_ip = s.getsockname()[0]

        s.close()

        subnet = ".".join(local_ip.split(".")[:-1]) + "."

        print(f"[DVR-SCAN] Scanning {subnet}0/24")

        for i in range(1, 255):

            ip = subnet + str(i)

            if ip in blocked:
                continue

            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(timeout)

                if sock.connect_ex((ip, int(port))) == 0:
                    potential.append(ip)
                    print(f"[DVR-SCAN] Found RTSP device: {ip}")

                sock.close()

            except Exception:
                pass

        return potential

    except Exception as e:
        print("[DVR-SCAN] Error:", e)
        return []