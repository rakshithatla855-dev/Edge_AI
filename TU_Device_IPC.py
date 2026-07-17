import socket
import json
import os

IPC_SOCKET_PATH = "/tmp/tu_device_ipc.sock"

DEVICE_CURRENT_VERSION = "2.9.0"


def ipc_server():
    if os.path.exists(IPC_SOCKET_PATH):
        os.remove(IPC_SOCKET_PATH)

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(IPC_SOCKET_PATH)
    server.listen(1)

    print(f"[TU Device] IPC server started at {IPC_SOCKET_PATH}")

    while True:
        conn, _ = server.accept()
        try:
            data = conn.recv(1024).decode("utf-8")
            if not data:
                continue

            request = json.loads(data)
            action = request.get("action")

            if action == "get_device_version":
                response = {
                    "device_version": DEVICE_CURRENT_VERSION
                }

            else:
                response = {
                    "error": "Unknown action"
                }

            conn.send(json.dumps(response).encode("utf-8"))

        except Exception as e:
            print(f"[ERROR] IPC server exception: {e}")

        finally:
            conn.close()

        print(f"[TU Device] Received request: {request}, sent response: {response}")


if __name__ == "__main__":
    ipc_server()
