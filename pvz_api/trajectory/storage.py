"""Sealed v0.1 gzip JSON Lines, with one ordered line per branch or operation."""
from dataclasses import dataclass
import gzip
import hashlib
import json
from pathlib import Path
import zlib

from .model import FrameRef, RecordingError, Transition, identifier, require


FORMAT = 'pvz-trajectory/0.1'
TERMINAL_PHASE = {'game_lost': 'lost', 'round_complete': 'round_complete'}


def encode(row):
    return (json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(',', ':'),
                       sort_keys=True) + '\n').encode('utf8')


def reference(obj):
    if obj is None:
        return None
    return FrameRef(obj['record_id'], obj['segment_id'], obj['boundary_index'])


def _names(items):
    return isinstance(items, list) and all(map(identifier, items)) and len(set(items)) == len(items)


_OBJECTS = {
    'items': (('id', 'type'), 'collecting'),
    'grid_items': (('id', 'type', 'row', 'col', 'value'), None),
    'cards': (('slot', 'type', 'imitator', 'counter', 'limit'), 'usable'),
    'plants': (('id', 'row', 'col', 'type', 'hp'), 'crushed'),
    'zombies': (('id', 'lane', 'type', 'hp', 'state', 'freeze', 'slow'), None),
}


def _validate_state(state, fields, where):
    require(isinstance(state, dict) and state.keys() <= fields, f'{where}: undeclared state')
    for name in ('wave', 'sun', 'refresh', 'mower_count'):
        if name in state:
            require(type(state[name]) is int, f'{where}: {name}')
    for name, (keys, flag) in _OBJECTS.items():
        if name not in state:
            continue
        require(isinstance(state[name], list), f'{where}: {name} must be an array')
        seen = set()
        for entity in state[name]:
            if (not isinstance(entity, dict) or any(type(entity.get(k)) is not int for k in keys)
                    or (flag and type(entity.get(flag)) is not bool) or entity[keys[0]] in seen):
                raise RecordingError('corrupt', f'{where}: malformed or duplicate {name} entry')
            seen.add(entity[keys[0]])


@dataclass
class _Segment:
    transition: Transition
    ticks: list
    packed: bytes | None

    def rows(self):
        return json.loads(zlib.decompress(self.packed))['frames']


@dataclass
class _Branch:
    parent: FrameRef | None
    tip: FrameRef | None
    evidence: dict


