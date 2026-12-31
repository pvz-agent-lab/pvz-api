"""Validate RF01 independently. Only consume private same-run files, never dereference addresses."""

import struct
from functools import lru_cache

RF = struct.Struct("<4s112I")
# fmt: off
COUNTS = (
    1, 1, 1, 1, 3, 4, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 3, 1,
    1, 1, 1, 3, 1, 1, 1, 1, 2, 1, 11, 1, 2, 2, 2, 1, 1, 2, 1, 2,
    1, 2, 2, 2, 2, 2, 2, 13, 5, 1, 2, 1, 1, 2, 1, 1, 1, 2, 1, 2,
    8, 2, 2, 6, 6, 6, 2, 2, 1, 1, 3, 2, 1, 1, 1, 2, 1, 1, 1, 2,
    5, 1, 2, 1, 1, 2, 2, 1, 1, 1, 1, 1, 2, 1, 1, 1, 1, 2, 1, 1,
    1, 11, 2, 3, 1, 1,
)
# fmt: on
WIDTHS = (348, 332, 148, 216, 72, 236, 44, 176, 160, 160, 236, 780)


def need(condition, label):
    if not condition:
        raise ValueError(label)


def word(b, at):
    return struct.unpack_from("<I", b, at)[0]


@lru_cache(maxsize=128)
def definitions(roots, systems, emitters):
    lengths = [4, 4, 108, max(1, systems) * 44, max(1, emitters) * 176, 848] + [n * 356 for n in COUNTS]
    end = 0
    for base, length in sorted(zip(roots, lengths, strict=True)):
        need(base and not base % 4 and end <= base and base + length <= 2**32, "arena")
        end = base + length
    return {roots[6 + t] + 356 * k: (t, k) for t, n in enumerate(COUNTS) for k in range(n)}


def split(blob):
    pos = 2650 + 9 * word(blob, 8)
    need(
        blob[:4] == b"PVZ1"
        and blob[pos - 24 : pos - 20] == b"FX01"
        and len(blob) == pos + RF.size + word(blob, 4),
        "RF01 framing",
    )
    magic, *roots = RF.unpack_from(blob, pos)
    need(magic == b"RF01", "RF01 magic")
    return tuple(roots), blob[:pos] + blob[pos + RF.size :]


def typed(roots, b):
    """Offsets refer to the original native stream in its FX01 envelope."""
    app, board, holder, systems, emitters, table = roots[:6]
    need(
        all(struct.unpack_from("<II", b, len(b) - pos) == (app, board) for pos in (2052, 1124)),
        "board witnesses",
    )
    pos = len(b) - word(b, 4)
    need(word(b, pos) == 0x564C, "board size")
    pos += 4 + 0x564C
    pools = []
    for k, w in enumerate(WIDTHS):
        head, n, used, size = struct.unpack_from("<4I", b, pos)
        pos += 16
        need(n <= 65535 and size == w * n and pos + size <= len(b) - 2056, "pool bounds")
        ids = [word(b, pos + (i + 1) * w - (8 if k == 3 else 4)) for i in range(n)]
        live = {v: pos + i * w for i, v in enumerate(ids) if v >> 16}
        need(
            len(live) == used == sum(bool(v >> 16) for v in ids)
            and all((v & 65535) == i for i, v in enumerate(ids) if v >> 16),
            "occupied ID",
        )
        free = {i for i, v in enumerate(ids) if not v >> 16}
        while head != n:
            need(head in free, "free chain")
            free.remove(head)
            head = ids[head]
        need(not free, "unreachable")
        pools.append((pos, ids, live))
        pos += size
    sy, em, pt = pools[6:9]
    lookup = definitions(roots, len(sy[1]), len(em[1]))
    labels = {}
    for k, (start, ids, _) in enumerate(pools[:9]):
        for i, ident in enumerate(ids):
            at = start + i * WIDTHS[k]
            if k < 6:
                need(struct.unpack_from("<II", b, at) == (app, board), "entity owner")
                labels[at], labels[at + 4] = ("app",), ("board",)
            elif k == 6:
                t = word(b, at)
                need(t < 106 and word(b, at + 4) == table + 8 * t, "system definition")
                need(word(b, at + 8) == holder and word(b, at + 24) == holder + 104, "system holder")
                labels[at + 4] = ("system.definition", t)
                labels[at + 8], labels[at + 24] = ("holder",), ("allocator", 7)
            elif k == 7:
                need(word(b, at) in lookup, "emitter definition")
                labels[at] = ("emitter.definition", *lookup[word(b, at)])
                need(word(b, at + 20) == holder + 84, "particle allocator")
                labels[at + 20] = ("allocator", 8)
            if k in (7, 8):
                off = at + (4 if k == 7 else 0)
                slot, rem = divmod(word(b, off) - (systems if k == 7 else emitters), WIDTHS[k - 1])
                need(not rem and 0 <= slot < len(pools[k - 1][1]), "storage parent")
                labels[off] = ("storage", k - 1, slot)
            if k in (6, 7) and not ident >> 16:
                need(
                    b[at + (12 if k == 6 else 8) : at + (24 if k == 6 else 20)] == bytes(12),
                    "free list owner",
                )

    def take():
        nonlocal pos
        v = word(b, pos)
        pos += 4
        return v

    def children(at, pending, parent, back):
        count = take()
        need(count == word(b, at + 8) and count <= len(pending), "link count")
        for _ in range(count):
            need(take() == 4, "link width")
            key = take()
            need(key in pending, "child ID")
            child = pending.pop(key)
            need(word(b, child + back) == parent, "wrong parent")
            yield child

    emit, parts = em[2].copy(), pt[2].copy()
    for sid, at in sy[2].items():
        t = take()
        need(t == word(b, at), "system kind")
        linked = list(children(at + 12, emit, systems + 44 * (sid & 65535), 4))
        for e in linked:
            idx, image = take(), take()
            need(labels[e] == ("emitter.definition", t, idx), "wrong emitter")
            need(image <= 626 and (image == 626) == (word(b, e + 84) == 0), "resource")
            list(children(e + 8, parts, emitters + e - em[0], 0))
    need(not emit and not parts, "orphan")
    return labels


def identities(blob):
    roots, b = split(blob)
    return tuple(typed(roots, b).items())
