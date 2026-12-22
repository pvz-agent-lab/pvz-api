"""Compare clean execution, capture-only and repeat recovery across EN 1051 profiles."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess

from live import BIN, Client, check, daemon, test_run
from pvz_control.scenario import Scenario


CASES = {
    # mode, seed, required observed types, use a night ice at tick 1105
    'day': (11, 101, {8, 9, 17}, False),
    'night': (12, 202, {8, 9}, True),
    'fog': (14, 404, {15, 17}, True),
}
POINTS = (750, 1105, 1350, 1700, 2050, 2600)


def fixed_root(game, state, mode, seed):
    """Generate one native start. A fresh daytime layout can reroll the first sun."""
    settings = dict(mode=mode, start_flags=2022, sun=9990, deck=[14,63,15,2,20,30,16,8,27,17])
    source, output = state/'input', state/'opening'
    Scenario(dict(settings, layout=[])).write(source)
    output.mkdir(mode=0o700)
    tag = os.environ.get('PVZ_IMAGE') or json.loads(
        subprocess.check_output([BIN, 'version']))['worker_image']
    image = subprocess.check_output(['docker','image','inspect',tag,'--format','{{.Id}}'],
                                    text=True).strip()
    subprocess.run(['docker','run','--rm','--pull=never','--network','none',
                    '--cap-drop','ALL','--security-opt','no-new-privileges',
                    '--user',f'{os.getuid()}:{os.getgid()}','--shm-size','256m',
                    '-e','HOME=/tmp/pvz','-e','USER=game','-e','LOGNAME=game',
                    '-e','PVZ_EXPORT_ROOT=1','-v',f'{game}:/input.zip:ro',
                    '-v',f'{source}:/scenario:ro','-v',f'{output}:/out',
                    image,'timeout','90s','bash','/worker.sh',str(seed)],
                   check=True, stdout=subprocess.DEVNULL)
    payload = output/'game.dat'
    manifest = output/'scenario.json'
    manifest.write_text(json.dumps(dict(settings, save=payload.name,
                                        sha256=hashlib.sha256(payload.read_bytes()).hexdigest())))
    return manifest


def run(client, scenario, seed, ice, expected=None):
    current = client.create(seed, scenario=scenario)
    sid, lease = current['session_id'], current['lease']
    result = dict(root=current['state_hash'], scenario=current['scenario']['sha256'], windows=[])
    if expected:
        check(result['root'] == expected['root'], 'different root in clean instance')

    def write(method, *args):
        nonlocal current
        current = method(sid, *args, at=current['at'], lease=lease)
        return current

    result['prefix'] = write(client.advance, POINTS[0] - current['boundary']['tick'])['receipt']['trace_sha256']
    if expected:
        check(result['prefix'] == expected['prefix'], 'different prefix before first capture')
    for i, (tick, stop) in enumerate(zip(POINTS, POINTS[1:])):
        client.request('lease.renew', session=sid, at=current['at'], lease=lease)
        if ice and tick == 1105:
            write(client.plant, 1, 1, 2)
        parent = client.observe(sid)
        check(parent['boundary']['tick'] == tick, 'wrong capture tick')
        actors = parent['observation']['zombies']
        window = dict(tick=tick, stop=stop, parent=parent['state_hash'],
                      types=sorted({z['type'] for z in actors}),
                      frozen=sorted({z['type'] for z in actors if z['freeze'] > 0}))
        if expected:
            clean = expected['windows'][i]
            check(clean['parent'] == window['parent'], 'clean prefix diverged')
            cp = write(client.capture)
            check(cp['state_hash'] == window['parent'] and cp['at'] == parent['at'],
                  'capture changed the parent')
        for run_index in range(3 if expected else 1):
            if run_index:
                old = current['boundary']
                back = write(client.checkout, cp['checkpoint'])
                check(back['state_hash'] == window['parent']
                      and back['boundary']['generation'] == old['generation'] + 1
                      and back['boundary']['tick'] == tick, 'wrong restored parent')
            step = write(client.advance, stop - tick)
            window.update(trace=step['receipt']['trace_sha256'], end=step['state_hash'])
            check(step['boundary']['tick'] == stop and step['receipt']['executed_ticks'] == stop - tick,
                  'unexpected short advance')
            if expected:
                check(window == clean, f'divergence at {tick}, arm {run_index}')
        if expected:
            write(client.release, cp['checkpoint'])
        result['windows'].append(window)
    check(write(client.close)['closed'], 'session not closed')
    return result, sid


def exercise(game, scenario, state, name):
    mode, seed, required, ice = CASES[name]
    with test_run(state), daemon(game, state) as sock, Client(sock) as client:
        if mode != 14:
            scenario = fixed_root(game, state, mode, seed)
        clean, first = run(client, scenario, seed, ice)
        repeated, second = run(client, scenario, seed, ice, clean)
        check(first != second and repeated == clean, 'not an independent replay')
        seen = {z for w in clean['windows'] for z in w['types']}
        frozen = {z for w in clean['windows'] for z in w['frozen']}
        check(required <= seen, f'missing coverage: {required - seen}')
        if ice:
            check((required - {17}) <= frozen, 'missing frozen actor')
    # Only the fixture reads the private log. No native status enters a policy.
    log = (state / 'sessions' / second / 'probe.log').read_text()
    audit = [dict(pair.split('=', 1) for pair in line.split()[1:])
             for line in log.splitlines() if line.startswith('restore ')]
    check(len(audit) == 2 * len(clean['windows']) and all(x['stage']=='verified' for x in audit),
          'incomplete native restore audit')
    counts = Counter()
    for row in audit:
        for field in ('rng', 'clocks', 'pools', 'fp', 'loop_flags'):
            counts[field] += int(int(row[field]) != 0)
        for bit, sound in ((1, 'jack'), (2, 'digger'), (4, 'dance')):
            counts[sound] += int(bool(int(row['channels']) & bit))
    return dict(mode=mode, seed=seed, clean=clean, verified_restores=len(audit),
                changed_on_load=counts)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game', type=Path)
    parser.add_argument('scenario', type=Path)
    parser.add_argument('state', type=Path, help='new directory in a private Linux location')
    parser.add_argument('--case', choices=CASES, action='append')
    args = parser.parse_args()
    args.state.mkdir(mode=0o700, parents=True, exist_ok=False)
    result = {}
    for name in args.case or CASES:
        result[name] = exercise(args.game.resolve(), args.scenario.resolve(), args.state.resolve()/name, name)
        print(name, result[name]['verified_restores'], dict(result[name]['changed_on_load']), flush=True)
    (args.state/'matrix.json').write_text(json.dumps(result, indent=2)+'\n')
