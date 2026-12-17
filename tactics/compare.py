"""Read an already verified AvZ branch experiment. No connection to the game."""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def sha(data):
    return hashlib.sha256(data).hexdigest()


def rows(root, report, path):
    data = (root / path).read_bytes()
    if sha(data) != report['sha256'][path]:
        raise ValueError(f'trace changed since verification: {path}')
    for line in data.splitlines():
        yield json.loads(line)


def giants(row):
    return {z[0]: z for z in row['zombies'] if z[2] in (23, 32)}


def observed(z):
    return {'id':z[0], 'lane':z[1], 'type':z[2], 'hp':z[6], 'state':z[9]}


def summary(parent, stream, target):
    # Only compare observations of units already present in the common parent.
    protected = {p[0]:p for p in parent['plants'] if p[3] in (30,37,41,42)}
    min_hp = {pid:p[4] for pid,p in protected.items()}
    initial = set(giants(parent))
    first_dead = first_missing = first_hammer = None
    last = giants(parent)[target]
    last_seen = parent['tick']
    transitions = []
    events = []
    wave = parent['wave']
    end = parent
    for row in stream:
        end = row
        tick = row['tick']
        if row['event'] != 'advance':
            events.append({'tick':tick,'action':row['event'],'sun_after':row['sun']})
        by_id = giants(row)
        z = by_id.get(target)
        if z is None:
            if first_missing is None:
                first_missing = tick
        else:
            if first_missing is not None or z[2] != last[2]:
                raise ValueError('target identity ambiguous after disappearance or type change')
            last, last_seen = z, tick
            if z[9] == 70 and first_hammer is None:
                first_hammer = tick
            if z[9] in (1,2,3) and first_dead is None:
                first_dead = tick
        if row['wave'] != wave:
            wave = row['wave']
            transitions.append({'tick':tick,'wave':wave,
                                'new_giants_at_boundary':[observed(v) for k,v in by_id.items() if k not in initial]})
        initial.update(by_id)
        live = {p[0]:p for p in row['plants'] if not p[9]}
        for pid in protected:
            min_hp[pid] = min(min_hp[pid],live[pid][4] if pid in live else 0)
    damage = [{'row':p[1],'col':p[2],'type':p[3],'max_hp_drop':p[4]-min_hp[pid]}
              for pid,p in protected.items() if min_hp[pid]<p[4]]
    outcome = ('death_state_observed' if first_dead is not None else
               'disappeared_unknown' if first_missing is not None else
               'alive_at_horizon' if last[6]>0 else 'unknown')
    return {'events':events, 'wave_transitions':transitions, 'last_seen_tick':last_seen,
            'target_last':observed(last), 'first_hammer_state_tick':first_hammer,
            'first_death_state_tick':first_dead,'first_missing_tick':first_missing,
            'outcome':outcome,'cause_of_damage':None,'gloom_shot_events':None,
            'core_and_shell_damage':damage,'end_tick':end['tick'],'end_sun':end['sun']}


def compare(root, target=None):
    report = json.loads((root/'verification.json').read_text(encoding='utf-8'))
    if report.get('status') != 'matched':
        raise ValueError('run must pass branch verification first')
    a = rows(root,report,'ABA/0-A.jsonl')
    b = rows(root,report,'BAB/0-B.jsonl')
    parent = next(a)
    if parent != next(b) or parent['event'] != 'parent':
        raise ValueError('different parent states')
    now = {'tick':parent['tick'],'wave':parent['wave'],'sun':parent['sun'],
           'giants':[observed(z) for z in giants(parent).values()]}
    if target is None:
        return {'observation_now':now}
    if target not in giants(parent):
        raise ValueError('target must be a giant present at the shared parent')
    return {'observation_now':now,
            'teacher_futures':{'target_id':target,'base':report['base'],'intervention':report['B'],
                               'horizon':report['horizon'],'trace_sha256':report['sha256'],
                               'A':summary(parent,a,target),'B':summary(parent,b,target)},
            'selected_action':None,'rationale':None}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--target',type=int,help='parent giant ID; omit for the current observation only')
    args=parser.parse_args()
    try:
        result=compare(args.directory,args.target)
    except (ValueError,KeyError,TypeError,OSError,StopIteration,IndexError) as exc:
        print(json.dumps({'error':str(exc)}),file=sys.stderr)
        return 1
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
