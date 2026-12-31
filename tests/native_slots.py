"""Stock EN1051 same-parent regression. Only load P created by this execution."""

import argparse
import hashlib
import json
import sys
from contextlib import ExitStack
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from native_handoff import RC2, ROOT, Scenario, Trial, candidate, check, frame, worker

# PVZ-93 c812973. Each leaf has its own uninterrupted control and sole parent.
CASES = {
    "fog": ("checkout", "upgrades", "before", "after"),
    "pool": ("rc2-pool", "pool24", "mid", "end"),
    "save": ("rc2-save", None, "mid", "end"),
    **{k: ("handoff", "upgrades", "mid", k) for k in ("denied", "prewave")},
    **{
        k: ("alternate", "alternate", "mid", k)
        for k in ("early", "late", "no-pad", "no-shell", "remove")
    },
}


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def digest(obj):
    return sha(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode())


def fixture(trace, case, save_spec):
    plan, spec, cut, leaf = CASES[case]
    files = trace / "testdata/battle"
    data = json.loads((files / (plan + "-plan.json")).read_bytes())
    path = files / (spec + "-scenario.json") if spec else save_spec
    check(path is not None, "supply the authorized 2022-flag manifest")
    manifest = json.loads(path.read_bytes())
    source = {
        "case": case,
        "plan": digest(data),
        "scenario": digest(manifest),
        "seed": data["root"]["seed"],
        "scene": manifest["mode"] - 11,
        "flags": manifest["start_flags"],
        "deck": digest(manifest["deck"]),
    }
    save = None
    if spec:
        manifest["layout"] = [[r + 1, c + 1, *rest] for r, c, *rest in manifest["layout"]]
    else:
        check(
            source["scenario"] == "2e5803794052574faca65373d39e43bf0e2f1c2a3117970a017273fc25745151",
            "save scenario",
        )
        file = (path.parent / manifest.pop("save")).resolve(strict=True)
        check(file.is_relative_to(path.resolve().parent), "save location")
        save = file.read_bytes()
    steps = {x["id"]: x for x in data["steps"]}
    route = []
    while leaf != cut:
        check(leaf in steps, "cut is not an ancestor")
        item = steps.pop(leaf)
        route.append(item)
        leaf = item["parent"]
    check(steps[cut]["parent"] == "root" and steps[cut]["op"] == "advance", "cut")
    source["tick"] = steps[cut]["args"][0] + 1
    source["route"] = list(reversed(route))
    return source, Scenario(manifest, save)


def suffix(box, route, boundary):
    for step in route:
        op = step["op"]
        if op in ("wait", "advance"):
            yield from box.frames(step["args"][0], **boundary)
            continue
        check(op in ("plant", "upgrade", "shovel"), "unsupported edit")
        row, col, *slot = step["args"]
        move = "plant" if slot else "shovel"
        args = (slot[0] + 1 if slot else 0, row + 1, col + 1)
        expected = "card_unavailable" if step["id"] == "denied" else "ok"
        reply = box.receive(*box.send(move, args=args, expected=expected))
        current = frame(reply, box.receive(*box.send("capture")), **boundary)
        if expected == "ok":
            check(current.blob == reply[2], "automatic save")
        yield current


def collect(folder, game, trace, case, kit, save_spec):
    source, scenario = fixture(trace, case, save_spec)
    scenario.write(folder / "scenario")
    boundary = {"expected_scene": source["scene"], "rounds_expected": source["flags"] // 2}
    mount = candidate(kit, folder)
    source.update(
        image=RC2,
        game=sha(game.read_bytes()),
        observer=False,
        library=sha((folder / "libavz.dll").read_bytes()) if mount else None,
    )
    check(source["game"] == "952094b4692b32b00430ced621b76271753cbec731d6d395c812046551f7120e", "game")
    with ExitStack() as stack:
        out = stack.enter_context(ZipFile(folder / "snapshots.zip", "x", ZIP_DEFLATED, compresslevel=1))
        boxes = [
            stack.enter_context(
                worker(game, folder / "scenario", folder / k, mount, image=RC2, seed=source["seed"])
            )
            for k in "CAB"
        ]
        check(len({x.instance for x in boxes}) == 3, "instances")
        c, a, b = boxes
        root = frame(c.root, c.receive(*c.send("capture")), **boundary)
        check(root.blob == c.root[2], "root")
        out.writestr("prefix/1", root.blob)
        chain = sha(root.blob)
        for parent in c.frames(source["tick"] - 1, **boundary):
            out.writestr("prefix/" + str(parent.row["tick"]), parent.blob)
            chain = sha(bytes.fromhex(chain) + parent.blob)
        check(parent.row["tick"] == source["tick"], "parent")
        source.update(root=sha(root.blob), parent=sha(parent.blob), chain=chain)
        # C never restores. Neither receiver observes any future control output.
        first = [parent] + [next(x.frames(0, parent, **boundary)) for x in (a, b)]
        trials = [Trial(label, None) for label in ("CA", "CB", "AB")]
        commits = []

        def compare(frames):
            seq = len(commits)
            for k, record in zip("CAB", frames):
                out.writestr(f"{k}/{seq}", record.blob)
            for trial, (i, j) in zip(trials, [(0, 1), (0, 2), (1, 2)]):
                trial.compare(frames[i], frames[j], load=seq == 0 and i == 0)
            row = frames[0].row
            commits.append(
                {
                    "tick": row["tick"],
                    "wave": row["wave"],
                    "sun": row["sun"],
                    "op": row["event"],
                    "code": frames[0].receipt["code"],
                    "payloads": [sha(f.blob) for f in frames],
                    "sizes": [len(f.blob) for f in frames],
                }
            )

        compare(first)
        for batch in zip(*(suffix(x, source["route"], boundary) for x in boxes), strict=True):
            compare(batch)
        source.update(comparisons=[t.result() for t in trials], commits=commits)
    return source


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("game", "trace", "private"):
        cli.add_argument(arg, type=Path)
    cli.add_argument("--case", choices=CASES, default="fog")
    cli.add_argument("--save-spec", type=Path)
    cli.add_argument("--kit", type=Path)
    args = cli.parse_args()
    folder = args.private.resolve()
    check(not folder.is_relative_to(ROOT), "private output")
    folder.mkdir(mode=0o700)
    source = collect(
        folder, args.game.resolve(strict=True), args.trace, args.case, args.kit, args.save_spec
    )
    (folder / "run.json").write_text(json.dumps(source, indent=2) + "\n")
    print(args.case, len(source["commits"]), [t["first"] for t in source["comparisons"]])
    if any(t["first"] for t in source["comparisons"]):
        return 1
    return 2 if any(t["raw_mismatches"] for t in source["comparisons"]) else 0


if __name__ == "__main__":
    sys.exit(main())
