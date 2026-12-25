"""Export a closed interval of an archived EN 1051 native session, offline."""
import argparse
from contextlib import closing
import gzip
import hashlib
from itertools import islice
import json
from pathlib import Path
import re
import sqlite3
import struct

from ..protocol import digest, snapshot_hash
from . import Writer


_EVENTS = {
    'session.create': 'observe', 'advance': 'advance', 'commit.plant': 'plant',
    'commit.shovel': 'shovel_plant', 'commit.collect': 'collect', 'commit.shovel-shell': 'shovel', 'checkpoint.capture': 'capture',
    'commit.retry': 'capture', 'checkpoint.release': 'release', 'checkout': 'restore',
}
# Only pre-action refusals from the native bridge can be certified as no-ops.
# Unexpected codes, partial updates and unresolved requests still stop sealing.
_REFUSALS = {
    'commit.shovel': {'plant_missing', 'unsupported_plant', 'ambiguous_plant'},
    'commit.collect': {'already_collected', 'item_missing', 'unsupported_item'},
    'commit.plant': {'card_unavailable', 'invalid_target', 'unsupported_card', 'invalid_action'},
    'commit.shovel-shell': {'no_pumpkin', 'invalid_action'},
    'checkpoint.capture': {'checkpoint_limit'},
}


def _refused(event):
    return event['native']['code'] in _REFUSALS.get(event['op'], ())


def _coord(bits):
    return struct.unpack('<f', struct.pack('<I', bits))[0]


def _project(row):
    """A whitelist. Never pass RNG, worker identity or arbitrary native fields through."""
    state = {
        'wave': row['wave'], 'refresh': row['refresh'], 'sun': row['sun'],
        'cards': [dict(slot=i, type=c[0], imitator=c[1], counter=c[2], limit=c[3],
                       usable=bool(c[4])) for i, c in enumerate(row['cards'], 1)],
        'plants': [dict(id=p[0], row=p[1], col=p[2], type=p[3], hp=p[4],
                        crushed=bool(p[9])) for p in row['plants']],
        'zombies': [dict(id=z[0], lane=z[1], type=z[2], hp=z[6], state=z[9],
                         freeze=z[11], slow=z[12]) for z in row['zombies']],
    }
    for c, card in zip(row['cards'], state['cards']):
        if len(c) >= 7:
            card.update(ready=bool(c[4]), usable=bool(c[6]))
            if c[5] >= 0:
                card.update(cost=c[5], affordable=row['sun'] >= c[5])
    for z, zombie in zip(row['zombies'], state['zombies']):
        if len(z) >= 15:
            zombie.update(x=_coord(z[3]), armor1_hp=z[7], armor2_hp=z[8],
                          immobilized=z[13], eating=bool(z[14]))
    if 'items' in row:
        state['items'] = [dict(id=i, type=k, x=_coord(x), y=_coord(y), collecting=bool(c))
                          for i,k,x,y,c in row['items']]
    if 'grid_items' in row:
        state['grid_items'] = [dict(id=i, type=k, row=r, col=c, value=v)
                               for i,k,r,c,v in row['grid_items']]
        state['mower_count'] = row['mower_count']
    return dict(tick=row['tick'], phase={2:'round_complete', 3:'fight', 4:'lost'}[row['ui']], state=state)


