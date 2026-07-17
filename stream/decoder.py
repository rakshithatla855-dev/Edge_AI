import subprocess
import shutil


def command_exists(cmd):
    """
    Check if command exists in PATH.
    """
    return shutil.which(cmd) is not None


def detect_decoder():
    """
    Detect best available decoder backend.

    Priority:
    1. NVIDIA (Jetson / GPU systems)
    2. GStreamer
    3. FFmpeg
    """

    # ----------------------------
    # NVIDIA
    # ----------------------------
    if command_exists("nvidia-smi"):
        try:
            subprocess.check_output(
                ["nvidia-smi"],
                stderr=subprocess.DEVNULL,
                timeout=2
            )
            print("[DECODER] NVIDIA detected")
            return "NVDEC"
        except Exception:
            pass

    # ----------------------------
    # GStreamer
    # ----------------------------
    if command_exists("gst-inspect-1.0"):
        gst_plugins = [
            "v4l2h264dec",
            "avdec_h264",
            "avdec_h265",
        ]

        for plugin in gst_plugins:
            try:
                subprocess.check_output(
                    ["gst-inspect-1.0", plugin],
                    stderr=subprocess.DEVNULL,
                    timeout=2
                )

                print(f"[DECODER] GStreamer detected ({plugin})")
                return "GSTREAMER"

            except Exception:
                pass

    # ----------------------------
    # FFmpeg
    # ----------------------------
    if command_exists("ffmpeg"):
        print("[DECODER] FFmpeg fallback")
        return "FFMPEG"

    print("[DECODER] No hardware decoder detected")
    return "FFMPEG"