"""Build a single verified route from sealed native recordings, without a game."""
import argparse
import hashlib
import json
from pathlib import Path

from pvz_api.scenario import load_scenario
from pvz_api.protocol import digest as state_digest
from pvz_api.trajectory import FrameRef, Recording


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def select(record, branch, prefix=None):
    """Resolve an external checkout by its source, never by equal clock values."""
    route = list(record.branch(branch).transitions())
    root = route[0]
    link = record.branch(root.branch_id).evidence.get('external_root')
    if not link:
        if prefix or root.receipt.get('seq') != 0 or record.header['root']['source'] != 'session.create':
            raise ValueError('expected a complete session root')
        return [(record, branch, tr) for tr in route]
    if not prefix:
        raise ValueError('this route requires --prefix FILE BRANCH')
    parent, name = prefix
    if (parent.header['metadata']['source_session_sha256'] != link['source_session_sha256']
            or parent.record_id == record.record_id):
        raise ValueError('wrong external source')
    result = []
    for item in select(parent, name):
        result.append(item)
        tr = item[2]
        if tr.receipt['seq'] == link['seq']:
            if (tr.receipt['state_hash'] != link['state_hash']
                    or root.receipt['state_hash'] != link['state_hash']
                    or parent.frame(tr.after).state != record.frame(root.after).state
                    or parent.frame(tr.after).tick != record.frame(root.after).tick):
                raise ValueError('external boundary mismatch')
            return result + [(record, branch, t) for t in route[1:]]
    raise ValueError('missing external checkpoint on prefix route')


def command(tr):
    p = tr.params
    if tr.op == 'root':
        return ['observe', 0, 0, 0]
    if tr.op == 'advance':
        if tr.outcome in ('prefix', 'partial') or not 1 <= tr.executed_ticks <= 5000:
            raise ValueError(f'{tr.segment_id}: need full native segment for trace verification')
        return ['advance', tr.executed_ticks, 0, 0]
    if tr.op in ('commit.shovel', 'commit.collect'):
        shovel = tr.op == 'commit.shovel'
        target = p['plant_id' if shovel else 'item_id']
        if not 0 <= target < 2**32:
            raise ValueError('bad target')
        return ['shovel_plant' if shovel else 'collect', target if target < 2**31 else target-2**32, 0, 0]
    if tr.op in ('commit.plant', 'commit.shovel-shell'):
        return ['plant' if tr.op == 'commit.plant' else 'shovel', p.get('slot', 0), p['row'], p['col']]
    raise ValueError(tr.op)


def state_hashes(route):
    """Hash every sealed public row independently to report the first bad tick."""
    active = None
    for record, branch, tr in route:
        if active != (record, branch):
            frames = record.branch(branch).frames(start=FrameRef(
                tr.after.record_id, tr.segment_id, 1))
            active = record, branch
        hashes = []
        for n in range(1, max(1, tr.executed_ticks) + 1):
            frame = next(frames)
            if frame.ref.segment_id != tr.segment_id or frame.ref.boundary_index != n:
                raise ValueError('invalid frame alignment')
            hashes.append(state_digest(dict(tick=frame.tick, phase=frame.phase, state=frame.state)))
        yield hashes


def prepare(route, initial_tick, fps):
    if fps <= 0 or 100 % fps:
        raise ValueError('fps must divide 100 cs')
    stride = 100 // fps
    tick = initial_tick
    jobs, frames = [], []
    hashes = state_hashes(route)
    for serial, (record, selected, tr) in enumerate(route):
        proof = tr.receipt
        if proof['code'] != tr.outcome:
            raise ValueError(f'{tr.segment_id}: receipt does not match outcome')
        metadata = dict(record_id=record.record_id, branch=tr.branch_id, route=selected,
                        session_sha256=record.header['metadata']['source_session_sha256'],
                        generation=proof['generation'], segment_id=tr.segment_id)
        jobs.append(dict(command=command(tr), count=max(1, tr.executed_ticks), public=next(hashes),
                         code=tr.outcome, trace_sha256=proof['trace_sha256'], **metadata))
        for n in range(1, max(1, tr.executed_ticks) + 1):
            terminal = n == tr.executed_ticks and tr.outcome in ('round_complete', 'game_lost')
            if tr.executed_ticks and not (terminal and tr.outcome == 'game_lost'):
                tick += 1
            # The terminal UI has left PLAYING. Keep the receipt but no invented picture.
            if terminal or (tick - initial_tick) % stride:
                continue
            frame = dict(serial=serial, index=n if tr.executed_ticks else 0,
                         tick=tick, boundary_index=n, **metadata)
            # Last committed version wins, including several actions in one cs.
            if frames and frames[-1]['tick'] == tick:
                frames[-1] = frame
            else:
                frames.append(frame)
    return dict(jobs=jobs, frames=frames, fps=fps, tick=tick, outcome=jobs[-1]['code'])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('recording', type=Path)
    p.add_argument('branch')
    p.add_argument('scenario', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--prefix', nargs=2, metavar=('FILE', 'BRANCH'))
    p.add_argument('--fps', type=int, default=20)
    args = p.parse_args()
    scenario = load_scenario(args.scenario)
    record = Recording.open(args.recording)
    prefix = (Recording.open(args.prefix[0]), args.prefix[1]) if args.prefix else None
    sources = [(record, args.recording)]
    if prefix:
        sources.append((prefix[0], Path(args.prefix[0])))
    for r, _ in sources:
        identity = r.header['root'].get('scenario', {})
        if (not identity or any(scenario.identity.get(k) != identity.get(k)
                                for k in ('mode', 'source', 'sha256', 'save_sha256'))
                or r.header['build'] != record.header['build']):
            raise ValueError('scenario or source build mismatch')
    route = select(record, args.branch, prefix)
    tick = route[0][0].frame(route[0][2].after).tick
    plan = prepare(route, tick, args.fps)
    if plan['tick'] != record.frame(route[-1][2].after).tick:
        raise ValueError('route clock mismatch')
    plan.update(archive_sha256=record.header['build']['archive_sha256'],
                legacy=('v2' if 'items' not in record.header['coverage']['state']
                        else 'v3' if 'grid_items' not in record.header['coverage']['state'] else False),
                sources={r.record_id: digest(path) for r, path in sources})
    out = args.output
    out.mkdir(mode=0o700)
    spec = scenario.spec
    layout = spec.get('layout', [])
    if scenario.save:
        (out/'game.dat').write_bytes(scenario.save)
    numbers = [1, spec['mode'], spec.get('start_flags', -1), spec.get('sun', -1),
               -1 if scenario.save else len(layout), *spec['deck']]
    for cell in layout:
        numbers.extend(cell)
    (out/'root.txt').write_text(' '.join(map(str, numbers)) + '\n')
    (out/'route.json').write_text(json.dumps(plan, separators=(',', ':')))
    print(args.branch, len(plan['jobs']), 'segments', len(plan['frames']), 'frames',
          plan['tick'], plan['outcome'])


if __name__ == '__main__':
    main()
