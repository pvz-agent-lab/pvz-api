"""Compare an uninterrupted suffix with two native restores of the same board."""
import argparse
import json
from pathlib import Path

from live import Client, ROOT, check, daemon, test_run


def exercise(sock, scenario):
    case = json.loads((ROOT / 'tests/fixtures/frozen-jack.json').read_text())
    with Client(sock) as sdk:
        r = sdk.create(case['seed'], scenario=scenario)
        sid, lease = r['session_id'], r['lease']

        def write(op, *args):
            nonlocal r
            r = op(sid, *args, at=r['at'], lease=lease)
            return r

        check(r['scenario']['sha256'] == case['scenario_sha256'], 'wrong opening')
        if 'cost' in sdk.observe(sid)['observation']['cards'][0]:
            case['parent_hash'] = case['parent_hash_v4']
        for i, (op, *args) in enumerate(case['prefix']):
            if i % 15 == 0:
                sdk.request('lease.renew', session=sid, lease=lease, at=r['at'])
            write({'plant': sdk.plant, 'advance': sdk.advance}[op], *args)
        check(r['state_hash'] == case['parent_hash']
              and r['boundary']['tick'] == case['parent_tick'], 'prefix diverged')
        cp = write(sdk.capture)['checkpoint']
        arms = []
        for run in range(3):
            if run:
                write(sdk.checkout, cp)
                check(r['state_hash'] == case['parent_hash'], 'parent not restored')
            planted = write(sdk.plant, *case['plant'])
            end = write(sdk.advance, case['ticks'])
            arms.append(dict(plant=planted['state_hash'], trace=end['receipt']['trace_sha256'],
                             state=end['state_hash'], tick=end['boundary']['tick']))
        write(sdk.release, cp)
        write(sdk.close)
        return dict(seed=case['seed'], parent_tick=case['parent_tick'], arms=arms,
                    consistent=arms[0] == arms[1] == arms[2])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game', type=Path)
    parser.add_argument('scenario', type=Path)
    parser.add_argument('state', type=Path, help='new private Linux directory')
    args = parser.parse_args()
    state = args.state.resolve()
    with test_run(state), daemon(args.game.resolve(), state) as sock:
        result = exercise(sock, args.scenario.resolve())
    print(json.dumps(result, indent=2))
    check(result['consistent'], 'checkpoint changed the same-input suffix')
