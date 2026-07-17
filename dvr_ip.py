import socket
import ipaddress
import subprocess
from concurrent.futures import ThreadPoolExecutor

RTSP_PORT = 554
TIMEOUT = 0.5

def get_local_network():
    result = subprocess.check_output("ip route | grep default", shell=True).decode()
    ip = result.split("src")[1].split()[0]
    return ".".join(ip.split(".")[:3]) + ".0/24"

def check_rtsp(ip):
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(TIMEOUT)
        if sock.connect_ex((str(ip), RTSP_PORT)) == 0:
            print(f"[FOUND DVR RTSP] → {ip}")
        sock.close()
    except:
        pass

def scan():
    network = get_local_network()
    print(f"Scanning {network} for RTSP devices...\n")

    net = ipaddress.ip_network(network)
    with ThreadPoolExecutor(max_workers=100) as executor:
        executor.map(check_rtsp, net.hosts())

if __name__ == "__main__":
    scan()
