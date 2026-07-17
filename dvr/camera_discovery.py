import cv2
import socket
from urllib.parse import quote


def is_port_open(ip, port, timeout=2):
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)

        result = sock.connect_ex((ip, int(port)))

        sock.close()

        return result == 0

    except Exception:
        return False


def encode_credentials(user, pwd):
    return quote(user, safe=""), quote(pwd, safe="")


def test_rtsp(rtsp_url, timeout_frames=5):
    """
    Validate RTSP by actually reading frames.
    """

    try:
        cap = cv2.VideoCapture(rtsp_url, cv2.CAP_FFMPEG)

        if not cap.isOpened():
            return False

        for _ in range(timeout_frames):
            ret, frame = cap.read()

            if ret and frame is not None:
                cap.release()
                return True

        cap.release()

    except Exception:
        pass

    return False


def discover_cameras(ip, user, pwd, port, max_ch=16):
    """
    Auto-discover DVR channels.

    Supported:
      Hikvision Main Stream    CHxx01
      Hikvision Sub Stream     CHxx02
      Dahua / CP Plus
      Generic stream
    """

    cams = []

    print("\n🔍 Discovering cameras...\n")

    if not is_port_open(ip, port):
        print(f"❌ RTSP port {port} closed on {ip}")
        return cams

    user_enc, pwd_enc = encode_credentials(user, pwd)

    for ch in range(1, max_ch + 1):

        print(f"\n-----------------------------")
        print(f"Testing Channel {ch}")
        print(f"-----------------------------")

        # =====================================================
        # Hikvision Main Stream
        # =====================================================

        hik_main = (
            f"rtsp://{user_enc}:{pwd_enc}@{ip}:{port}"
            f"/Streaming/Channels/{ch}01"
        )

        print(f"Testing Hikvision Main CH{ch}")

        if test_rtsp(hik_main):
            print(f"✅ Hikvision Main CH{ch}")

            cams.append((ch, hik_main))

        # =====================================================
        # Hikvision Sub Stream
        # =====================================================

        hik_sub = (
            f"rtsp://{user_enc}:{pwd_enc}@{ip}:{port}"
            f"/Streaming/Channels/{ch}02"
        )

        print(f"Testing Hikvision Sub CH{ch}")

        if test_rtsp(hik_sub):
            print(f"✅ Hikvision Sub CH{ch}")

            cams.append((ch, hik_sub))

        # =====================================================
        # Dahua / CP Plus
        # =====================================================

        dahua = (
            f"rtsp://{user_enc}:{pwd_enc}@{ip}:{port}"
            f"/cam/realmonitor?channel={ch}&subtype=0"
        )

        print(f"Testing Dahua CH{ch}")

        if test_rtsp(dahua):
            print(f"✅ Dahua CH{ch}")

            cams.append((ch, dahua))

        # =====================================================
        # Generic
        # =====================================================

        generic = (
            f"rtsp://{user_enc}:{pwd_enc}@{ip}:{port}"
            f"/stream{ch}"
        )

        print(f"Testing Generic CH{ch}")

        if test_rtsp(generic):
            print(f"✅ Generic CH{ch}")

            cams.append((ch, generic))

    print("\n======================================")

    if not cams:
        print("❌ No RTSP streams found")
        print("Check:")
        print("  • DVR IP")
        print("  • Username")
        print("  • Password")
        print("  • RTSP enabled")
        print("  • Camera channels active")

    else:
        print(f"🎯 Total Streams Found: {len(cams)}")

        for ch, rtsp in cams:
            print(f"CH{ch} | {rtsp}")

    print("======================================\n")

    return cams