def _reply(db, event):
    """The capture handle in events.jsonl alone is not the checkout checkpoint ID."""
    found = db.execute(
        'SELECT status,response FROM requests WHERE id=? AND operation=? AND session_id=?',
        (event['request_id'], event['op'], event['session_id'])).fetchone()
    if not found or not found[1]:
        raise ValueError('missing journal response')
    status, response = found
    reply = json.loads(response)
    native = event['native']
    lost = native['code'] == 'game_lost'
    refused = _refused(event)
    success = native['code'] in ('ok', 'round_complete')
    save_failed = (success and reply.get('error') == 'checkpoint_save_failed'
                   and reply.get('checkpoint_saved') is False
                   and (event['op'] in ('session.create', 'checkpoint.capture', 'commit.retry')
                        or event['op'].startswith('commit.') and reply.get('action_applied') is True))
    if (not (success or lost or refused) or reply.get('unknown', False) is not False
            or status != ('succeeded' if success and not save_failed else 'failed')
            or reply['ok'] is not (success and not save_failed)
            or (refused and (reply.get('error') != native['code']
                             or native.get('request_id') != event['request_id']
                             or native.get('blocked') is not False
                             or native['executed_ticks'] != 0))
            or (lost and (event['op'] != 'advance' or reply.get('error') != 'game_lost'
                          or reply.get('unknown') is not False))
            or (native['code']=='round_complete' and
                (event['op']!='advance' or reply.get('outcome')!='round_complete'
                 or reply.get('unknown') is not False or not native['blocked']
                 or reply.get('flags')!=native['flags']
                 or reply.get('previous_flags')!=native['previous_flags']))
            or any(reply[k] != event[k] for k in ('request_id', 'session_id', 'branch', 'before'))
            or reply['receipt'] != native or reply['boundary'] != event['after']
            or reply['state_hash'] != native['state_hash']):
        raise ValueError(f"native seq {native['seq']}: unsupported or unconfirmed "
                         f"journal response ({status}, {native['code']})")
    return reply


def _trace(folder, event):
    native, after = event['native'], event['after']
    op, count = event['op'], native['frames']
    filename = f"{native['seq']:06d}.jsonl.gz"
    if (native['trace'] != filename or count != max(1, native['executed_ticks'])
            or (op == 'advance') != (native['executed_ticks'] > 0)):
        raise ValueError('invalid native trace reference or length')
    sha = hashlib.sha256()
    frames = []
    with gzip.open(folder / filename, 'rb') as source:
        for n, line in enumerate(source, 1):
            sha.update(line)
            row = json.loads(line)
            terminal = n == count and native['code'] in ('game_lost','round_complete')
            expected = native['code'] if terminal else _EVENTS[op]
            if (row['n'] != (n if op == 'advance' else 0)
                    or row['event'] != expected
                    or row['ui'] != {'game_lost':4, 'round_complete':2}.get(expected, 3)
                    or (expected=='round_complete' and
                        (row.get('previous_flags')!=native['previous_flags']
                         or row.get('flags')!=native['flags'] or row['wave']!=0))):
                raise ValueError('native trace order, event or phase mismatch')
            frames.append(_project(row))
    if len(frames) != count or sha.hexdigest() != native['trace_sha256']:
        raise ValueError('native trace count or hash mismatch')
    if (row['tick'] != after['tick'] or frames[-1]['phase'] != after['phase']
            or row['ui'] != native['ui'] or snapshot_hash(row) != native['state_hash']
            or after['state_version'] != native['version']
            or after['generation'] != native['generation']):
        raise ValueError('native final state mismatch')
    return frames


def _receipt(event):
    native = event['native']
    fields = ('seq', 'trace_sha256', 'state_hash', 'generation', 'version', 'ui', 'code')
    if native['code']=='round_complete':
        fields += ('previous_flags','flags')
    return {**{k: native[k] for k in fields}, 'request_sha256': digest(event['request_id']),
            'source_branch': event['branch']}


def _action(event, before, after):
    """Cross-check the logged parameters against the immediate post-action sample."""
    op, params = event['op'], event['params']
    old, new = event['before'], event['after']
    advance = event['native']['executed_ticks'] if op == 'advance' else 1
    if (new['generation'] != old['generation']
            or new['state_version'] != old['state_version'] + advance):
        raise ValueError('native boundary version mismatch')
    if op == 'advance':
        return {'ticks': params['ticks']}
    if op == 'commit.shovel':
        target = params['plant_id']
        removed = [p for p in before['plants'] if p['id'] == target]
        if (len(removed) != 1 or removed[0]['crushed'] or
                [p for p in before['plants'] if p['id'] != target] != after['plants']):
            raise ValueError('targeted shovel does not match native evidence')
        return dict(plant_id=target)
    if op == 'commit.collect':
        item_id = params['item_id']
        old_items = {v['id']: v for v in before['items']}
        new_items = {v['id']: v for v in after['items']}
        target = old_items.get(item_id)
        if (not target or target['collecting'] or target['type'] not in range(1, 7)
                or new_items != {**old_items, item_id: dict(target, collecting=True)}):
            raise ValueError('collection does not match native evidence')
        return dict(item_id=item_id)
    row, col = params['row'], params['col']
    if op == 'commit.plant':
        slot = params['slot']
        old_ids = {p['id'] for p in before['plants']}
        if (not 1 <= slot <= len(before['cards']) or not before['cards'][slot - 1]['usable']
                or after['cards'][slot - 1]['usable'] or not any(
                    p['id'] not in old_ids and (p['row'], p['col']) == (row, col)
                    and p['type'] == before['cards'][slot - 1]['type'] for p in after['plants'])):
            raise ValueError('plant action does not match native evidence')
        return dict(slot=slot, row=row, col=col)
    remaining = {p['id'] for p in after['plants']}
    if not any((p['row'], p['col'], p['type']) == (row, col, 30)
               and p['id'] not in remaining for p in before['plants']):
        raise ValueError('shovel action does not match native evidence')
    return dict(row=row, col=col)