class _Index:
    """The writer and reader enforce the same ordering and parent rules."""

    def __init__(self, header):
        require(header['kind'] == 'header', 'expected header')
        if header['format'] != FORMAT:
            raise RecordingError('unsupported_version', header['format'])
        require(header['time_unit'] == 'cs' and header['sampling'] == 'after_operation',
                'unsupported clock or sampling stage')
        require(identifier(header['record_id']), 'missing record ID')
        for field in ('build', 'root', 'metadata', 'coverage'):
            require(isinstance(header[field], dict), field)
        require(header['build'] and header['root'], 'need build and starting point')
        for name in ('state', 'events'):
            require(_names(header['coverage'][name]), f'invalid coverage.{name}')
        self.header = header
        self.fields = set(header['coverage']['state'])
        self.branches = {}
        self.segments = {}

    def resolve(self, ref):
        require(isinstance(ref, FrameRef) and ref.record_id == self.header['record_id'],
                f'foreign reference {ref}')
        seg = self.segments.get(ref.segment_id)
        require(seg and ref.boundary_index <= len(seg.ticks), f'unknown boundary {ref}')
        return seg

    def branch(self, row):
        name, parent = row['branch_id'], reference(row['parent'])
        require(identifier(name) and name not in self.branches, f'invalid branch {name}')
        require(isinstance(row['evidence'], dict), 'branch evidence')
        if parent is None:
            if self.branches:
                external = row['evidence'].get('external_root')
                checkout = row['evidence'].get('checkout')
                require(isinstance(external, dict) and isinstance(checkout, dict)
                        and type(external.get('seq')) is int and external['seq'] >= 0
                        and isinstance(external.get('source_session_sha256'), str)
                        and len(external['source_session_sha256']) == 64
                        and isinstance(external.get('state_hash'), str)
                        and external['state_hash'] == checkout.get('state_hash'),
                        'additional root needs external provenance')
        else:
            self.resolve(parent)
        self.branches[name] = _Branch(parent, parent, row['evidence'])

    def segment(self, row, raw, *, reading=False):
        name, sid = row['branch_id'], row['segment_id']
        require(identifier(sid) and sid not in self.segments, f'invalid segment {sid}')
        require(name in self.branches, f'unknown branch {name}')
        branch = self.branches[name]
        before = reference(row['before'])
        require(before == branch.tip, f'{sid}: stale previous boundary')
        tick = None
        if before is not None:
            prev = self.resolve(before)
            require(prev.transition.outcome not in TERMINAL_PHASE or before != prev.transition.after,
                    f'{sid}: cannot continue a terminal boundary')
            tick = prev.ticks[before.boundary_index - 1]

        if before is None and 'external_root' in branch.evidence:
            require(row['receipt'] == branch.evidence.get('checkout'), 'external checkout mismatch')
        op, params = row['op'], row['params']
        frames, count, outcome = row['frames'], row['executed_ticks'], row['outcome']
        require(op in ('root', 'advance', 'commit.plant', 'commit.shovel-shell', 'commit.shovel', 'commit.collect')
                and (op == 'root') == (before is None), f'{sid}: invalid operation')
        require(isinstance(params, dict) and isinstance(row['receipt'], dict), f'{sid}: metadata')
        require(isinstance(frames, list) and frames and type(count) is int, f'{sid}: no frames')
        if op == 'advance':
            plan = params.get('ticks')
            require(type(plan) is int and 0 < count == len(frames) <= plan
                    and (outcome in TERMINAL_PHASE or outcome == 'partial' or outcome == 'ok' and plan == count)
                    and (outcome != 'partial' or count < plan), f'{sid}: advance length or outcome')
            if outcome == 'round_complete':
                proof = row['receipt']
                start = proof.get('previous_flags')
                require(type(start) is int and start >= 0 and start % 2 == 0
                        and type(proof.get('flags')) is int and proof['flags'] == start + 2
                        and proof.get('ui') == 2 and frames[-1]['state'].get('wave', 0) == 0,
                        f'{sid}: invalid round completion evidence')
        else:
            require(count == 0 and len(frames) == 1 and outcome == 'ok', f'{sid}: single boundary')
            if op == 'commit.shovel':
                require(type(params.get('plant_id')) is int and 0 < params['plant_id'] <= 0xffffffff,
                        f'{sid}: plant_id')
            elif op == 'commit.collect':
                require(type(params.get('item_id')) is int and 0 < params['item_id'] <= 0xffffffff,
                        f'{sid}: item_id')
            elif op.startswith('commit.'):
                for key in (('row', 'col', 'slot') if op == 'commit.plant' else ('row', 'col')):
                    require(type(params.get(key)) is int and params[key] >= 1, f'{sid}: {key}')

        ticks = []
        channels = self.header['coverage']['events']
        for index, frame in enumerate(frames, 1):
            current = frame['tick']
            phase = TERMINAL_PHASE.get(outcome, 'fight') if index == count else 'fight'
            require(type(current) is int and current >= 0
                    and frame.get('phase', 'fight') == phase,
                    f'{sid}/{index}: invalid phase or clock')
            if tick is not None:
                delta = current - tick
                require(delta == int(op == 'advance') or phase == 'lost' and delta == 0,
                        f'{sid}/{index}: discontinuous clock, use an explicit sampling gap')
            _validate_state(frame['state'], self.fields, f'{sid}/{index}')
            events = frame.get('events', [])
            require(isinstance(events, list) and all(
                isinstance(e, dict) and e.get('kind') in channels and isinstance(e.get('data'), dict)
                for e in events), f'{sid}/{index}: event channel')
            missing = frame.get('missing_events', [])
            require(_names(missing) and set(missing).issubset(channels), f'{sid}/{index}: event gaps')
            require('events' in frame or len(missing) == len(channels),
                    f'{sid}/{index}: event coverage unspecified')
            ticks.append(current)
            tick = current
        after = FrameRef(self.header['record_id'], sid, len(frames))
        tr = Transition(sid, name, before, after, op, params, count, outcome,
                        row['receipt'], hashlib.sha256(raw).hexdigest())
        # Retain a compact snapshot of the checked bytes, never reopen mutable input.
        self.segments[sid] = _Segment(tr, ticks, zlib.compress(raw, 1) if reading else None)
        branch.tip = after
        return after

    def finish(self):
        require(self.segments, 'recording has no root frame')


