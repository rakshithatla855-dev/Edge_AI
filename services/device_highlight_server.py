#!/usr/bin/env python3
"""
Device Highlight HTTP Server - PRODUCTION VERSION
Multi-threaded with connection limits and optimized streaming

KEY FIXES:
1. ThreadingHTTPServer for concurrent requests
2. Reduced chunk size (64KB) for faster TTFB
3. Connection pooling to prevent device overload
4. Separate ports for video (8090) and heartbeat (avoid interference)
5. Proper error handling and logging
"""
import logging
import os
import re
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, unquote
import json
import asyncio
from datetime import datetime, timedelta
import threading
from threading import Semaphore
from config.paths import CROWD_JSON

logger = logging.getLogger('ThirdUmpire.DeviceHighlightServer')

# === PRODUCTION CONFIGURATION ===
MAX_CONCURRENT_STREAMS = 5  # Limit simultaneous video streams
CHUNK_SIZE = 64 * 1024  # 64KB chunks (faster TTFB, less blocking)
SOCKET_TIMEOUT = 30  # Socket timeout in seconds

# Global semaphore to limit concurrent video streams
stream_semaphore = Semaphore(MAX_CONCURRENT_STREAMS)


class HighlightRequestHandler(BaseHTTPRequestHandler):
    """Thread-safe request handler with optimized video streaming"""
    
    # Reduce logging verbosity
    def log_message(self, format, *args):
        logger.info("%s - \"%s\"" % (self.address_string(), format % args))
    
    def do_GET(self):
        parsed = urlparse(self.path)

        if parsed.path in ['/api/highlights', '/api/v1/device-highlights']:
            self.send_highlights_list()

        # ✅ SUPPORT ALL TREND ROUTES
        elif parsed.path in ['/api/trend', '/api/v1/trend', '/api/v1/device-trend']:
            self.send_trend_data()

        elif parsed.path.startswith('/videos/'):
            filename = parsed.path[8:]
            self.send_video_file(filename)

        elif parsed.path == '/health':
            self.send_health_check()

        else:
            self.send_error(404)

    
    def send_health_check(self):
        """Quick health check endpoint (doesn't use semaphore)"""
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        response = json.dumps({'status': 'ok', 'timestamp': datetime.now().isoformat()})
        self.send_header('Content-Length', len(response))
        self.end_headers()
        self.wfile.write(response.encode())
    
    def send_highlights_list(self):
        """
        Scan highlights directory recursively and return JSON list.
        This will list ALL mp4 files inside any subfolder (cam_X, date folders, etc.)
        """
        try:
            highlights = []
            highlights_dir = Path(self.server.highlights_dir)

            if not highlights_dir.exists():
                self.send_json_response({'highlights': []})
                return

            # Recursively scan for all mp4 files
            for video_file in sorted(highlights_dir.rglob("*.mp4"), reverse=True):
                if not video_file.is_file():
                    continue

                # Build relative path for the URL
                rel_path = video_file.relative_to(highlights_dir).as_posix()

                # Use file modified time as start_time
                stat = video_file.stat()
                mtime_dt = datetime.fromtimestamp(stat.st_mtime)

                highlights.append({
                    "filename": video_file.name,
                    "file_path": rel_path,
                    "start_time": mtime_dt.isoformat(timespec="seconds"),
                    "filesize_bytes": stat.st_size
                })

            # Sort newest first by start_time
            highlights.sort(key=lambda x: x["start_time"], reverse=True)

            # Limit to max_videos
            highlights = highlights[:self.server.max_videos]

            self.send_json_response({"highlights": highlights})

        except Exception as e:
            logger.error(f"Error listing highlights: {e}", exc_info=True)
            self.send_error(500)
    def send_trend_data(self):
        """
        Returns last 30 days trend from CROWD_JSON.
        Trend = daily peak crowd_count.
        """
        try:
            crowd_path = Path(CROWD_JSON)

            if not crowd_path.exists():
                self.send_json_response({"trend": []})
                return

            with open(crowd_path, "r") as f:
                data = json.load(f)

            # Aggregate daily peak
            daily_peak = {}
            for hour_key, hour_data in data.items():
                # hour_key = "YYYY-MM-DD HH:MM"
                date_str = hour_key.split(" ")[0]

                # Extract total count
                total = 0
                if isinstance(hour_data, dict):
                    if "peak" in hour_data and isinstance(hour_data["peak"], dict):
                        total = hour_data["peak"].get("Total", 0)
                    elif "Total" in hour_data:
                        total = hour_data.get("Total", 0)
                    elif "live" in hour_data and isinstance(hour_data["live"], list):
                        total = max((e.get("total", 0) for e in hour_data["live"]), default=0)

                if date_str not in daily_peak or total > daily_peak[date_str]:
                    daily_peak[date_str] = total

            # Build last 30 days list
            today = datetime.now().date()
            trend = []

            for i in range(30):
                d = today - timedelta(days=i)
                d_str = d.strftime("%Y-%m-%d")
                trend.append({
                    "date": d_str,
                    "peak": daily_peak.get(d_str, 0),
                    "value": daily_peak.get(d_str, 0)
                })

            trend.sort(key=lambda x: x["date"])  # oldest first

            self.send_json_response({"trend": trend})

        except Exception as e:
            logger.error(f"Error reading trend: {e}", exc_info=True)
            self.send_error(500)

    
    def send_json_response(self, data):
        """Send JSON response"""
        response = json.dumps(data)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', len(response))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(response.encode())
    
    def send_video_file(self, filename):
        """
        Stream video file with Range support and connection pooling.
        Uses semaphore to limit concurrent streams.
        """
        # Acquire semaphore - block if too many concurrent streams
        acquired = stream_semaphore.acquire(blocking=True, timeout=5)
        if not acquired:
            logger.warning(f"Too many concurrent streams, rejecting request for {filename}")
            self.send_error(503, "Server busy - too many concurrent streams")
            return
        
        try:
            self._stream_video_file(filename)
        finally:
            stream_semaphore.release()
    
    def _stream_video_file(self, filename):
        """Internal method to stream video (called after acquiring semaphore)"""
        try:
            highlights_dir = Path(self.server.highlights_dir)
            video_path = None

            # Accept nested relative paths (camera_X/YYYY-MM-DD/file.mp4) or bare filename
            rel = unquote(filename.lstrip('/'))
            if rel.startswith('/') or '\\' in rel or '..' in rel:
                logger.error(f"Forbidden video path: {rel}")
                self.send_error(403)
                return

            # Try direct resolve under highlights_dir first
            try:
                candidate = (highlights_dir / rel).resolve()
                root = highlights_dir.resolve()
                if candidate.is_file() and str(candidate).startswith(str(root)):
                    video_path = candidate
            except Exception:
                video_path = None
            
            # Back-compat: if client sent only basename, search nested structure
            if video_path is None and '/' not in rel:
                for camera_dir in highlights_dir.glob('camera_*'):
                    for date_dir in camera_dir.glob('????-??-??'):
                        potential_path = date_dir / rel
                        if potential_path.exists():
                            video_path = potential_path
                            break
                    if video_path:
                        break
            
            if not video_path or not video_path.exists():
                logger.error(f"Video not found: {rel}")
                self.send_error(404)
                return
            
            file_size = video_path.stat().st_size
            range_header = self.headers.get('Range')
            
            if range_header:
                # Handle Range request (for seeking)
                match = re.match(r'bytes=(\d+)-(\d*)', range_header)
                if match:
                    start = int(match.group(1))
                    end = int(match.group(2)) if match.group(2) else file_size - 1
                    end = min(end, file_size - 1)
                    length = end - start + 1
                    
                    self.send_response(206)
                    self.send_header('Content-Type', 'video/mp4')
                    self.send_header('Content-Length', length)
                    self.send_header('Content-Range', f'bytes {start}-{end}/{file_size}')
                    self.send_header('Accept-Ranges', 'bytes')
                    self.send_header('Cache-Control', 'public, max-age=3600')
                    self.end_headers()
                    
                    # Stream the requested range
                    with open(video_path, 'rb') as f:
                        f.seek(start)
                        remaining = length
                        while remaining > 0:
                            chunk_size = min(CHUNK_SIZE, remaining)
                            chunk = f.read(chunk_size)
                            if not chunk:
                                break
                            try:
                                self.wfile.write(chunk)
                                remaining -= len(chunk)
                            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                                logger.debug(f"Client disconnected (range) while streaming {filename}")
                                break
                else:
                    self.send_error(400, "Invalid Range header")
            else:
                # Full file request
                self.send_response(200)
                self.send_header('Content-Type', 'video/mp4')
                self.send_header('Content-Length', file_size)
                self.send_header('Accept-Ranges', 'bytes')
                self.send_header('Cache-Control', 'public, max-age=3600')
                self.end_headers()

                # Stream with optimized chunk size
                with open(video_path, 'rb') as f:
                    while True:
                        chunk = f.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                            logger.debug(f"Client disconnected while streaming {filename}")
                            break

        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Client disconnected - this is normal, don't log as error
            logger.debug(f"Client disconnected while streaming {filename}")
            return
        except Exception as e:
            logger.error(f"Error serving video: {e}", exc_info=True)
            try:
                self.send_error(500)
            except (BrokenPipeError, ConnectionResetError):
                # Socket already closed, can't send error
                pass


