"""Exercise two disposable EN 1051 sessions. Print only non-private results."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile


FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures/scenarios"


def check(condition, stage):
    if not condition:
        raise RuntimeError(stage)


def validate_root(spec, play, observed):
    receipt = play["receipt"]
    obs = observed["observation"]
    deck = [49 + c["imitator"] if c["type"] == 48 else c["type"]
            for c in obs["cards"]]
    check(receipt["mode"] == spec["mode"] and receipt["scene"] == spec["mode"] - 11,
          "wrong game mode")
    check(deck == spec["deck"] and observed["flags"] == spec["start_flags"],
          "wrong deck or flags")
    check(obs["sun"] == spec["sun"] and obs["wave"] == 0, "wrong initial board")
    check(obs["zombie_types"] and all(obs[k] == receipt[k] for k in
          ("zombie_types", "preview_only_types")), "selection preview mismatch")


def fingerprint(r):
    return (r["instance_id"], r["boundary"], r["state_hash"], r["observation"])


class Game:
    def __init__(self, args, directory):
        self.args = args
        self.directory = directory
        self.started = False

    def call(self, *command, expected_error=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PVZ_")}
        env["PVZ_CONTEXT"] = str(self.directory)
        p = subprocess.run([self.args.pvz, *command], env=env, capture_output=True,
                           timeout=180, check=False)
        result = json.loads(p.stdout)
        if expected_error:
            check(p.returncode == 2 and result.get("error") == expected_error,
                  f"{command[0]} expected {expected_error}, got {result.get('error')}")
        else:
            check(p.returncode == 0 and result.get("ok"),
                  f"{command[0]} failed ({result.get('error', 'unknown')})")
        return result

    def start(self, scenario, reject=False):
        self.started = True
        result = self.call("play", "--game", self.args.game, "--image", self.args.image,
                           "--scenario", str(scenario), "--seed", "42",
                           expected_error="invalid_scenario" if reject else None)
        if not reject:
            validate_root(json.loads(scenario.read_text()), result, self.call("observe"))
        return result

    def advance(self, ticks):
        result = self.call("advance", str(ticks))
        check(result["receipt"]["executed_ticks"] == ticks, "partial advance")
        return result

    def close(self):
        if self.started:
            self.call("close")
            self.started = False


def verify(args, root):
    pool = FIXTURES / "pool.json"
    fog = args.native or FIXTURES / "fe-2022.json"
    if args.native:
        spec = json.loads(fog.read_text())
        check(spec.get("save") and spec.get("mode") == 14, "expected native fog save")
    invalid = json.loads(pool.read_text())
    invalid["deck"][0] = invalid["deck"][1]
    bad = root / "bad.json"
    bad.write_text(json.dumps(invalid))
    with ExitStack() as stack:
        a, b = Game(args, root / "a"), Game(args, root / "b")
        for game in (a, b):
            stack.callback(game.close)
        a.start(bad, reject=True)
        first = a.start(pool)
        old = a.call("checkpoint", "capture", "--name", "old")["checkpoint"]
        a.close()
        second = b.start(fog)
        if args.native:
            check(second["scenario"]["save_sha256"] == spec["sha256"], "wrong native save")
        fresh = a.start(pool)
        check(first["instance_id"] != fresh["instance_id"], "reused game identity")
        b.call("checkout", old, expected_error="checkpoint_missing")
        if fresh.get("durable_commits"):
            restored = a.call("checkout", old)
            check(restored["state_hash"] == first["state_hash"], "durable checkpoint mismatch")
            a.call("checkpoint", "release", old)
        a.call("checkout", old, expected_error="checkpoint_missing")
        for key in ("instance_id", "container_id", "session_id", "socket"):
            check(fresh[key] and fresh[key] != second[key], f"shared {key}")
        for game in (a, b):
            game.call("checkpoint", "capture", "--name", "origin")
        start_a, start_b = a.call("observe"), b.call("observe")
        a.advance(100)
        check(fingerprint(start_b) == fingerprint(b.call("observe")), "A moved B")
        with ThreadPoolExecutor(max_workers=2) as workers:
            jobs = [workers.submit(a.advance, 13), workers.submit(b.advance, 27)]
            for job in jobs:
                job.result()
        for game, start, delta in ((a, start_a, 113), (b, start_b, 27)):
            now = game.call("observe")
            check(now["instance_id"] == start["instance_id"] and
                  now["boundary"]["tick"] == start["boundary"]["tick"] + delta,
                  "crossed advance requests")
        before = b.call("observe")
        a.call("checkout", "origin")
        check(a.call("observe")["state_hash"] == start_a["state_hash"], "A restore")
        check(fingerprint(before) == fingerprint(b.call("observe")), "A restore moved B")
        a.close()
        check(fingerprint(before) == fingerprint(b.call("observe")), "A close moved B")
        b.advance(9)
        b.call("checkout", "origin")
        check(b.call("observe")["state_hash"] == start_b["state_hash"], "B restore")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("pvz", "game", "image"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--native", type=Path, help="mode 14 native scenario manifest")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="pvz-isolation-") as tmp:
        verify(args, Path(tmp))
    print(json.dumps({"ok": True, "modes": [13, 14], "parallel_ticks": [13, 27],
                      "restores": 2, "native": bool(args.native), "invalid_deck_rejected": True}))
