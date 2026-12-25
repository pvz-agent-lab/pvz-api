"""Upgrade a real, still-running session with an embedded Branches journal."""
import argparse
import json
import sqlite3
from pathlib import Path

import live
from live import Client, FE_SCENARIO, check, daemon, test_run


def upgrade(game, state, previous):
    current = live.BIN
    live.BIN = previous
    try:
        with daemon(game, state) as sock, Client(sock) as api:
            root = api.create(233026638, scenario=FE_SCENARIO)
            sid, lease = root["session_id"], root["lease"]
            cp = api.capture(sid, at=root["at"], lease=lease)["checkpoint"]
            first = api.advance(sid, 200, at=root["at"], lease=lease)
            back = api.checkout(sid, cp, at=first["at"], lease=lease)
            suffix = api.advance(sid, 200, at=back["at"], lease=lease,
                                 request_id="upgrade-suffix")
            old = api.request("branch.list", session=sid)["branches"]
            check(len(old) == 2, "missing original branches")
    finally:
        live.BIN = current

    with sqlite3.connect((state / "journal.sqlite").as_uri() + "?mode=ro", uri=True) as db:
        raw, = db.execute("SELECT data FROM live WHERE slot=1").fetchone()
        check(json.loads(raw).get("Branches") == old, "previous binary must use embedded history")

    with daemon(game, state) as sock, Client(sock) as api:
        check((state / 'engine').read_text() == 'pvz-go-v2\n', 'missing upgrade marker')
        check(api.request("branch.list", session=sid)["branches"] == old, "migration changed history")
        retry = api.advance(sid, 200, at=back["at"], lease=lease, request_id="upgrade-suffix")
        check(retry == suffix and api.observe(sid)["at"] == suffix["at"], "duplicate advance")
        lease = api.request("lease.acquire", session=sid, at=suffix["at"])["lease"]
        back = api.checkout(sid, cp, at=suffix["at"], lease=lease)
        replay = api.advance(sid, 200, at=back["at"], lease=lease)
        check(replay["state_hash"] == suffix["state_hash"] and
              replay["receipt"]["trace_sha256"] == suffix["receipt"]["trace_sha256"],
              "restored suffix diverged")

    with daemon(game, state) as sock, Client(sock) as api:
        rows = api.request("branch.list", session=sid)["branches"]
        check(rows[:-1] == old and rows[-1]["branch"] == "b2"
              and rows[-1]["tip"] == replay["boundary"]
              and rows[-1]["parent"]["checkpoint"] == cp, "reopened branch history")
        lease = api.request("lease.acquire", session=sid, at=replay["at"])["lease"]
        api.close(sid, at=replay["at"], lease=lease)
    print("live journal upgrade, retry, replay and second restart verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("game", "state", "previous"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    with test_run(args.state.resolve()):
        upgrade(args.game.resolve(), args.state.resolve(), args.previous.resolve())
