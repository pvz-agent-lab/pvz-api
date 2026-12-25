"""Real managed CLI alias round trips in an isolated Linux test context."""
import argparse
import json
import os
from pathlib import Path
import resource
import select
import signal
import socket
import struct
import subprocess

from live import BIN, ROOT, check, inspect_container


def stop_test_daemon(endpoint, state):
    # The short-lived play client has already returned. Verify the socket
    # owner's executable, PID and context before interrupting our own daemon.
    with socket.socket(socket.AF_UNIX) as peer:
        peer.connect(endpoint)
        pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        fd = os.pidfd_open(pid)
        try:
            proc = Path("/proc") / str(pid)
            argv = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            check(uid == os.getuid() and (proc / "exe").samefile(BIN)
                  and argv[-2:] == [b"_serve", os.fsencode(state)], "foreign daemon")
            signal.pidfd_send_signal(fd, signal.SIGTERM)
            check(select.select([fd], [], [], 10)[0], "daemon did not exit")
        finally:
            os.close(fd)


def exercise(game, state):
    state.mkdir(mode=0o700, parents=True, exist_ok=False)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PVZ_")}
    if os.getenv("PVZ_IMAGE"):
        env["PVZ_IMAGE"] = os.environ["PVZ_IMAGE"]
    env.update(PVZ_CONTEXT=str(state), GAME_ZIP=str(game))

    def restrict_write():
        resource.setrlimit(resource.RLIMIT_FSIZE, (65536, 65536))

    def call(*args, error=None, fail_write=False):
        p = subprocess.run([BIN, *args], env=env, capture_output=True, timeout=160,
                           preexec_fn=restrict_write if fail_write else None)
        r = json.loads(p.stdout)
        check(p.returncode == (2 if error else 0) and r.get("error") == error
              and r["ok"] == (error is None) and "lease" not in r,
              f"{args[0]} got {r.get('error')}, expected {error}")
        return r

    created = call("play", "--scenario", ROOT / "tests/fixtures/scenarios/pool.json", "--seed", "42")
    endpoint = created["socket"]
    try:
        for bad in ("   ", "cp-reserved", "not\nprintable"):
            call("checkpoint", "capture", "--name", bad, error="invalid_checkpoint_name")
        names = ["a" * 80, "a" * 81, "长实验标签" * 64]
        expected = {}
        for name in names:
            call("advance", "1")
            expected[name] = call("checkpoint", "capture", "--name", name)
            call("checkpoint", "capture", "--name", name, error="checkpoint_name_taken")
        stop_test_daemon(endpoint, state)
        check(call("observe")["instance_id"] == created["instance_id"], "new game after restart")
        rows = call("checkpoint", "list")["checkpoints"]
        check({r["name"]: r["checkpoint"] for r in rows} ==
              {k: v["checkpoint"] for k, v in expected.items()}, "alias mismatch")
        for name in names:
            check(call("checkout", name)["state_hash"] == expected[name]["state_hash"],
                  "restored the wrong checkpoint")
            call("checkpoint", "release", name)
            call("checkout", name, error="checkpoint_missing")
        # These arguments fit individually. Together their escaped JSON
        # exceeds the 2 MiB RPC frame limit, but stays local to the cursor.
        large = [str(i) + "-" + "\\" * 90000 for i in range(12)]
        for name in large:
            call("checkpoint", "capture", "--name", name)
        cursor = state / "go-context.json"
        old = cursor.read_bytes()
        check(len(old) > 2 * 1024 * 1024, "small alias fixture")
        call("checkpoint", "capture", "--name", "write-fault",
             fail_write=True, error="context_save_failed")
        check(cursor.read_bytes() == old, "failed replacement changed the cursor")
        check(len(call("checkpoint", "list")["checkpoints"]) == len(large), "unexpected write")
        call("checkout", large[-1])
        for name in large:
            call("checkpoint", "release", name)
        check(not call("checkpoint", "list")["checkpoints"], "unreleased handle")
    finally:
        call("close")
    check(not Path(endpoint).exists() and inspect_container(created["container_id"]) is None,
          "test daemon or worker still active")
    print("80/81, Unicode, duplicate, restart, >2 MiB, write failure, checkout and release passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game", type=Path)
    parser.add_argument("state", type=Path)
    args = parser.parse_args()
    exercise(args.game.resolve(), args.state.resolve())
