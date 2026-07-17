import os
import time
import struct
from multiprocessing import shared_memory

APP_VERSION = "1.0.0"

SHM_NAME = "tu_app_status"

STATUS_FORMAT = "32s32sid"
SHM_SIZE = struct.calcsize(STATUS_FORMAT)

_shm = None


def publish_status(status="READY"):

    global _shm

    try:
        _shm = shared_memory.SharedMemory(name=SHM_NAME)
    except FileNotFoundError:
        _shm = shared_memory.SharedMemory(
            name=SHM_NAME,
            create=True,
            size=SHM_SIZE
        )

    version_bytes = APP_VERSION.encode()[:32].ljust(32, b"\0")
    status_bytes  = status.encode()[:32].ljust(32, b"\0")

    pid = os.getpid()
    heartbeat = time.time()

    data = struct.pack(
        STATUS_FORMAT,
        version_bytes,
        status_bytes,
        pid,
        heartbeat
    )

    _shm.buf[:SHM_SIZE] = data
    
    print(f"[IPC] Version={APP_VERSION}, Status={status}, PID={pid}")

def tu_ipc():
    publish_status("READY")