def _scenario_identity(info):
    """Project immutable provenance only. No caller labels, file paths, deck, seed or save data."""
    if (not isinstance(info, dict) or type(info.get('mode')) is not int
            or info.get('source') not in ('save', 'layout')):
        raise ValueError('invalid scenario identity')
    keys = ['sha256'] + (['save_sha256'] if info['source'] == 'save' else [])
    if any(not isinstance(info.get(k), str) or not re.fullmatch('[0-9a-f]{64}', info[k]) for k in keys):
        raise ValueError('invalid scenario digest')
    return {k: info[k] for k in ['mode', 'source', *keys]}


def _export(writer, folder, db, events, names, scenario):
    checkpoints = {}
    previous = tip = state = None
    for event in events:
        op = event['op']
        reply = _reply(db, event)
        if reply.get('scenario') != scenario:
            raise ValueError('journal scenario mismatch')
        if previous and (event['before'] != previous['after']
                         or (op != 'checkout' and event['branch'] != previous['branch'])):
            raise ValueError('discontinuous native history')
        frames = _trace(folder, event)
        proof = _receipt(event)
        name = names.get(event['branch'], event['branch'])
        if _refused(event):
            if (not previous or event['before'] != event['after']
                    or proof['state_hash'] != previous['native']['state_hash']):
                raise ValueError('rejected request changed state or has no verified parent')
            # Keep the audit proof in the sealed header without adding an
            # action, advancing a tip or creating a checkpoint.
            continue
        if not previous:
            writer.branch(name)
            tip = writer.append(name, f"s{proof['seq']}", op='root', params={},
                                frames=frames, receipt=proof)
        elif op in ('advance', 'commit.plant', 'commit.shovel-shell', 'commit.shovel', 'commit.collect'):
            params = _action(event, state, frames[-1]['state'])
            tip = writer.append(name, f"s{proof['seq']}", op=op, params=params, frames=frames,
                                executed_ticks=event['native']['executed_ticks'],
                                outcome=proof['code'], receipt=proof)
        elif op == 'checkout':
            checkpoint = event['params']['checkpoint']
            if checkpoint not in checkpoints:
                source = reply.get('restore_source') or {}
                if (source.get('session_id') == event['session_id']
                        or not re.fullmatch('[a-f0-9]{32}', source.get('session_id', ''))
                        or source.get('checkpoint') != checkpoint
                        or source.get('state_hash') != proof['state_hash']
                        or source.get('boundary', {}).get('tick') != event['after']['tick']
                        or proof['generation'] != event['before']['generation'] + 1
                        or proof['version'] != 0):
                    raise ValueError('checkout has no captured parent in this window')
                external = dict(source_session_sha256=digest(source['session_id']),
                                seq=source['seq'], state_hash=proof['state_hash'])
                writer.branch(name, evidence=dict(external_root=external, checkout=proof))
                tip = writer.append(name, f"s{proof['seq']}", op='root', frames=frames, receipt=proof)
                state, previous = frames[-1]['state'], event
                continue
            tip, capture = checkpoints[checkpoint]
            if (capture['state_hash'] != proof['state_hash']
                    or proof['generation'] != event['before']['generation'] + 1
                    or proof['version'] != 0):
                raise ValueError('checkout did not reach the captured state')
            writer.branch(name, parent=tip, evidence={'capture': capture, 'checkout': proof})
        elif op not in ('checkpoint.capture', 'checkpoint.release', 'commit.retry'):
            raise ValueError('unexpected operation')
        if op in ('checkpoint.capture', 'checkpoint.release', 'commit.retry'):
            if (event['before'] != event['after']
                    or (previous and proof['state_hash'] != previous['native']['state_hash'])):
                raise ValueError('checkpoint operation changed state')
        if op == 'checkpoint.release':
            checkpoints.pop(event['params']['checkpoint'], None)
        elif (op == 'checkpoint.capture' and reply.get('checkpoint_saved') is not False
              or reply.get('checkpoint_saved') is True):
            key = reply.get('checkpoint')
            if not key or key in checkpoints:
                raise ValueError('missing or duplicate capture ID')
            checkpoints[key] = (tip, proof)
        state, previous = frames[-1]['state'], event


