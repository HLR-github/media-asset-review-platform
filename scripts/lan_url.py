#!/usr/bin/env python3
"""Print the URL other devices on the same LAN can use to open this app."""
from __future__ import annotations

import os
import socket


def default_ip() -> str:
    """Return the address the OS would use for an internet route (no packet is sent)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return str(sock.getsockname()[0])
    finally:
        sock.close()


def main() -> None:
    ip = os.getenv("LAN_IP") or default_ip()
    print(f"本机局域网地址: {ip}")
    print(f"另一台设备访问: http://{ip}:8080")
    print("要求: .env 中 WEB_BIND_ADDRESS=0.0.0.0，已执行 `docker compose up -d web`，")
    print("      并且两台设备在同一网段且校园网没有开启客户端隔离。")


if __name__ == "__main__":
    main()
