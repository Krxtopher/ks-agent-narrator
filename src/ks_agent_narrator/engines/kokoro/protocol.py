"""The wire format shared by Kokoro's daemon and its client (see daemon.py)."""

from __future__ import annotations

import socket

PROTOCOL = 1
END = 0
ERROR = 0xFFFFFFFF


def read_line(conn: socket.socket, limit: int = 1 << 20) -> bytes:
    data = b""
    while b"\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            break
        data += chunk
        if len(data) > limit:
            raise ValueError("request too large")
    return data.split(b"\n", 1)[0]
