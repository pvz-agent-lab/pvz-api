"""A client resolves files. The daemon receives bounded data, never a client path."""
import base64
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import struct

from .protocol import MAX_BYTES, digest, encode

_MAX_MANIFEST = 16384
_MAX_SAVE = (MAX_BYTES - _MAX_MANIFEST) // 4 * 3
_COLUMNS = ['row', 'col', 'plant', 'lily_pad', 'pumpkin']


class ScenarioError(ValueError):
    """Rejected before publishing a playable session."""


def _require(condition, message):
    if not condition:
        raise ScenarioError(message)


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _validate(spec, save):
    _require(isinstance(spec, dict), 'expected a scenario object')
    fields = {'id', 'profile', 'mode', 'deck', 'waves', 'start_flags', 'sun'}
    fields.update({'sha256'} if save is not None else {'layout', 'columns'})
    _require(not set(spec) - fields, 'unexpected scenario field')
    for key in ('id', 'profile'):
        if key in spec:
            value = spec[key]
            _require(isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable(),
                     f'invalid scenario {key}')
    mode = spec.get('mode')
    _require(_integer(mode, 11, 15), 'mode must be an Endless game ID (11..15)')
    rows = 6 if mode in (13, 14) else 5
    _require(_integer(spec.get('waves', 20), 20, 20), 'only 20-wave starts are supported')
    deck = spec.get('deck')
    _require(isinstance(deck, list) and len(deck) == 10 and all(
        _integer(c, 0, 47) or _integer(c, 49, 88) for c in deck)
        and len(set(deck)) == 10 and sum(c >= 49 for c in deck) <= 1,
        'expected ten distinct cards (0..47, at most one imitator 49..88)')
    if save is None or 'start_flags' in spec:
        flags = spec.get('start_flags')
        _require(_integer(flags, 0, 2**31 - 2) and flags % 2 == 0, 'invalid start_flags')
    if save is None or 'sun' in spec:
        _require(_integer(spec.get('sun'), 0, 9990), 'invalid sun')
    if save is not None:
        _require(0x5660 <= len(save) <= _MAX_SAVE and
                 save.startswith(bytes.fromhex('0c000000addeedfe02000000a8f6efb74c560000')) and
                 save.endswith(bytes.fromhex('addeedfe')), 'bad EN 1051 save framing')
        _require(hashlib.sha256(save).hexdigest() == spec.get('sha256'), 'save SHA-256 mismatch')
        # EN 1051 serializes Board+0x164 starting at file byte 0x14. In a
        # battle save the card chooser is gone even if wave is still zero.
        scene, sun, total, tick, wave = struct.unpack_from('<i16xiii16xi', save, 0x53fc)
        _require(tick == wave == 0 and total == 20, 'not_a_card_selection_save')
        _require(scene == mode - 11 and sun == spec.get('sun', sun), 'root_mismatch')
        return
    _require(spec.get('columns', _COLUMNS) == _COLUMNS, 'unknown layout columns')
    layout = spec.get('layout')
    _require(isinstance(layout, list) and len(layout) <= rows * 9, 'invalid layout')
    positions = set()
    for tile in layout:
        _require(isinstance(tile, list) and len(tile) == 5 and all(type(v) is int for v in tile),
                 'each layout tile must contain five integers')
        r, c, plant, pad, shell = tile
        _require(1 <= r <= rows and 1 <= c <= 9 and 0 <= plant <= 47 and
                 pad in (0, 1) and shell in (0, 1), 'invalid tile')
        _require((r, c) not in positions, 'duplicate tile')
        positions.add((r, c))
        _require(not pad or (rows == 6 and r in (3, 4) and plant != 16), 'invalid lily pad')
        _require(not shell or plant != 30, 'duplicate pumpkin')


