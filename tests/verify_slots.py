"""PVZ-104 offline cross-check using tracecheck c812973. Never loads a game."""

import json
import sys
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

from native_slots import digest, sha
from slot_refs import COUNTS, RF, need, split, typed, word


def inspect_run(folder):
    from reference.rc2_audit import classify
    from reference.rc2_defs import EMITTER_COUNTS, GAME
    from reference.rc2_edge import fields
    from reference.rc2_lifetime import Frame
    from reference.rc2_transitions import compatible
    from reference.wine_capture import STOCK_IMAGE

    meta = json.loads((folder / "run.json").read_bytes())
    fixed = bool(meta["library"])
    commits = meta["commits"]
    tick = meta["tick"]
    need(
        COUNTS == EMITTER_COUNTS
        and not meta["observer"]
        and meta["game"] == GAME
        and meta["image"] == STOCK_IMAGE,
        "pack",
    )
    if fixed:
        need(sha((folder / "libavz.dll").read_bytes()) == meta["library"], "local DLL")
    expected = 1 + sum(x["args"][0] if x["op"] in ("advance", "wait") else 1 for x in meta["route"])
    need(
        len(commits) == expected
        and len(meta["comparisons"]) == 3
        and all(t["compared"] == expected and not t["first"] for t in meta["comparisons"]),
        "coverage",
    )
    tables = {k: {} for k in "CAB"}
    anchors = {}
    data = {}
    for key in "CAB":
        raw = (folder / key / "root.pvz").read_bytes()
        if fixed:
            anchors[key], b = split(raw)
            typed(anchors[key], b)
        else:
            b = raw
        initial = Frame(b)
        data[key] = {
            (r[2], r[-1]): word(b, at)
            for at, r in initial.labels.items()
            if r[0] == "emitter.definition"
        }
    stats = {
        k: {
            "raw": 0,
            "dictionary_bytes": 0,
            "zero_unresolved": {},
            "residual": Counter(),
            "excluded": Counter(),
            "relocations": Counter(),
            "first": None,
            "bound_board": 0,
            "copied_board": 0,
            "local_52": 0,
        }
        for k in ("CA", "CB", "AB")
    }
    with ZipFile(folder / "snapshots.zip") as z:
        root = z.read("prefix/1")
        chain = sha(root)
        need(root == (folder / "C" / "root.pvz").read_bytes(), "origin")
        need(chain == meta["root"], "R")
        for i in range(1, tick + 1):
            raw = z.read(f"prefix/{i}")
            if i > 1:
                chain = sha(bytes.fromhex(chain) + raw)
            if fixed:
                a, b = split(raw)
                need(a == anchors["C"], "control anchors")
                typed(a, b)
            else:
                b = raw
            need(word(b, 16) == i, "prefix tick")
        need(chain == meta["chain"] and raw == z.read("C/0") and sha(raw) == meta["parent"], "P")
        previous = {}
        reused = Counter()
        first_reuse = {}
        roots = {}
        for seq, commit in enumerate(commits):
            frames = {}
            dictionary = {}
            for j, k in enumerate("CAB"):
                raw = z.read(f"{k}/{seq}")
                need(sha(raw) == commit["payloads"][j] and len(raw) == commit["sizes"][j], "payload")
                if fixed:
                    a, b = split(raw)
                    need(a[:1] + a[2:] == anchors[k][:1] + anchors[k][2:], "app resources changed")
                    need(roots.setdefault(k, a) == a, "local anchors changed")
                    roles = typed(a, b)
                    offset = len(b) - word(b, 4)
                    dictionary[k] = raw[offset : offset + RF.size]
                else:
                    b, roles = raw, {}
                f = Frame(b)
                decoded = fields(b, meta, stock=True, definitions=tables[k])
                need(
                    (decoded["tick"], decoded["sun"], decoded["wave"])
                    == (commit["tick"], commit["sun"], commit["wave"]),
                    "boundary",
                )
                if not seq and k == "C":
                    free = {
                        name: [i for i, v in enumerate(ids) if not v >> 16]
                        for name, (_, _, ids) in f.pools.items()
                    }
                if seq:
                    for name, slots in free.items():
                        old, now = previous[k].pools[name], f.pools[name]
                        for i in slots:
                            if not old[2][i] >> 16 and now[2][i] >> 16:
                                if name == "zombies":
                                    need(compatible(old, now), "zombie generation/stack")
                                if k == "C":
                                    reused[name] += 1
                                    first_reuse.setdefault(name, commit["tick"])
                previous[k] = f
                frames[k] = (f, b, roles, decoded)
            for pair, s in stats.items():
                x, y = pair
                left, a, ra, da = frames[x]
                right, b, rb, db = frames[y]
                need(da == db and ra == rb and left.pools == right.pools, "graph or role changed")
                changed = 0
                if fixed:
                    changed = sum(u != v for u, v in zip(dictionary[x], dictionary[y], strict=True))
                    s["dictionary_bytes"] += changed
                if not seq:
                    for i in free["zombies"]:
                        v = word(right.rows["zombies", i][1], 4)
                        s["bound_board"] += int(v == right.board)
                        s["copied_board"] += int(v == word(left.rows["zombies", i][1], 4))
                    if (52, 0) in data[y]:
                        s["local_52"] = sum(
                            word(right.rows["emitters", i][1], 0) == data[y][52, 0]
                            for i in free["emitters"]
                        )
                # The RF01 segment was checked independently. Attribute the
                # remaining original bytes, never a masked/reserialized board.
                report = classify(a, b, verified=True, retired=ra)
                need("changed" in report, "unclassified layout")
                s["raw"] += int(a != b or changed > 0)
                s["residual"].update(report["residual"])
                s["excluded"].update(report.get("excluded", {}))
                s["relocations"].update(report["relocations"])
                if not seq:
                    s["zero_unresolved"] = report["residual"]
                if report["residual"] and s["first"] is None:
                    s["first"] = dict(seq=seq, tick=commit["tick"], **report["first_residual"])
        if fixed:
            need(
                all(
                    not s["zero_unresolved"] and s["bound_board"] == len(free["zombies"])
                    for s in stats.values()
                ),
                "zero",
            )
        return {
            "case": meta["case"],
            "parent_tick": tick,
            "steps": len(commits),
            "root": meta["root"],
            "parent": meta["parent"],
            "chain": chain,
            "seal": digest(meta),
            "plan": meta["plan"],
            "scenario": meta["scenario"],
            "library": meta["library"],
            "comparisons": stats,
            "free": {name: len(v) for name, v in free.items()},
            "reuses": reused,
            "first_reuse": first_reuse,
            "first_action": {k: commits[1][k] for k in ("code", "op", "tick", "wave", "sun")},
            "last_tick": commits[-1]["tick"],
            "last_wave": commits[-1]["wave"],
            "last_code": commits[-1]["code"],
            "binding": "verified" if fixed else "unverified",
            "full": "incomparable",
        }


if __name__ == "__main__":
    sys.path.insert(0, sys.argv[1])
    for path in sys.argv[2:]:
        print(json.dumps(inspect_run(Path(path)), sort_keys=True), flush=True)