class OptimizedThreadingHTTPServer(ThreadingHTTPServer):
    """
    Threading HTTP server with optimizations:
    - Daemon threads (don't prevent shutdown)
    - Socket timeout configuration
    - Request queue size limit
    """
    daemon_threads = True
    request_queue_size = 10  # Limit pending connections
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.socket.settimeout(SOCKET_TIMEOUT)


class DeviceHighlightServer:
    """
    Production device highlight server with multi-threading and connection limits.
    """
    def __init__(self, config_manager):
        self.config = config_manager
        self.port = self.config.get('services.device_video_server.port', 8090)
        self.max_videos = self.config.get('services.device_video_server.max_videos', 50)
        
        # Get highlights directory from config/paths.py
        from config.paths import HL_DIR
        self.highlights_dir = str(HL_DIR)
        
        logger.info(f"Device Highlight Server initialized:")
        logger.info(f"  Port: {self.port}")
        logger.info(f"  Highlights dir: {self.highlights_dir}")
        logger.info(f"  Max videos: {self.max_videos}")
        logger.info(f"  Max concurrent streams: {MAX_CONCURRENT_STREAMS}")
        logger.info(f"  Chunk size: {CHUNK_SIZE / 1024:.0f}KB")
        
        # Use ThreadingHTTPServer instead of HTTPServer
        self.server = OptimizedThreadingHTTPServer(
            ('0.0.0.0', self.port), 
            HighlightRequestHandler
        )
        self.server.highlights_dir = self.highlights_dir
        self.server.max_videos = self.max_videos
    
    async def start(self):
        """Start HTTP server in background thread"""
        def run_server():
            logger.info(f"Starting MULTI-THREADED Device Highlight HTTP server on 0.0.0.0:{self.port}")
            logger.info(f"Serving from: {self.highlights_dir}")
            self.server.serve_forever()
        
        thread = threading.Thread(target=run_server, daemon=True, name="HighlightServer")
        thread.start()
        
        logger.info("Device Highlight Server started successfully")
        
        # Block forever
        stop_event = asyncio.Event()
        await stop_event.wait()