"""Live EN 1051 targeted shovel and layered plant checks on the public pool fixture."""
import argparse
import json
from pathlib import Path
from live import ROOT, Client, check, cli, daemon, position, reject, test_run
from pvz_api.trajectory import Recording
from pvz_api.trajectory.export_native import export_native


def exercise(sock, state, legacy):
    scene = state / "layers.json"
    spec = json.loads((ROOT / "tests/fixtures/scenarios/pool.json").read_text())
    spec["layout"].extend([[3, 2, 0, 1, 1], [1, 2, 0, 0, 1]])
    scene.write_text(json.dumps(spec))
    with Client(sock) as api:
        root = api.create(42, scenario=scene)
        sid, lease = root["session_id"], root["lease"]

        def view():
            return api.observe(sid)

        def plants():
            return {p["id"]: p for p in view()["observation"]["plants"]}

        def target(row, kind=0):
            return next(i for i, p in plants().items() if p["row"] == row and p["type"] == kind)

        def refuse(i, reason):
            old = view()
            reject(reason, api.shovel, sid, i, at=old["at"], lease=lease)
            check(position(old) == position(view()), "refusal mutated state")

        try:
            if legacy:
                refuse(target(2), "unsupported_worker")
                api.advance(sid, 1, at=view()["at"], lease=lease)
                print("legacy refusal and advance passed")
                return
            cp = api.capture(sid, at=root["at"], lease=lease)["checkpoint"]
            refuse(target(3, 16), "unsupported_plant")
            refuse(target(3, 30), "unsupported_plant")
            refuse(4294967295, "plant_missing")
            for row in (2, 1, 3):
                i, old, before = target(row), plants(), view()
                result = cli(sock, "shovel", i, "-s", sid, "--at", before["at"],
                             "--lease", lease, "--request-id", "remove-" + str(row))
                check(result["plant_id"] == i, "wrong target")
                check(result == api.shovel(sid, i, at=before["at"], lease=lease,
                                            request_id="remove-" + str(row)), "retry mismatch")
                del old[i]
                check(plants() == old, "other layers changed")
                refuse(i, "plant_missing")
            back = api.checkout(sid, cp, at=view()["at"], lease=lease)
            check(back["state_hash"] == root["state_hash"], "checkout mismatch")
            placed = api.plant(sid, 1, 6, 2, at=back["at"], lease=lease)
            i = target(6)
            end = api.shovel(sid, i, at=placed["at"], lease=lease)
            check(i not in plants() and end["boundary"]["tick"] == root["boundary"]["tick"]
                  and end["boundary"]["state_version"] == 2, "same-tick shovel")
            api.advance(sid, 1, at=end["at"], lease=lease)
            check(i not in plants(), "plant returned")
        finally:
            api.close(sid, at=view()["at"], lease=lease)
    path = state / "layers.pvz"
    export_native(state / "sessions" / sid, path, record_id="layers")
    record = Recording.open(path)
    check(len(record.branch_ids) == 2, "lost branch")
    actions = list(record.branch(record.branch_ids[-1]).actions())
    check([x.op for x in actions] == ["commit.plant", "commit.shovel"]
          and actions[-1].params == {"plant_id": i}, "offline action mismatch")
    print("target, layers, retry, refusals, same tick, restore and offline proof passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game", type=Path)
    parser.add_argument("state", type=Path)
    parser.add_argument("--legacy", action="store_true")
    args = parser.parse_args()
    state = args.state.resolve()
    with test_run(state), daemon(args.game.resolve(), state) as sock:
        exercise(sock, state, args.legacy)
