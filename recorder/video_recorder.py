# recorder/video_recorder.py

import subprocess
import os
import time
import signal
import threading
from datetime import datetime, time as dt_time


class VideoRecorder:
    """
    FFmpeg recorder using STREAM COPY from RTSP.
    NO encoding = fast, low CPU, normal playback speed.
    """
    
    def __init__(self, out_path, fps_or_rtsp, frame_size=None):
        self.out_path = out_path
        self.rtsp_url = None
        self.fps = None
        self.frame_size = frame_size
        self.running = False
        self.process = None
        self._ffmpeg_pid = None
        self.start_time = None
        self.monitor_thread = None
        self.duration = None
        self.time_window_start = None
        self.time_window_end = None
        self.check_time_window = False
        self.rtsp_ip = None
        self.stopped_by_time_window = False
        
        # ✅ FIX: Ensure output directory exists
        os.makedirs(os.path.dirname(self.out_path), exist_ok=True)
        
        if isinstance(fps_or_rtsp, str) and fps_or_rtsp.startswith("rtsp://"):
            self.rtsp_url = fps_or_rtsp
            self._extract_rtsp_ip()
        elif isinstance(fps_or_rtsp, (int, float)):
            self.fps = fps_or_rtsp
        else:
            self.rtsp_url = fps_or_rtsp
            self._extract_rtsp_ip()
    
    def _extract_rtsp_ip(self):
        if self.rtsp_url:
            try:
                self.rtsp_ip = self.rtsp_url.split("@")[-1].split(":")[0]
            except:
                self.rtsp_ip = None
    
    def set_rtsp(self, rtsp_url):
        self.rtsp_url = rtsp_url
        self._extract_rtsp_ip()
    
    def set_time_window(self, start_time, end_time):
        self.time_window_start = start_time
        self.time_window_end = end_time
        self.check_time_window = True
    
    def _is_within_time_window(self):
        if not self.check_time_window:
            return True
        
        now = datetime.now().time()
        start = datetime.strptime(self.time_window_start, "%H:%M").time()
        
        if self.time_window_end == "24:00":
            end = dt_time(23, 59, 59)
        else:
            end = datetime.strptime(self.time_window_end, "%H:%M").time()
        
        if start <= end:
            return start <= now <= end
        else:
            return now >= start or now <= end
    
    def _wait_for_network_recovery(self):
        if not self.rtsp_ip:
            time.sleep(5)
            return
        
        print(f"[VideoRecorder] Waiting for network recovery ({self.rtsp_ip})...")
        
        max_wait = 60
        waited = 0
        while waited < max_wait:
            if os.system(f"ping -c 1 -W 1 {self.rtsp_ip} > /dev/null 2>&1") == 0:
                print("[VideoRecorder] Network recovered")
                return
            time.sleep(2)
            waited += 2
        
    def start(self, duration=None):
        if not self.rtsp_url:
            print("[VideoRecorder] ERROR: No RTSP URL set!")
            return False
        
        if not isinstance(self.rtsp_url, str):
            print(f"[VideoRecorder] ERROR: RTSP URL must be string")
            return False
        
        if not self._is_within_time_window():
            print("[VideoRecorder] Outside time window")
            return False
        
        # ✅ FIX: Validate output path is writable
        out_dir = os.path.dirname(self.out_path)
        if not os.path.exists(out_dir):
            print(f"[VideoRecorder] Creating directory: {out_dir}")
            os.makedirs(out_dir, exist_ok=True)
        
        if not os.access(out_dir, os.W_OK):
            print(f"[VideoRecorder] ERROR: Cannot write to {out_dir}")
            return False
            
        self.running = True
        self.start_time = time.time()
        self.duration = duration
        self.stopped_by_time_window = False
        
        cmd = [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-loglevel", "warning",  # ✅ Changed from "error" to see issues
            "-rtsp_transport", "tcp",
            "-i", self.rtsp_url,
        ]
        
        if duration:
            cmd.extend(["-t", str(duration)])
        
        cmd.extend([
            "-c:v", "copy",
            "-an",
            "-movflags", "+frag_keyframe+empty_moov+faststart",
            "-f", "mp4",
            self.out_path
        ])
        
        # ✅ FIX: Debug output
        print(f"[VideoRecorder] Starting recording:")
        print(f"  Output: {self.out_path}")
        print(f"  RTSP: {self.rtsp_url[:50]}...")  # Don't print full URL (has password)
        
        try:
            self.process = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,  # ✅ Changed from DEVNULL
                stderr=subprocess.DEVNULL   # Avoid pipe blocking
            )
            self._ffmpeg_pid = self.process.pid
            
            print(f"[VideoRecorder] FFmpeg started (PID: {self._ffmpeg_pid})")
            
            self.monitor_thread = threading.Thread(target=self._monitor_loop, daemon=True)
            self.monitor_thread.start()
            
            return True
            
        except Exception as e:
            print(f"[VideoRecorder] Failed to start: {e}")
            self.running = False
            return False
    
    def _monitor_loop(self):
        last_size = 0
        stall_count = 0
        check_count = 0
        
        while self.running and self.process and self.process.poll() is None:
            if self.check_time_window and not self._is_within_time_window():
                self.stopped_by_time_window = True
                try:
                    self.process.send_signal(signal.SIGINT)
                except:
                    pass
                break
            
            try:
                if os.path.exists(self.out_path):
                    current_size = os.path.getsize(self.out_path)
                    
                    # ✅ FIX: Debug file growth every 10 seconds
                    if check_count % 10 == 0:
                        size_mb = current_size / (1024 * 1024)
                        print(f"[VideoRecorder] File size: {size_mb:.2f} MB")
                    
                    if current_size > last_size:
                        stall_count = 0
                        last_size = current_size
                    else:
                        stall_count += 1
                        if stall_count >= 15:
                            print(f"[VideoRecorder] ⚠ File stalled for 15s - stopping FFmpeg")
                            self.running = False
                            self._kill_ffmpeg()
                            break
                else:
                    # ✅ FIX: Warn if file not created
                    if check_count % 5 == 0:
                        print(f"[VideoRecorder] ⚠ File not yet created: {self.out_path}")
            except Exception as e:
                print(f"[VideoRecorder] Monitor error: {e}")
            
            time.sleep(1)
            check_count += 1
    
    def _kill_ffmpeg(self):
        if self._ffmpeg_pid:
            try:
                os.kill(self._ffmpeg_pid, signal.SIGTERM)
                time.sleep(0.5)
                os.kill(self._ffmpeg_pid, signal.SIGKILL)
            except:
                pass
            self._ffmpeg_pid = None
    
    def push(self, frame):
        """Compatibility - not needed for FFmpeg recording"""
        pass
    
    def get_recording_status(self):
        if not self.start_time:
            return {"recording": False, "duration": 0, "valid": False, "file_size": 0}
        
        duration = int(time.time() - self.start_time)
        valid = duration >= 30
        
        return {
            "recording": self.is_recording(),
            "duration": duration,
            "stopped_by_time_window": self.stopped_by_time_window,
            "valid": valid,
            "file_exists": os.path.exists(self.out_path),
            "file_size": os.path.getsize(self.out_path) if os.path.exists(self.out_path) else 0
        }
            
    def stop(self):
        self.running = False
        
        if self.process:
            try:
                self.process.send_signal(signal.SIGINT)
            except:
                pass
        
        if self.monitor_thread and self.monitor_thread.is_alive():
            self.monitor_thread.join(timeout=5)
        
        if self.process:
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._kill_ffmpeg()
                try:
                    self.process.kill()
                except:
                    pass
        
        status = self.get_recording_status()
        
        # ✅ FIX: Debug output
        print(f"[VideoRecorder] Recording stopped:")
        print(f"  File exists: {status['file_exists']}")
        print(f"  File size: {status['file_size'] / (1024*1024):.2f} MB")
        print(f"  Duration: {status['duration']}s")
        print(f"  Valid: {status['valid']}")
        
        #if ffmpeg_stderr and len(ffmpeg_stderr) > 0:
        #    print(f"[VideoRecorder] FFmpeg stderr:\n{ffmpeg_stderr}")
        
        if self.duration and status["duration"] < (self.duration - 5):
            self._wait_for_network_recovery()
            return False
        
        self._ffmpeg_pid = None
        return status["valid"]
    
    def get_queue_size(self):
        return 0
        
    def is_recording(self):
        return self.running and self.process is not None and self.process.poll() is None