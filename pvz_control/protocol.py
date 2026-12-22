"""Public Linux transport. Private worker messages never cross this boundary."""
import hashlib
import json
import os
import struct

VERSION = "pvz-control.v1"
MAX_BYTES = 2 * 1024 * 1024


def default_socket():
    return os.getenv("PVZ_SOCKET", f"/tmp/pvz-{os.getuid()}/control.sock")


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False,
                      separators=(',', ':')).encode('utf8')


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def read_exact(sock, size):
    buf = bytearray()
    while len(buf) < size:
        part = sock.recv(size - len(buf))
        if not part:
            raise EOFError("connection closed mid-frame")
        buf.extend(part)
    return bytes(buf)


def receive(sock):
    size, = struct.unpack("<I", read_exact(sock, 4))
    if not 0 < size <= MAX_BYTES:
        raise ValueError("invalid frame size")
    obj = json.loads(read_exact(sock, size))
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    return obj


def send(sock, message):
    data = encode(message)
    if len(data) > MAX_BYTES:
        raise ValueError("oversized message")
    sock.sendall(struct.pack("<I", len(data)) + data)


def snapshot_hash(row):
    return digest({k: v for k, v in row.items() if k not in ("event", "n")})