class Writer:
    """Create a new file exclusively. Only a complete final seal makes it readable."""

    def __init__(self, path, *, record_id, build, root, coverage, metadata=None):
        header = dict(seq=0, kind='header', format=FORMAT, record_id=record_id, build=build,
                      root=root, coverage=coverage, time_unit='cs', sampling='after_operation',
                      metadata=metadata or {})
        raw = encode(header)
        self._index = _Index(json.loads(raw))
        self._file = Path(path).open('xb')
        self._stream = gzip.GzipFile(filename='', mode='wb', fileobj=self._file,
                                     mtime=0, compresslevel=6)
        self._digest = hashlib.sha256()
        self._seq = 0
        self._write(raw)

    def _write(self, raw):
        try:
            self._stream.write(raw)
        except BaseException:
            self.abort()
            raise
        self._digest.update(raw)
        self._seq += 1

    def _check_open(self):
        if self._file.closed:
            raise ValueError('writer is closed')

    def branch(self, branch_id, *, parent=None, evidence=None):
        self._check_open()
        row = dict(seq=self._seq, kind='branch', branch_id=branch_id,
                   parent=parent.as_dict() if parent is not None else None, evidence=evidence or {})
        raw = encode(row)
        self._index.branch(json.loads(raw))
        self._write(raw)

    def append(self, branch_id, segment_id, *, op, frames, params=None, executed_ticks=0,
               outcome='ok', receipt=None, expected_tip=...):
        self._check_open()
        branch = self._index.branches[branch_id]
        if expected_tip is not ... and expected_tip != branch.tip:
            raise RecordingError('stale_tip', branch_id)
        row = dict(seq=self._seq, kind='segment', branch_id=branch_id, segment_id=segment_id,
                   before=branch.tip.as_dict() if branch.tip else None, op=op, params=params or {},
                   frames=list(frames), executed_ticks=executed_ticks, outcome=outcome,
                   receipt=receipt or {})
        raw = encode(row)
        ref = self._index.segment(row, raw)
        self._write(raw)
        return ref

    def seal(self):
        self._check_open()
        try:
            self._index.finish()
            self._write(encode(dict(seq=self._seq, kind='seal', sha256=self._digest.hexdigest())))
        finally:
            self.abort()

    def abort(self):
        try:
            self._stream.close()
        finally:
            self._file.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self._file.closed:
            if exc_type is None:
                self.seal()
            else:
                self.abort()


def read_index(path):
    index = None
    digest = hashlib.sha256()
    seq = 0
    try:
        with gzip.open(path, 'rb') as stream:
            for seq, raw in enumerate(stream):
                if not raw.endswith(b'\n'):
                    raise RecordingError('truncated', f'line {seq}')
                row = json.loads(raw)
                require(isinstance(row, dict) and type(row['seq']) is int, f'line {seq}')
                if row['seq'] > seq:
                    raise RecordingError('missing_segment', f'expected line {seq}, got {row["seq"]}')
                require(row['seq'] == seq, f'out of order at line {seq}')
                if seq == 0:
                    index = _Index(row)
                elif row['kind'] == 'branch':
                    index.branch(row)
                elif row['kind'] == 'segment':
                    index.segment(row, raw, reading=True)
                elif row['kind'] == 'seal':
                    require(not stream.read(1), 'data after seal')
                    require(row['sha256'] == digest.hexdigest(), 'seal checksum mismatch')
                    index.finish()
                    return index
                else:
                    raise RecordingError('unsupported_version', f'line {seq}: {row["kind"]}')
                digest.update(raw)
    except RecordingError:
        raise
    except EOFError as exc:
        raise RecordingError('truncated', f'gzip near line {seq}') from exc
    except (gzip.BadGzipFile, zlib.error, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RecordingError('corrupt', f'line {seq}: {exc}') from exc
    raise RecordingError('unsealed', 'missing final seal')
