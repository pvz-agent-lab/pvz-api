"""Run the README against a local release or GitHub in a fresh Linux home."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check(game, assets):
    with tempfile.TemporaryDirectory(prefix="pvz-smoke-", dir="/var/tmp") as home:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PVZ_", "XDG_")) and k != "GAME_ZIP"}
        env["HOME"] = home
        if assets:
            env["PVZ_ASSETS"] = str(assets.resolve())
        readme = (ROOT / "README.md").read_text()
        install = next(line for line in readme.splitlines() if line.startswith("curl "))
        if assets:
            install = 'cat "$PVZ_ASSETS/install.sh" | bash'
        for _ in range(2):
            subprocess.run(["bash", "-eo", "pipefail", "-c", install],
                           env=env, cwd=home, check=True)
        app = Path(home) / "pvz-0.3.1"

        def cli(*args):
            proc = subprocess.run(["./pvz", *args], env=env, cwd=app,
                                  capture_output=True, text=True, timeout=180)
            if proc.returncode:
                raise RuntimeError((args[0], proc.stdout, proc.stderr))
            data = json.loads(proc.stdout)
            assert data["ok"] and "lease" not in data
            return data

        version = cli("version")
        assert version["version"] == "0.3.1" and version["worker_image"] == "pvz-worker-wine:0.3.1"
        assert sorted(p.name for p in app.iterdir()) == ["pvz"]
        scene = ROOT / "tests/fixtures/scenarios/pool.json"
        fixture = json.loads(scene.read_text())
        start = cli("play", "--game", str(game.resolve()), "--scenario",
                    str(scene), "--seed", "random")
        try:
            assert start["flags"] == fixture["start_flags"] and start["boundary"]["phase"] == "fight"
            first = cli("observe", "--brief")
            assert first["phase"] == "fight" and first["flags"] == fixture["start_flags"] and first["sun"] == fixture["sun"]
            before = cli("advance", "10")
            cp = cli("checkpoint", "capture", "--name", "opening")
            cli("advance", "100")
            back = cli("checkout", "opening")
            assert back["state_hash"] == cp["state_hash"] == before["state_hash"]
            cli("branch", "list")
            cli("checkpoint", "release", "opening")
        finally:
            assert cli("close")["closed"]
        assert cli("session", "list")["sessions"] == []
        print(json.dumps(dict(seed=start["seed"], flags=first["flags"], sun=first["sun"],
                              restored=True, closed=True)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game", type=Path)
    parser.add_argument("--assets", type=Path, help="offline release directory")
    args = parser.parse_args()
    check(args.game, args.assets)
