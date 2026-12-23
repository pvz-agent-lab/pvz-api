"""Black-box Go release check with a real Worker. Private Linux test directory only."""
import argparse
import json
import os
from pathlib import Path
import select
import signal
import socket
import struct
import subprocess
import time

from live import BIN, Client, check, inspect_container, test_run
from pvz_control.trajectory import Recording
from pvz_control.trajectory.export_native import export_native


def exercise(game, manifest, state):
    env = {k:v for k,v in os.environ.items() if not k.startswith("PVZ_")}
    if os.environ.get("PVZ_IMAGE"):
        env["PVZ_IMAGE"] = os.environ["PVZ_IMAGE"]
    env["PVZ_CONTEXT"] = str(state)
    env["GAME_ZIP"] = str(game)

    def call(*args, errors=()):
        p = subprocess.run([BIN, *map(str,args)], env=env, capture_output=True, timeout=160)
        r = json.loads(p.stdout)
        check((p.returncode == 0 and r["ok"] and not errors)
              or (p.returncode == 2 and r.get("error") in errors),
              f"{args[0]}: {r.get('error')}, expected {errors}")
        check("lease" not in r, "managed token in stdout")
        return r

    created = call("play", "--scenario", manifest)
    sid = created["session_id"]
    endpoint = created["socket"]
    try:
        view = call("observe", "--brief")
        check(view["zombie_types"] and view["flags"] == 2022, "chooser")
        parent = call("advance", 1100)
        cp = call("checkpoint", "capture", "--name", "opening")
        call("checkpoint", "capture", "--name", "opening", errors=("checkpoint_name_taken",))
        time.sleep(31)
        check(not call("session", "show")["lease_active"], "lease not expired")
        call("plant", 1, 1, 4)
        trial = call("advance", 300)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.connect(endpoint)
            pid, uid, _ = struct.unpack("3i",peer.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
            fd = os.pidfd_open(pid)
            try:
                argv = Path(f"/proc/{pid}/cmdline").read_bytes().rstrip(b"\0").split(b"\0")
                check(uid==os.getuid() and argv[-2:]==[b"_serve",os.fsencode(state)],
                      "refuse to stop a foreign daemon")
                signal.pidfd_send_signal(fd, signal.SIGKILL)
                check(select.select([fd], [], [], 10)[0], "daemon did not terminate")
            finally:
                os.close(fd)

        resumed = call("observe")
        status = call("session", "show")
        for key in ("archive_sha256", "warnings"):
            check(status.get(key) == created.get(key), "changed game provenance: " + key)
        for key in ("session_id","instance_id","container_id","state_hash","branch","at"):
            check(trial[key]==resumed[key], "mismatched "+key)
        with Client(endpoint) as c:
            token = c.request("lease.acquire",session=sid,at=resumed["at"])["lease"]
            call("advance",1,errors=("lease_required","lease_busy"))
            changed=c.advance(sid,17,at=resumed["at"],lease=token,request_id="external")
            check(changed==c.advance(sid,17,at=resumed["at"],lease=token,request_id="external"),
                  "duplicate request was replayed")
            c.request("lease.release",session=sid,at=changed["at"],lease=token)
        call("advance",1,errors=("stale_observation",))
        check(call("observe")["at"]==changed["at"],"cursor moved")
        back=call("checkout","opening")
        check(back["state_hash"]==parent["state_hash"] and back["boundary"]["generation"]==2,
              "wrong checkpoint")
        call("advance",1,"--at",changed["at"],errors=("stale_generation",))
        call("checkpoint","release","opening")
        check(not call("checkpoint","list")["checkpoints"],"leaked handle")
    finally:
        call("observe")
        call("close")
    check(not Path(endpoint).exists() and inspect_container(created["container_id"]) is None,
          "worker or socket still alive")
    proof=state/"trial.pvz"
    export_native(state/"state"/"sessions"/sid,proof,record_id="reconnect")
    r=Recording.open(proof)
    check(len(r.branch_ids)==2, "offline branch count")
    return dict(seed=created["seed"], flags=view["flags"], trial_tick=trial["boundary"]["tick"],
                restored_hash=back["state_hash"], parent_hash=cp["state_hash"],
                lease_expired=True, same_game=True, closed=True, sdk_handoff=True, offline=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game",type=Path)
    parser.add_argument("scenario",type=Path)
    parser.add_argument("state",type=Path)
    a=parser.parse_args()
    state=a.state.resolve()
    with test_run(state):
        result=exercise(a.game.resolve(),a.scenario.resolve(),state)
    print(json.dumps(result,indent=2))