def export_native(folder, path, *, record_id, first=0, last=None, branch_names=None):
    """Read sessions/<id> and its run journal. Endpoints are inclusive native seq values."""
    folder = Path(folder)
    profile = json.loads((folder / 'profile.json').read_text(encoding='utf-8'))
    if first < 0 or (last is not None and last < first):
        raise ValueError('invalid native window')
    with (folder / 'events.jsonl').open(encoding='utf-8') as log:
        events = [json.loads(line) for line in islice(log, first, None if last is None else last + 1)]
    if not events or (last is not None and len(events) != last - first + 1):
        raise ValueError('invalid native window')
    if any(e['session_id'] != profile['session_id'] or e['native']['seq'] != n
           for n, e in enumerate(events, first)):
        raise ValueError('session or native sequence mismatch')
    start = events[0]
    if first == 0:
        if (start['op'] != 'session.create' or start['params']['seed'] != profile['seed']
                or start['params'].get('scenario') != profile.get('scenario')
                or start['before'] is not None):
            raise ValueError('invalid session root')
    elif start['op'] != 'checkpoint.capture':
        raise ValueError('a window must begin at a captured boundary')
    build = {'archive_sha256': profile['archive_sha256'],
             'avz_sha256': profile['binaries']['libavz.dll']}
    root = {'profile': profile['profile'], 'state_hash': start['native']['state_hash'],
            'source': start['op']}
    if first==0 and 'flags' in start['native']:
        root['flags'] = start['native']['flags']
        if any(e['native']['code']=='round_complete'
               and e['native'].get('previous_flags')!=root['flags'] for e in events):
            raise ValueError('round completion does not match the initial flags')
    if first==0:
        for field in ('zombie_types','preview_only_types'):
            if field not in start['native']:
                continue
            kinds = start['native'][field]
            if (not isinstance(kinds, list) or not all(type(k) is int and 0<=k<=32 for k in kinds)
                    or kinds != sorted(set(kinds))):
                raise ValueError('invalid chooser roster')
            root[field] = kinds
    if 'scenario' in profile:
        root['scenario'] = _scenario_identity(profile['scenario'])
    metadata = {'source_session_sha256': digest(profile['session_id']),
                'first_seq': first, 'last_seq': events[-1]['native']['seq']}
    refusals = [dict(_receipt(e), op=e['op'], tick=e['after']['tick'])
                for e in events if _refused(e)]
    if refusals:
        metadata['rejections'] = refusals
    uri = (folder.parent.parent / 'journal.sqlite').resolve().as_uri() + '?mode=ro'
    first_state = _trace(folder, start)[0]['state']
    coverage = dict(events=[], state=list(first_state))
    with closing(sqlite3.connect(uri, uri=True)) as db:
        with Writer(path, record_id=record_id, build=build, root=root,
                    coverage=coverage, metadata=metadata) as writer:
            _export(writer, folder, db, events, branch_names or {}, profile.get('scenario'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('session', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--record-id', required=True)
    parser.add_argument('--first', type=int, default=0)
    parser.add_argument('--last', type=int)
    parser.add_argument('--rename', nargs=2, action='append', default=[], metavar=('BRANCH', 'NAME'))
    args = parser.parse_args()
    export_native(args.session, args.output, record_id=args.record_id, first=args.first,
                  last=args.last, branch_names=dict(args.rename))


if __name__ == '__main__':
    main()
