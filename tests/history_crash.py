"""Exercise interrupted SQLite publication in a private, disposable real Worker.

An overlay changes a test build only. The normal CLI never inspects test IDs.
"""
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile

import live
from live import Client, ControlError, ROOT, check, daemon, test_run


def build_probe(folder):
    journal = ROOT / "cmd/pvz/journal.go"
    source = journal.read_text()
    commit = 'if e = tx.Commit(); e == nil && b.game != nil && status != "unknown" {'
    check(source.count(commit) == 1, "review transaction boundary before fault injection")
    # Recovered intents never carry the old lease. Do not interrupt recovery itself.
    code = ('if q["lease"]!=nil && q["request_id"]=="before-crash" {os.Exit(71)}\n    ' + commit +
            '\n        if q["lease"]!=nil && q["request_id"]=="after-crash" {os.Exit(72)}')
    replacement = folder / "journal.go"
    replacement.write_text(source.replace(commit, code))
    overlay = folder / "overlay.json"
    overlay.write_text(json.dumps({"Replace": {str(journal): str(replacement)}}))
    binary = folder / "fault"
    subprocess.run(["go", "build", "-overlay", overlay, "-o", binary, "./cmd/pvz"],
                   cwd=ROOT, check=True)
    return binary


def check_journal(state, rid, count, pending):
    with sqlite3.connect((state / "journal.sqlite").as_uri() + "?mode=ro", uri=True) as db:
        n, = db.execute("SELECT count(*) FROM branches").fetchone()
        intent, = db.execute("SELECT count(*) FROM pending").fetchone()
        status, = db.execute("SELECT status FROM requests WHERE id=?", (rid,)).fetchone()
        live_state = json.loads(db.execute("SELECT data FROM live").fetchone()[0])
        check(n == count and intent == int(pending), "partial branch transaction")
        check(status == ("running" if pending else "succeeded"), "receipt transaction mismatch")
        check(live_state["Branch"] == f"b{count-1}" and "Branches" not in live_state,
              "stale or expanded cursor")


def interrupt(api, sid, cp, before, lease, rid):
    try:
        api.checkout(sid, cp, at=before["at"], lease=lease, request_id=rid)
    except ControlError as exc:
        check(exc.code == "transport_unknown", "expected an interrupted response")
    else:
        raise AssertionError("fault was not injected")


def exercise(game, state, probe):
    normal = live.BIN
    live.BIN = probe
    try:
        with daemon(game, state) as sock, Client(sock) as api:
            root = api.create(42, scenario=ROOT / "tests/fixtures/scenarios/pool.json")
            sid, lease = root["session_id"], root["lease"]
            cp = api.capture(sid, at=root["at"], lease=lease)["checkpoint"]
            original = api.advance(sid, 200, at=root["at"], lease=lease)
            interrupt(api, sid, cp, original, lease, "before-crash")
        check_journal(state, "before-crash", 1, True)

        with daemon(game, state) as sock, Client(sock) as api:
            a = api.query("before-crash")
            current = api.observe(sid)
            check(a["status"] == "succeeded" and current["branch"] == "b1"
                  and current["state_hash"] == root["state_hash"]
                  and current["at"] == a["response"]["at"], "pending checkout not recovered")
            lease = api.request("lease.acquire", session=sid, at=current["at"])["lease"]
            replay = api.advance(sid, 200, at=current["at"], lease=lease, request_id="suffix")
            check(replay["receipt"]["trace_sha256"] == original["receipt"]["trace_sha256"],
                  "replayed suffix diverged")
            check(api.advance(sid, 200, at=current["at"], lease=lease, request_id="suffix")
                  == replay, "duplicate request")
            interrupt(api, sid, cp, replay, lease, "after-crash")
        check_journal(state, "after-crash", 3, False)
    finally:
        live.BIN = normal

    with daemon(game, state) as sock, Client(sock) as api:
        result = api.query("after-crash")
        current = api.observe(sid)
        branches = list(api.iter_branches(sid))
        check(result["status"] == "succeeded" and current["branch"] == "b2"
              and current["at"] == result["response"]["at"]
              and current["instance_id"] == root["instance_id"]
              and current["state_hash"] == root["state_hash"], "committed checkout changed")
        check([b["branch"] for b in branches] == ["b0", "b1", "b2"]
              and [b["tip"] for b in branches] == [original["boundary"], replay["boundary"],
                                                   current["boundary"]]
              and all(b["parent"]["checkpoint"] == cp for b in branches[1:]),
              "duplicate checkout or changed history")
        lease = api.request("lease.acquire", session=sid, at=current["at"])["lease"]
        api.close(sid, at=current["at"], lease=lease)
    print("checkout interrupted before and after commit, original tips and single recovery verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game", type=Path)
    parser.add_argument("state", type=Path)
    parser.add_argument("--probe", type=Path, help="prebuilt test-only overlay binary")
    args = parser.parse_args()
    with test_run(args.state.resolve()), tempfile.TemporaryDirectory() as tmp:
        exercise(args.game.resolve(), args.state.resolve(), args.probe or build_probe(Path(tmp)))
