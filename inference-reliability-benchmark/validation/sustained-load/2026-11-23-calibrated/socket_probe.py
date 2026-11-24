"""Check protocol-specific queue units on the installed Linux build."""
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import socket

from reliability_harness._linux_scope import _socket_queues


def inode(sock):
    return os.readlink(f"/proc/self/fd/{sock.fileno()}")[8:-1]


report = {"kernel": platform.release(), "harness": metadata.version("inference-reliability-harness")}
clients = []
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    try:
        for _ in range(3):
            clients.append(socket.create_connection(listener.getsockname()))
        rows = _socket_queues({inode(listener)})
        assert len(rows) == 1 and rows[0]["units"] == "connections" and rows[0]["rx"] == 3
        assert sum(row["tx"] + row["rx"] for row in rows if row["units"] == "data_bytes") == 0
        report["tcp_listener"] = {"payload_bytes": 0, "pending_connections": 3, "raw": rows}
    finally:
        for client in clients:
            client.close()
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
    receiver.bind(("127.0.0.1", 0))
    sender.sendto(b"1234567", receiver.getsockname())
    rows = _socket_queues({inode(receiver)})
    assert len(rows) == 1 and rows[0]["units"] == "memory_bytes" and rows[0]["rx"] > 7
    assert len(receiver.recv(100)) == 7
    report["udp"] = {"payload_bytes": 7, "raw": rows}
Path(__file__).with_suffix(".json").write_text(json.dumps(report, indent=2))
print(json.dumps(report))
