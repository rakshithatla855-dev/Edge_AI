import cv2
import subprocess
from urllib.parse import urlsplit, urlunsplit, unquote, quote


def normalize_rtsp_url(rtsp_url):
    """
    Fix double-encoded RTSP passwords.
    Example:
    SemiCore%25402025 -> SemiCore%402025
    SemiCore@2025     -> SemiCore%402025
    """
    parts = urlsplit(rtsp_url)

    username = unquote(parts.username or "")
    password = unquote(parts.password or "")

    username = quote(username, safe="")
    password = quote(password, safe="")

    host = parts.hostname
    port = f":{parts.port}" if parts.port else ""

    netloc = f"{username}:{password}@{host}{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def detect_rtsp_codec(rtsp_url):
    """
    Detect RTSP codec using ffprobe.
    Returns: h264, h265, or None
    """
    try:
        cmd = [
            "ffprobe",
            "-v", "error",
            "-rtsp_transport", "tcp",
            "-select_streams", "v:0",
            "-show_entries", "stream=codec_name",
            "-of", "default=noprint_wrappers=1:nokey=1",
            rtsp_url,
        ]

        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=8,
        )

        codec = result.stdout.strip().lower()

        if codec in ("h264", "avc1"):
            return "h264"

        if codec in ("hevc", "h265"):
            return "h265"

    except Exception as e:
        print(f"[RTSP] ffprobe codec detect failed: {e}")

    return None


def build_gst_pipeline(rtsp_url, codec):
    """
    Build GStreamer pipeline based on codec.
    """

    if codec == "h264":
        return (
            f'rtspsrc location="{rtsp_url}" protocols=tcp latency=200 name=src '
            f'src. ! application/x-rtp,media=video,encoding-name=H264 ! '
            f'rtph264depay ! h264parse ! avdec_h264 ! '
            f'videoconvert ! video/x-raw,format=BGR ! '
            f'appsink drop=true max-buffers=1 sync=false'
        )

    if codec == "h265":
        return (
            f'rtspsrc location="{rtsp_url}" protocols=tcp latency=200 name=src '
            f'src. ! application/x-rtp,media=video,encoding-name=H265 ! '
            f'rtph265depay ! h265parse ! avdec_h265 ! '
            f'videoconvert ! video/x-raw,format=BGR ! '
            f'appsink drop=true max-buffers=1 sync=false'
        )

    return None


def try_open_capture(cap, warmup_frames=3):
    """
    Check whether VideoCapture is actually readable.
    """
    if not cap or not cap.isOpened():
        return False

    for _ in range(warmup_frames):
        ret, frame = cap.read()
        if ret and frame is not None:
            return True

    return False


def open_rtsp(rtsp, decoder="GSTREAMER"):
    """
    Open RTSP safely.

    Priority:
    1. Normalize RTSP URL
    2. Detect codec using ffprobe
    3. Try matching GStreamer pipeline
    4. Try fallback GStreamer codecs
    5. Try OpenCV FFmpeg fallback
    """

    rtsp = normalize_rtsp_url(rtsp)

    if decoder == "GSTREAMER":
        detected_codec = detect_rtsp_codec(rtsp)

        codec_try_order = []

        if detected_codec:
            codec_try_order.append(detected_codec)

        for codec in ("h264", "h265"):
            if codec not in codec_try_order:
                codec_try_order.append(codec)

        for codec in codec_try_order:
            pipeline = build_gst_pipeline(rtsp, codec)

            if not pipeline:
                continue

            print(f"[RTSP] Trying GStreamer codec={codec}")
            print("GST PIPELINE:", pipeline)

            cap = cv2.VideoCapture(pipeline, cv2.CAP_GSTREAMER)

            if try_open_capture(cap):
                print(f"[RTSP] GStreamer opened successfully using {codec}")
                return cap

            try:
                cap.release()
            except Exception:
                pass

            print(f"[RTSP] GStreamer failed using {codec}")

    print("[RTSP] Trying FFmpeg/OpenCV fallback")
    cap = cv2.VideoCapture(rtsp, cv2.CAP_FFMPEG)

    if cap.isOpened():
        print("[RTSP] FFmpeg/OpenCV opened successfully")
    else:
        print("[RTSP] FFmpeg/OpenCV failed")

    return cap