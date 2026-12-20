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


def observation(row, *, zombie_types=None, preview_only_types=None):
    """Whitelisted tactical fields. Never project RNG state or the wave table."""
    return {
        'wave': row['wave'], 'sun': row['sun'], 'refresh': row['refresh'],
        # The chooser roster belongs to the session, not the currently live zombies.
        'zombie_types': None if zombie_types is None else list(zombie_types),
        'preview_only_types': None if preview_only_types is None else list(preview_only_types),
        'cards': [{'slot': i, 'type': c[0], 'imitator': c[1], 'usable': bool(c[4]),
                   'cooldown': 0 if c[4] else max(1, c[3]-c[2]+1)}
                  for i, c in enumerate(row['cards'], 1)],
        'plants': [{'id': p[0], 'row': p[1], 'col': p[2], 'type': p[3], 'hp': p[4],
                    'shoot_countdown': p[7], 'crushed': bool(p[9])} for p in row['plants']],
        'zombies': [{'id': z[0], 'lane': z[1], 'type': z[2], 'hp': z[6],
                     'x': struct.unpack('<f', struct.pack('<I',z[3]))[0],
                     'state': z[9], 'hammering': z[9] == 70, 'freeze': z[11]}
                    for z in row['zombies']]
    }
