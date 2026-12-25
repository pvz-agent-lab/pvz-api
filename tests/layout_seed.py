"""Separate independent starts from same-process restoration. No raw frames printed."""
import gzip
import json
import os
from pathlib import Path
import tempfile

from live import ROOT, Client, check, daemon, test_run
from pvz_api.protocol import snapshot_hash


def sample(api, state, split, restore, seed=42):
    r = api.create(seed, scenario=ROOT / "tests/fixtures/scenarios/pool.json")
    sid, lease = r["session_id"], r["lease"]
    folder = state / "sessions" / sid
    initial = r["state_hash"]

    def write(op, *args):
        nonlocal r
        r = op(sid, *args, at=r["at"], lease=lease)
        return r

    try:
        if restore:
            cp = write(api.capture)["checkpoint"]
        for n in ([234, 666] if split else [900]):
            write(api.advance, n)
        if restore:
            check(write(api.checkout, cp)["state_hash"] == initial, "root mismatch")
            write(api.advance, 234)
            write(api.advance, 666)
            write(api.release, cp)
    finally:
        api.close(sid, at=api.observe(sid)["at"], lease=lease)
    rows = []
    for line in (folder / "events.jsonl").read_text().splitlines():
        e = json.loads(line)
        if e["op"] == "advance":
            with gzip.open(folder / e["native"]["trace"]) as f:
                rows.extend(json.loads(frame) for frame in f)
    check(len(rows) == (1800 if restore else 900), "unexpected trace length")
    return initial, rows


def compare(a, b):
    for i, (x, y) in enumerate(zip(a, b), 1):
        if snapshot_hash(x) != snapshot_hash(y):
            keys = sorted(k for k in set(x) | set(y)
                          if k not in ("n", "event") and x.get(k) != y.get(k))
            return dict(index=i, tick=x["tick"], fields=keys)
    return "matched"


def run(api, state):
    baseline = None
    for name, split, restore in (("A", False, False), ("B", False, False),
                                 ("C", True, False), ("D", False, True)):
        initial, rows = sample(api, state, split, restore)
        if baseline is None:
            root, baseline = initial, rows
        sun = next((r["tick"] for r in rows[:900] if any(x[1] == 4 for x in r["items"])), None)
        check(root == initial, "independent root mismatch")
        check(sun is not None, "no natural sun in the observation window")
        result = compare(baseline, rows[:900])
        check(result == "matched", f"{name} vs A: {result}")
        print(name, "matches A, first sun tick", sun, flush=True)
        if restore:
            result = compare(rows[:900], rows[900:])
            check(result == "matched", f"same-instance restoration mismatch: {result}")
    _, other = sample(api, state, False, False, seed=101)
    different = next((r["tick"] for r in other if any(x[1] == 4 for x in r["items"])), None)
    check(different is not None and different != sun, "check seed 101 against seed 42")
    print("restoration passed, seed 101 first sun tick", different)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="pvz-replay-") as tmp:
        state = Path(tmp) / "state"
        with test_run(state), daemon(Path(os.environ["GAME_ZIP"]), state) as sock, Client(sock) as api:
            run(api, state)