@dataclass(frozen=True)
class Scenario:
    spec: dict
    save: bytes | None = None

    def __post_init__(self):
        _validate(self.spec, self.save)

    @property
    def identity(self):
        info = dict(mode=self.spec['mode'], source='layout' if self.save is None else 'save',
                    sha256=digest(self.spec))
        if 'id' in self.spec:
            info['id'] = self.spec['id']
        if self.save is not None:
            info['save_sha256'] = self.spec['sha256']
        return info

    def wire(self):
        wire = dict(self.spec)
        if self.save is not None:
            wire['save_base64'] = base64.b64encode(self.save).decode('ascii')
        return wire

    @classmethod
    def from_wire(cls, value):
        _require(isinstance(value, dict), 'invalid scenario')
        fields = dict(value)
        save = None
        if 'save_base64' in fields:
            data = fields.pop('save_base64')
            _require(isinstance(data, str), 'save must be base64 text')
            try:
                save = base64.b64decode(data, validate=True)
            except ValueError as exc:
                raise ScenarioError('invalid save encoding') from exc
        return cls(fields, save)

    def write(self, folder):
        """Materialize an immutable per-session input, outside the build cache."""
        folder.mkdir(mode=0o700)
        s = self.spec
        layout = s.get('layout', [])
        header = (1, s['mode'], s.get('start_flags', -1), s.get('sun', -1),
                  len(layout) if self.save is None else -1)
        lines = [' '.join(map(str, line)) for line in (header, s['deck'], *layout)]
        (folder/'root.txt').write_text('\n'.join(lines) + '\n', encoding='ascii')
        # Originals may disappear after creation. A private copy has a relative
        # reference to its own immutable payload and can itself be replayed.
        manifest = dict(s, save='game.dat') if self.save is not None else s
        (folder/'manifest.json').write_bytes(encode(manifest) + b'\n')
        if self.save is not None:
            (folder/'game.dat').write_bytes(self.save)

    def verify_root(self, receipt, row):
        mode = self.spec['mode']
        if 'zombie_types' in receipt or 'preview_only_types' in receipt:
            groups = [receipt.get(key) for key in ('zombie_types','preview_only_types')]
            for ids in groups:
                _require(isinstance(ids, list) and all(_integer(i, 0, 32) for i in ids)
                         and ids == sorted(set(ids)), 'invalid chooser zombie types')
            _require(set(groups[0]).isdisjoint(groups[1]), 'ambiguous chooser zombie types')
        _require(receipt.get('code') == 'ok' and receipt.get('mode') == mode
                 and receipt.get('scene') == mode - 11
                 and receipt.get('rows') == (6 if mode in (13, 14) else 5)
                 and row and row['ui'] == 3 and row['wave'] == 0
                 and row['sun'] == receipt['sun']
                 and self.spec.get('start_flags', receipt['flags']) == receipt['flags']
                 and self.spec.get('sun', row['sun']) == row['sun'], 'unexpected battle root')
        deck = [49+c[1] if c[0] == 48 else c[0] for c in row['cards']]
        _require(deck == self.spec['deck'], 'unexpected initial deck')
        if self.save is None:
            expected = []
            for r, c, kind, pad, shell in self.spec['layout']:
                expected.append((r, c, kind))
                if pad:
                    expected.append((r, c, 16))
                if shell:
                    expected.append((r, c, 30))
            actual = [(p[1], p[2], p[3]) for p in row['plants'] if not p[9]]
            _require(sorted(expected) == sorted(actual), 'unexpected initial layout')


def _read(path, limit):
    _require(path.is_file(), 'scenario input is not a regular file')
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    _require(len(data) <= limit, f'scenario input exceeds {limit} bytes')
    return data


def load_scenario(path):
    """Read a local manifest. Save references must stay in the manifest's directory."""
    try:
        path = Path(path).resolve(strict=True)
        spec = json.loads(_read(path, _MAX_MANIFEST))
        _require(isinstance(spec, dict), 'expected a scenario object')
        save = None
        if 'save' in spec:
            ref = spec.pop('save')
            _require(isinstance(ref, str) and ref and not Path(ref).is_absolute(),
                     'save must be a relative path')
            file = (path.parent / ref).resolve(strict=True)
            _require(file.is_relative_to(path.parent), 'save escapes scenario directory')
            save = _read(file, _MAX_SAVE)
        return Scenario(spec, save)
    except (ValueError, OSError, RuntimeError, TypeError) as exc:
        raise ScenarioError(str(exc)) from exc


def load_save(path, mode, deck):
    """A direct local save with explicit runtime options and computed identity."""
    try:
        data = _read(Path(path), _MAX_SAVE)
    except OSError as exc:
        raise ScenarioError(str(exc)) from exc
    return Scenario(dict(mode=mode, deck=deck, sha256=hashlib.sha256(data).hexdigest()), data)
