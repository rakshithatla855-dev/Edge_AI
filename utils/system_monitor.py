import psutil
import time
import json
import os
from datetime import datetime

# ============================================================
# GLOBAL BUFFERS (for 1-hour aggregation)
# ============================================================

cpu_list = []
ram_list = []
temp_list = []

start_time = time.time()

LOG_FILE = "system_stats.json"


# ============================================================
# HEALTH FUNCTION (USED BY MAIN LOOP)
# DO NOT BREAK THIS
# ============================================================

def health():
    cpu = psutil.cpu_percent(interval=None)
    ram = psutil.virtual_memory().percent

    temp = 0.0
    try:
        temps = psutil.sensors_temperatures()
        if temps:
            temp = list(temps.values())[0][0].current
    except Exception:
        pass

    return {
        "cpu": cpu,
        "ram": ram,
        "temp": temp
    }


# ============================================================
# STORE STATS (CALLED EVERY 30 SEC FROM MAIN)
# ============================================================

def store_stats(stats):
    global cpu_list, ram_list, temp_list, start_time

    cpu_list.append(stats["cpu"])
    ram_list.append(stats["ram"])
    temp_list.append(stats["temp"])

    # Check if 1 hour completed
    if time.time() - start_time >= 3600:
        log_stats()

        # Reset buffers
        cpu_list.clear()
        ram_list.clear()
        temp_list.clear()

        start_time = time.time()


# ============================================================
# LOG STATS TO JSON (HOURLY)
# ============================================================

def log_stats():
    if not cpu_list:
        return

    data = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cpu": {
            "max": round(max(cpu_list), 2),
            "avg": round(sum(cpu_list) / len(cpu_list), 2)
        },
        "ram": {
            "max": round(max(ram_list), 2),
            "avg": round(sum(ram_list) / len(ram_list), 2)
        },
        "temp": {
            "max": round(max(temp_list), 2),
            "avg": round(sum(temp_list) / len(temp_list), 2)
        }
    }

    try:
        # Load existing data safely
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 0:
            try:
                with open(LOG_FILE, "r") as f:
                    existing = json.load(f)
            except (json.JSONDecodeError, ValueError):
                # Backup corrupted file
                backup = LOG_FILE + ".backup"
                try:
                    os.rename(LOG_FILE, backup)
                    print(f"[SYSTEM] ⚠ Corrupted JSON backed up → {backup}")
                except Exception:
                    pass
                existing = []
        else:
            existing = []

        # Append new data
        existing.append(data)

        # Write back
        with open(LOG_FILE, "w") as f:
            json.dump(existing, f, indent=4)

        print("[SYSTEM] ✅ Hourly system stats logged")

    except Exception as e:
        print(f"[SYSTEM] ❌ Logging failed: {e}")
