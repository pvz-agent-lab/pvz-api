"""Kill only our child Daemon after real Worker frames, before receipt publication."""
import argparse
from pathlib import Path
import socket
import time

from live import Client, FE_SCENARIO, check, daemon, inspect_container, reject, test_run
from pvz_control.protocol import VERSION, send


def exercise(game, state):
    rid = "interrupted-advance"
    ticks = 2000
    with daemon(game, state, with_process=True) as (sock, proc), Client(sock) as api:
        root = api.create(233026638, scenario=FE_SCENARIO)
        sid = root["session_id"]
        box = Path("/var/tmp") / ("pvz-live-" + sid)
        with socket.socket(socket.AF_UNIX) as peer:
            peer.connect(sock)
            send(peer, dict(protocol=VERSION, op="advance", session_id=sid,
                            at=root["at"], lease=root["lease"], request_id=rid,
                            params={"ticks": ticks}))
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    if (box / "reply.tmp").stat().st_size > 0:
                        break
                except FileNotFoundError:
                    pass
                time.sleep(.001)
            else:
                raise RuntimeError("no in-progress native frames")
            proc.kill()
            proc.wait(timeout=5)
            check(not (box / "reply-1").exists(), "missed interruption window")

    with daemon(game, state) as sock, Client(sock) as api:
        result = api.query(rid)
        check(result["status"] == "succeeded", "unresolved advance")
        reply = result["response"]
        live = api.observe(sid)
        for key in ("session_id", "container_id", "instance_id"):
            check(root[key] == reply[key] == live[key], "changed " + key)
        check(live["boundary"]["tick"] == root["boundary"]["tick"] + ticks,
              "wrong advance length")
        check(live["state_hash"] == reply["state_hash"], "receipt mismatch")
        reject("lease_required", api.advance, sid, 1, at=live["at"], lease=root["lease"])
        reject("request_conflict", api.advance, sid, ticks + 1, at=root["at"],
               lease=root["lease"], request_id=rid)
        lease = api.request("lease.acquire", session=sid, at=live["at"])["lease"]
        duplicate = api.advance(sid, ticks, at=root["at"], lease=root["lease"], request_id=rid)
        check(duplicate == reply and api.observe(sid)["at"] == live["at"], "duplicate write")
        done = api.advance(sid, 1, at=live["at"], lease=lease)
        api.close(sid, at=done["at"], lease=lease)
    check(inspect_container(root["container_id"]) is None, "worker still alive")
    print("in-flight advance recovered once, fresh lease and close passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game", type=Path)
    parser.add_argument("state", type=Path)
    args = parser.parse_args()
    with test_run(args.state.resolve()):
        exercise(args.game.resolve(), args.state.resolve())
