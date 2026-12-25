"""Real EN 1051 settlement and reconnect. A synthetic defense, not a strategy score."""
import argparse
import gzip
import json
from pathlib import Path

from live import check, cli, daemon, test_run, inspect_container
from pvz_api.trajectory import Recording
from pvz_api.trajectory.export_native import export_native


def write_scenario(path):
    # Deliberately favorable seed and a full board. Every update, wave and
    # round transition is the ordinary game. No actions after initial setup.
    cells = []
    for row in range(1, 7):
        for col in range(1, 10):
            water = row in (3, 4)
            plant = 43 if water and col <= 3 else 42 if not water and col == 2 else 44
            cells.append([row, col, plant, int(water), 1])
    spec = dict(id='test/settlement@1', mode=14, start_flags=2022, sun=9990,
                deck=[14, 63, 15, 2, 20, 30, 16, 8, 27, 17], layout=cells)
    path.write_text(json.dumps(spec))


def exercise(game, state):
    path = state/'defense.json'
    write_scenario(path)
    with daemon(game, state) as sock:
        created = cli(sock, 'session', 'create', '--scenario', path, '--seed', 445)
        sid, at, lease = created['session_id'], created['at'], created['lease']
        check(created['flags'] == 2022, 'wrong opening')

        def write(*args):
            nonlocal at
            reply = cli(sock, *args, '-s', sid, '--at', at, '--lease', lease)
            at = reply['at']
            return reply

        # Stop exactly one update before the observed 20 -> 0 transition.
        for ticks in [3000]*5 + [2110]:
            write('lease', 'renew')
            step = write('advance', ticks)
            check(step['receipt']['executed_ticks'] == ticks and step['boundary']['phase'] == 'fight',
                  'unexpected early stop')
        before = cli(sock, 'observe', '-s', sid)
        check(before['boundary']['tick'] == 17111 and before['observation']['wave'] == 20
              and before['flags'] == 2022 and 'outcome' not in before, 'wave 20 mistaken for a win')
        write('lease', 'renew')
        capture = write('checkpoint', 'capture')
        cp = capture['checkpoint']
        previous = at
        command = ('advance', 1200, '--request-id', 'finish-round')
        end = write(*command)
        check(cli(sock, *command, '-s', sid, '--at', previous, '--lease', lease) == end,
              'repeated settlement was not idempotent')
        receipt = end['receipt']
        check(end['outcome'] == end['boundary']['phase'] == receipt['code'] == 'round_complete'
              and end['unknown'] is False and end['blocked'] and not end['checkout_allowed']
              and receipt['ui'] == 2 and receipt['executed_ticks'] == receipt['frames'] == 1
              and end['boundary']['tick'] == 17112
              and receipt['previous_flags'] == end['previous_flags'] == 2022
              and receipt['flags'] == end['flags'] == 2024, 'incorrect settlement receipt')
        for operation in [('advance', 1), ('checkout', cp)]:
            cli(sock, *operation, '-s', sid, '--at', at, '--lease', lease, error='game_over')
        with gzip.open(state/'sessions'/sid/receipt['trace']) as trace:
            frame = json.loads(trace.read())
        check((frame['event'], frame['ui'], frame['wave'], frame['previous_flags'], frame['flags']) ==
              ('round_complete', 2, 0, 2022, 2024), 'missing endpoint evidence')

    with daemon(game, state) as sock:
        observed = cli(sock, 'observe', '-s', sid)
        check(observed['state_hash'] == end['state_hash'] and observed['at'] == at
              and observed['outcome'] == 'round_complete' and observed['flags'] == 2024
              and not observed['lease_active'] and observed['observation']['wave'] == 0,
              'daemon restart changed settlement')
        lease = cli(sock, 'lease', 'acquire', '-s', sid, '--at', at)['lease']
        check(cli(sock, 'session', 'close', '-s', sid, '--lease', lease, '--at', at)['closed'],
              'closure failed')
        check(not cli(sock, 'session', 'list')['sessions']
              and inspect_container(created['container_id']) is None, 'worker leaked')
    tail = state/'settlement.pvz'
    export_native(state/'sessions'/sid, tail, record_id='settlement', first=capture['receipt']['seq'])
    branch = Recording.open(tail).branch(capture['branch'])
    check([(f.phase, f.tick) for f in branch.frames()] == [('fight', 17111), ('round_complete', 17112)],
          'offline settlement mismatch')
    if created.get('durable_commits'):
        with daemon(game, state) as sock:
            fresh = cli(sock, 'session', 'create', '--scenario', path, '--seed', 445)
            sid, at, lease = fresh['session_id'], fresh['at'], fresh['lease']
            try:
                restored = write('checkout', cp)
                check(restored['state_hash'] == capture['state_hash'], 'pre-settlement reload')
                again = write('advance', 1200)
                check(again['receipt']['trace_sha256'] == receipt['trace_sha256']
                      and again['state_hash'] == end['state_hash'], 'settlement after reload')
            finally:
                check(cli(sock, 'session', 'close', '-s', sid, '--at', at,
                          '--lease', lease)['closed'], 'fresh instance leaked')
    return dict(seed=445, scenario=created['scenario'], synthetic_layout=True,
                previous_flags=before['flags'], previous_wave=before['observation']['wave'],
                previous_tick=before['boundary']['tick'], flags=observed['flags'], ui=receipt['ui'],
                tick=frame['tick'], wave=frame['wave'], requested=1200, executed=receipt['executed_ticks'],
                outcome=end['outcome'], trace_sha256=receipt['trace_sha256'],
                state_hash=end['state_hash'], reattached=True, closed=True, verified_tail=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game', type=Path)
    parser.add_argument('state', type=Path, help='new directory in a private Linux location')
    args = parser.parse_args()
    output = args.state.resolve()
    with test_run(output):
        result = exercise(args.game.resolve(), output)
    (output/'summary.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result))
