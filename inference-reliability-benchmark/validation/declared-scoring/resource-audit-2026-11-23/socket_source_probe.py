"""Minimal Linux socket-source probe; prints facts without changing an engine."""
import json
import os
from pathlib import Path
import platform
import socket

from reliability_harness._linux_scope import _socket_queues


def observe(sock, protocol):
    inode = os.readlink(f"/proc/self/fd/{sock.fileno()}")[8:-1]
    return {"inode": inode, "sampler_socket_bytes": _socket_queues({inode}),
            "proc_row": next(line for line in Path(f"/proc/net/{protocol}").read_text().splitlines()[1:]
                             if line.split()[9] == inode)}


report = {"kernel": platform.release(), "host": platform.node()}
with socket.socket() as server:
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    clients = []
    try:
        clients = [socket.create_connection(server.getsockname()) for _ in range(3)]
        report["tcp_listener"] = {**observe(server, "tcp"), "pending_connections": len(clients)}
    finally:
        for client in clients:
            client.close()
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
    server.bind(("127.0.0.1", 0))
    client.sendto(b"1234567", server.getsockname())
    report["udp"] = observe(server, "udp")
    report["udp"]["received_payload_bytes"] = len(server.recv(1024))
print(json.dumps(report, indent=2))
