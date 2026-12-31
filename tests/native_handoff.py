"""Offline files-v5 burst/contact regression. Only load snapshots made by this run."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import random
import secrets
import struct
import subprocess
import tarfile
import time
from zipfile import ZipFile, ZIP_DEFLATED

from live import ROOT, check
from slot_refs import RF, identities as binding_roles
from pvz_api.scenario import Scenario


# Immutable stock 0.4.0-rc.1. For the candidate replace just the DLL, using
# the matching local kit built by tools/build_worker.sh --kit-only.
IMAGE = 'sha256:eac2c969718ca7a8de5ed34a2ad8fe8d030b57c7858eef3fff7d7bb8832f1474'
RC2 = 'sha256:fcd617b708923d46ad5fb257dea2601ca66a29ed195187106afde08ed0e55026'
STEPS = 1381
SIDE = struct.Struct('<IIiiHI7I3i9I')
POOLS = ('zombies', 'plants', 'projectiles', 'items', 'mowers', 'grid', 'systems',
         'emitters', 'particles', 'animations', 'trails', 'attachments')


def candidate(kit, folder):
    if not kit:
        return []
    with tarfile.open(kit, 'r:gz') as f:
        manifest = json.load(f.extractfile('native-manifest.json'))
        dll = f.extractfile('pkg/libavz.dll').read()
    rev, source = (ROOT/'native/online/avz.lock').read_text().split()
    check(manifest['bridge'] == 'files-v5' and manifest['avz_revision'] == rev
          and manifest['avz_source_sha256'] == source and manifest['selfcheck'] == 'passed'
          and manifest['sha256']['pkg/libavz.dll'] == hashlib.sha256(dll).hexdigest(), 'kit')
    path = folder/'libavz.dll'
    path.write_bytes(dll)
    return ['-v', f'{path}:/pkg/libavz.dll:ro']


@contextmanager
def worker(game, scenario, folder, mount, *, image=IMAGE, seed=1371):
    folder.mkdir()
    name = 'handoff-' + secrets.token_hex(12)
    cmd = ['docker', 'run', '--rm', '--pull=never', '--name', name, '--network', 'none',
           '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--pids-limit', '256',
           '--user', f'{os.getuid()}:{os.getgid()}', '-e', 'HOME=/tmp/pvz',
           '-v', f'{game}:/input.zip:ro', '-v', f'{scenario}:/scenario:ro',
           '-v', f'{folder}:/out', *mount, image, 'bash', '/worker.sh', str(seed)]
    with (folder/'log').open('wb') as log, subprocess.Popen(cmd, stdout=log, stderr=log) as proc:
        try:
            box = Mailbox(proc, folder, bool(mount) or image == RC2, bool(mount))
            yield box
            box.send('close')
            check(proc.wait(timeout=30) == 0 and (folder/'finished').read_text().strip()
                  == 'completed', 'worker.close')
        finally:
            if proc.poll() is None:
                subprocess.run(['docker', 'stop', '-t', '2', name], timeout=20,
                               stdout=subprocess.DEVNULL)


class Mailbox:
    def __init__(self, proc, folder, extended, relocated=False):
        self.relocated = relocated
        self.extended = extended
        self.proc, self.folder = proc, folder
        self.serial, self.generation, self.version, self.tick = 0, 1, 0, 1
        self.instance = None
        self.root = self.receive(0, 'root', 'observe', 1, 0, 1, 0)

    def send(self, op, n=0, parent=None, *, args=None, expected='ok'):
        self.serial += 1
        token = secrets.token_hex(12)
        if op == 'restore':
            (self.folder/f'load-{self.serial}').write_bytes(parent.blob)
        pending = self.folder/'pending'
        args = (self.serial, op, self.generation, self.version, self.tick,
                *(args or (n, 0, 0)), token)
        pending.write_text(' '.join(map(str, args)))
        pending.rename(self.folder/f'request-{self.serial}')
        if op == 'restore':
            self.generation += 1
            self.version, self.tick = 0, parent.row['tick']
        self.version += n + int(op in ('plant', 'shovel') and expected == 'ok')
        self.tick += n
        return self.serial, token, op, self.generation, self.version, self.tick, n, expected

    def receive(self, seq, token, op, gen, version, tick, n, expected='ok'):
        path = self.folder/f'reply-{seq}'
        deadline = time.monotonic() + 100
        while not path.exists():
            check(self.proc.poll() is None and time.monotonic() < deadline, 'worker stalled')
            time.sleep(.001)
        lines = path.read_bytes().splitlines()
        receipt = json.loads(lines.pop())
        if not seq:
            self.instance = receipt['instance']
        check(self.instance and receipt['instance'] == self.instance and receipt['seq'] == seq
              and receipt['request_id'] == token and receipt['generation'] == gen
              and receipt['version'] == version and receipt['executed_ticks'] == n
              and receipt['handle'] == (seq if op == 'capture' else 0)
              and receipt['worker_us'] >= 0 and receipt['code'] == expected
              and not receipt['blocked'] and receipt['ui'] == 3, f'receipt {seq}')
        check(len(lines) == max(n, 1), 'row count')
        for i, line in enumerate(lines):
            row = json.loads(line)
            check(row['tick'] == tick-len(lines)+i+1 and row['event'] == op
                  and row['n'] == (i+1 if n else 0), f'row {seq}')
        blob = None
        if expected == 'ok' and op in ('capture', 'observe', 'plant', 'shovel'):
            check(receipt['snapshot'] == 'ready', 'save')
            saved = self.folder/f'save-{seq}'
            blob = saved.read_bytes()
            saved.unlink()
            length, owners = struct.unpack_from('<II', blob, 4)
            expected_size = 32 + 624*4 + SIDE.size + owners*9 + (24 if self.extended else 0)
            if self.extended:
                check(blob[expected_size-24:expected_size-20] == b'FX01', 'missing FX01')
            if self.relocated:
                check(blob[expected_size:expected_size+4] == b'RF01', 'missing RF01')
                expected_size += RF.size
            check(length == receipt['bytes'] and len(blob) == expected_size + length, 'save size')
            if not seq:
                (self.folder/'root.pvz').write_bytes(blob)
            if op == 'capture':
                check(receipt['bytes'] > 0, 'empty capture')
        else:
            check(receipt['bytes'] == 0 and 'snapshot' not in receipt, 'unexpected save')
        if op == 'restore':
            (self.folder/f'load-{seq}').unlink()
        # Keep every reply (including transport fields) in the private folder.
        return row, receipt, blob

    def frames(self, count, parent=None, **boundary):
        if parent:
            yield frame(self.receive(*self.send('restore', parent=parent)),
                        self.receive(*self.send('capture')), **boundary)
        # Queue a bounded number of requests within a run to avoid polling
        # sleeps. Never queue across a handoff. Validate each individual reply.
        while count:
            size = min(48, count)
            batch = [(self.send('advance', 1), self.send('capture')) for _ in range(size)]
            for step, capture in batch:
                yield frame(self.receive(*step), self.receive(*capture), **boundary)
            count -= size


@dataclass
class Frame:
    row: dict
    receipt: dict
    blob: bytes
    envelope: bytes
    identities: dict
    resolved: tuple
    bindings: tuple = ()


def frame(action, capture, *, expected_scene=3, rounds_expected=24):
    row, reply, _ = action
    saved, _, blob = capture
    check(dict(row, event='capture', n=0) == saved, 'capture changed state')
    magic, length, owners, scene, tick, wave, sun, rounds = struct.unpack_from('<4sII5i', blob)
    check(magic == b'PVZ1' and (scene, tick, wave, sun, rounds)
          == (expected_scene, row['tick'], row['wave'], row['sun'], rounds_expected), 'boundary')
    mt = struct.unpack_from('<624I', blob, 32)
    side = SIDE.unpack_from(blob, 32+4*624)
    check(''.join(f'{x:08x}' for x in mt) == row['mt']
          and side[:6] == tuple(row[k] for k in ('cursor', 'crt', 'mj', 'app', 'x87', 'mxcsr'))
          and list(side[6:13]) == row['poolKeys'], 'side state')
    pos = 32+4*624+SIDE.size+9*owners
    if blob[pos:pos+4] == b'FX01':
        check(all(0 < k <= 65535 for k in struct.unpack_from('<5I', blob, pos+4)), 'effect keys')
        pos += 24
    side_end = pos
    bindings = ()
    if blob[pos:pos+4] == b'RF01':
        bindings = binding_roles(blob)
        pos += RF.size
    check(pos+length == len(blob) and struct.unpack_from('<I', blob, pos)[0] == 0x57b0-0x164,
          'envelope size')
    envelope = blob[:side_end]
    identities, resolved = pool_state(blob, pos)
    # Transport fields are checked against the request above, not against
    # the other process's unrelated sequence, timer or session identity.
    business = {k: v for k, v in reply.items() if k not in
                ('seq', 'instance', 'request_id', 'worker_us', 'handle', 'generation', 'version')}
    return Frame(row, business, blob, envelope, identities, resolved, bindings)


def pool_state(blob, pos):
    """Read all twelve DataArray headers, slot IDs (including free links) and plant bindings."""
    pos += 4+0x57b0-0x164
    identities = {}
    for name in POOLS:
        head, limit, used, size = struct.unpack_from('<4I', blob, pos)
        pos += 16
        check(head <= limit <= 65535 and used <= limit and pos+size <= len(blob)
              and (size == 0 if not limit else size % limit == 0 and size >= limit*4), name)
        stride = size // max(1, limit)
        end = 8 if name == 'items' else 4
        ids = tuple(struct.unpack_from('<I', blob, pos+(i+1)*stride-end)[0] for i in range(limit))
        identities[name] = (head, limit, used, size, ids)
        if name == 'plants':
            check(stride == 332, 'plant layout')
            refs = [struct.unpack_from('<I', blob, pos+i*stride+0x8c)[0]
                    for i, ident in enumerate(ids) if ident >> 16]
        if name == 'systems':
            resolved = tuple(bool(ref >> 16) and ref in ids for ref in refs)
        pos += size
    return identities, resolved


class Trial:
    def __init__(self, name, store):
        self.name, self.store = name, store
        self.first = {}
        self.compared = self.loads = self.raw = 0
        self.first_byte = None

    def compare(self, expected, actual, load=False):
        tick = expected.row['tick']
        self.compared += 1
        self.loads += int(load)
        prefix = 'readback.' if load else ''
        if self.store is not None:
            self.store.writestr(f'{self.name}/{prefix}{tick}', actual.blob)
        if expected.blob != actual.blob:
            self.raw += 1
            if self.first_byte is None:
                offset = next((i for i, (x, y) in enumerate(zip(expected.blob, actual.blob))
                               if x != y), min(len(expected.blob), len(actual.blob)))
                self.first_byte = dict(tick=tick, offset=offset, readback=load)
        row = dict(expected.row, event='restore', n=0) if load else expected.row
        for key in row.keys() | actual.row.keys():
            if key not in row or key not in actual.row or row[key] != actual.row[key]:
                self.first.setdefault(prefix+key, tick)
        if not load and expected.receipt != actual.receipt:
            self.first.setdefault('receipt', tick)
        for key, left, right in [('length', len(expected.blob), len(actual.blob)),
                                 ('envelope', expected.envelope, actual.envelope),
                                 ('plant_binding', expected.resolved, actual.resolved),
                                 ('slot_roles', expected.bindings, actual.bindings),
                                 *[('ids.'+k, v, actual.identities[k])
                                   for k, v in expected.identities.items()]]:
            if left != right:
                self.first.setdefault(prefix+key, tick)

    def result(self):
        return dict(name=self.name, compared=self.compared, loads=self.loads, first=self.first,
                    raw_mismatches=self.raw, first_byte=self.first_byte)


def schedule(seed, span):
    rng = random.Random(seed)
    side = rng.randrange(2)
    left = STEPS
    while left:
        count = rng.randint(1, min(span, left))
        yield side, count
        left -= count
        side ^= 1


def exercise(boxes, store, single):
    a, b = boxes
    check(a.instance != b.instance, 'identical instances')
    if single:
        # One checkout. Both inputs are produced by these fresh instances.
        a.receive(*a.send('advance', 1168))
        b.receive(*b.send('advance', single-1))
        capture = a.receive(*a.send('capture'))
        parent = frame(capture, capture)
        store.writestr('parent/1169', parent.blob)
        trial = Trial('single', store)
        run = b.frames(85, parent)
        trial.compare(parent, next(run), load=True)
        for ref, actual in zip(a.frames(85), run, strict=True):
            store.writestr(f"reference/{ref.row['tick']}", ref.blob)
            trial.compare(ref, actual)
        yield trial.result()
        return

    # Two independent, uninterrupted controls. No restores until both end.
    trial = Trial('continuous', store)
    ref = [frame(a.root, a.receive(*a.send('capture'))), *a.frames(STEPS)]
    second = frame(b.root, b.receive(*b.send('capture')))
    check(ref[0].blob == a.root[2] and second.blob == b.root[2], 'root capture changed bytes')
    trial.compare(ref[0], second)
    for entry in ref:
        store.writestr(f"reference/{entry.row['tick']}", entry.blob)
    for entry, actual in zip(ref[1:], b.frames(STEPS), strict=True):
        trial.compare(entry, actual)
    yield trial.result()
    for seed, span in [(139, 49), (241, 23)]:
        runs = list(schedule(seed, span))
        for mode in ('direct', 'inverse', 'selfA', 'selfB'):
            trial = Trial(f'{seed}-{span}-{mode}', store)
            current = ref[0]
            index = 0
            for side, count in runs:
                target = dict(direct=side, inverse=1-side, selfA=0, selfB=1)[mode]
                steps = boxes[target].frames(count, current)
                trial.compare(current, next(steps), load=True)
                for current in steps:
                    index += 1
                    trial.compare(ref[index], current)
            check(index == STEPS, 'schedule')
            if mode in ('direct', 'inverse'):
                trial.compare(current, next(boxes[1-target].frames(0, current)), load=True)
            yield trial.result()


def verdict(trials):
    if any(t['first'] for t in trials):
        return 'failed', 'different', 1
    if any(t['raw_mismatches'] for t in trials):
        return 'passed', 'incomparable', 2
    return 'passed', 'equal', 0


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('game', type=Path)
    cli.add_argument('private', type=Path, help='fresh private directory outside the checkout')
    cli.add_argument('--kit', type=Path, help='trusted local kit, omit to reproduce stock')
    cli.add_argument('--rc2', action='store_true', help='run on the stock RC2 image')
    cli.add_argument('--single', type=int, metavar='RECEIVER_TICK',
                     help='one restore at 1169 and 85 steps, use 1046 to reproduce the collision')
    args = cli.parse_args()
    if args.single is not None:
        check(2 <= args.single <= 1169, 'invalid receiver tick')
    folder = args.private.resolve()
    check(not folder.is_relative_to(ROOT), 'use a private directory')
    folder.mkdir(mode=0o700)
    mount = candidate(args.kit, folder)
    scenario = folder/'scenario'
    Scenario(dict(mode=14, start_flags=48, sun=8000, deck=[14, 63, 15, 2, 20, 30, 16, 8, 27, 17],
                  layout=[[r, 9, 42, int(r in (3, 4)), 1] for r in range(1,7)])).write(scenario)
    game = args.game.resolve(strict=True)
    image = RC2 if args.rc2 else IMAGE
    with (worker(game, scenario, folder/'A', mount, image=image) as a,
          worker(game, scenario, folder/'B', mount, image=image) as b):
        with ZipFile(folder/'snapshots.zip', 'x', ZIP_DEFLATED, compresslevel=1) as store:
            trials = list(exercise([a, b], store, args.single))
    regression, full, code = verdict(trials)
    report = dict(receiver_tick=args.single, image=image, build='kit' if mount else 'stock', trials=trials,
                  regression=regression, full_snapshot=full)
    text = json.dumps(report, indent=2)
    (folder/'report.json').write_text(text+'\n')
    print(text)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
