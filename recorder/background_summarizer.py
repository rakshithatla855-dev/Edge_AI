# recorder/background_summarizer.py

import os
import threading
import queue
import time
import subprocess
from datetime import datetime

# Use your existing modules
from recorder.fast_merge import merge_clips, is_playable
from recorder.auto_repair import repair_video
from summarizer.summarizer import run_video_summarization


def get_video_duration(video_path):
    """Get video duration in seconds"""
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                video_path
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10
        )
        return float(result.stdout.strip())
    except:
        return 0.0


class BackgroundSummarizer:
    """
    Background worker that merges and summarizes window clips
    without blocking the main recording loop.
    """
    
    def __init__(self, video_dir, highlight_dir):
        self.video_dir = video_dir
        self.highlight_dir = highlight_dir
        self.task_queue = queue.Queue()
        self.worker_thread = None
        self.running = False
        self.current_task = None
        
    def start(self):
        """Start background worker thread"""
        self.running = True
        self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self.worker_thread.start()
        print("[SUMMARIZER] Background worker started")
        
    def stop(self):
        """Stop background worker"""
        self.running = False
        if self.worker_thread and self.worker_thread.is_alive():
            self.worker_thread.join(timeout=10)
        print("[SUMMARIZER] Background worker stopped")
    
    def submit_window(self, camera_name, w_start, w_end, clip_files):
        """
        Submit a completed window for processing.
        """
        task = {
            "camera_name": camera_name,
            "w_start": w_start,
            "w_end": w_end,
            "clip_files": clip_files.copy(),
            "submitted_at": datetime.now()
        }
        self.task_queue.put(task)
        print(f"[SUMMARIZER] Window {w_start.strftime('%H:%M')}->{w_end.strftime('%H:%M')} queued ({len(clip_files)} clips)")
    
    def get_queue_size(self):
        """Get number of pending tasks"""
        return self.task_queue.qsize()
    
    def is_processing(self):
        """Check if currently processing a task"""
        return self.current_task is not None
    
    def _worker_loop(self):
        """Background worker loop"""
        while self.running:
            try:
                try:
                    task = self.task_queue.get(timeout=1)
                except queue.Empty:
                    continue
                
                self.current_task = task
                self._process_window(task)
                self.current_task = None
                self.task_queue.task_done()
                
            except Exception as e:
                print(f"[SUMMARIZER] Worker error: {e}")
                self.current_task = None
    
    def _process_window(self, task):
        """Process a single window task"""
        camera_name = task["camera_name"]
        w_start = task["w_start"]
        w_end = task["w_end"]
        clip_files = task["clip_files"]
        
        print(f"\n{'=' * 60}")
        print(f"[SUMMARIZER] Processing window {w_start.strftime('%H:%M')} -> {w_end.strftime('%H:%M')}")
        print(f"[SUMMARIZER] Clips: {len(clip_files)}")
        print(f"{'=' * 60}")
        
        if not clip_files:
            print("[SUMMARIZER] No clips to process")
            return
        
        # Filter existing files
        existing_clips = [f for f in clip_files if os.path.exists(f)]
        if not existing_clips:
            print("[SUMMARIZER] All clips missing")
            return
        
        # Sort by filename (chronological)
        existing_clips = sorted(existing_clips, key=lambda p: os.path.basename(p))
        
        # Print clip info
        total_duration = 0
        for clip in existing_clips:
            dur = get_video_duration(clip)
            total_duration += dur
            print(f"  - {os.path.basename(clip)} ({dur:.0f}s)")
        print(f"[SUMMARIZER] Total duration: {total_duration:.0f}s")
        
        # Step 1: Repair unplayable clips (using your existing function)
        prepared = []
        repaired_files = []
        
        for clip in existing_clips:
            if is_playable(clip):
                prepared.append(clip)
            else:
                print(f"[SUMMARIZER] Repairing: {os.path.basename(clip)}")
                fixed = repair_video(clip)
                if fixed and os.path.exists(fixed):
                    prepared.append(fixed)
                    repaired_files.append(fixed)
                else:
                    prepared.append(clip)  # Try original anyway
        
        if not prepared:
            print("[SUMMARIZER] No valid clips after repair")
            return
        
        # Step 2: Merge if multiple clips (using your existing function)
        merged_file = None
        if len(prepared) > 1:
            merged_out = os.path.join(
                self.video_dir,
                f"{camera_name}_{w_start.strftime('%Y-%m-%d_%H-%M')}_merged.mp4"
            )
            merged_file = merge_clips(prepared, merged_out)
            if merged_file and os.path.exists(merged_file) and merged_file != prepared[0]:
                input_for_summary = merged_file
            else:
                print("[SUMMARIZER] Merge failed, using first clip")
                input_for_summary = prepared[0]
                merged_file = None
        else:
            input_for_summary = prepared[0]
        
        # Step 3: Create summary
        date_folder = w_start.strftime("%Y-%m-%d")
        summary_dir = os.path.join(self.highlight_dir, camera_name, date_folder)
        os.makedirs(summary_dir, exist_ok=True)
        
        summary_path = os.path.join(
            summary_dir,
            f"{camera_name}_{w_start.strftime('%H-%M')}_{w_end.strftime('%H-%M')}_summary.mp4"
        )
        
        print(f"[SUMMARIZER] Creating summary -> {summary_path}")
        
        try:
            run_video_summarization(input_for_summary, summary_path)
            
            # Step 4: Cleanup ONLY after success
            if os.path.exists(summary_path) and os.path.getsize(summary_path) > 0:
                print(f"[SUMMARIZER] [OK] Summary created!")
                
                # Delete original clips
                for clip in existing_clips:
                    try:
                        if os.path.exists(clip):
                            os.remove(clip)
                            print(f"[SUMMARIZER] Deleted: {os.path.basename(clip)}")
                    except Exception as e:
                        print(f"[SUMMARIZER] Delete error: {e}")
                
                # Delete repaired files
                for rep in repaired_files:
                    try:
                        if os.path.exists(rep):
                            os.remove(rep)
                    except:
                        pass
                
                # Delete merged file
                if merged_file and os.path.exists(merged_file):
                    try:
                        os.remove(merged_file)
                    except:
                        pass
                
                print(f"[SUMMARIZER] [OK] Window complete!")
            else:
                print("[SUMMARIZER] [WARN] Summary not created, keeping clips")
                
        except Exception as e:
            print(f"[SUMMARIZER] [ERROR] Error: {e}")
            print("[SUMMARIZER] Keeping all clips for retry")
        
        print(f"{'=' * 60}\n")