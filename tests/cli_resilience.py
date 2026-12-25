"""Exercise a lost managed cursor, a refused action and a killed test Worker."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

from live import BIN, check, inspect_container
from pvz_control.trajectory import Recording
from pvz_control.trajectory.export_native import export_native


def exercise(game, scenario, state):
    state.mkdir(mode=0o700, parents=True, exist_ok=False)
    env = {k: v for k, v in os.environ.items() if not k.startswith('PVZ_')}
    if os.environ.get("PVZ_IMAGE"):
        env["PVZ_IMAGE"] = os.environ["PVZ_IMAGE"]
    env.update(PVZ_CONTEXT=str(state), GAME_ZIP=str(game))

    def call(*args, error=None):
        p = subprocess.run([BIN, *map(str, args)], env=env, capture_output=True, timeout=160)
        r = json.loads(p.stdout)
        check(p.returncode == (2 if error else 0) and r['ok'] == (error is None)
              and r.get('error') == error and 'lease' not in r,
              f"{args[0]} got {r.get('error')}, expected {error}")
        return r

    created = call('play', '--scenario', scenario, '--seed', 27182818)
    sid, cid = created['session_id'], created['container_id']
    cursor = state / 'go-context.json'
    backup = state / 'before-loss'
    try:
        parent = call('advance', 1100)
        cp = call('checkpoint', 'capture', '--name', 'opening')
        placed = call('plant', 1, 1, 4)
        refused = call('plant', 1, 1, 5, error='card_unavailable')
        check(all(placed[k] == refused[k] for k in ('at', 'state_hash', 'branch')),
              'refusal moved the game')
        call('advance', 100)
        restored = call('checkout', 'opening')
        check(restored['state_hash'] == parent['state_hash'], 'checkout failed')
        call('lease', 'release')
        cursor.rename(backup)
        listing = call('session', 'list')
        check([s['session_id'] for s in listing['sessions']] == [sid] and not cursor.exists(),
              'discovery silently lost the session or took ownership')
        check(call('session', 'show')['at'] == restored['at'] and not cursor.exists(),
              'show changed local state')
        view = call('observe', '--brief')
        check(view['context_missing'] and view['checkout_allowed'] and not view['lease_active'],
              'missing recovery or checkpoint status')
        call('advance', 1, error='lease_required')
        call('lease', 'acquire')
        check(call('checkpoint', 'list')['checkpoints'][0]['checkpoint'] == cp['checkpoint'],
              'live handle was lost')
        call('advance', 105)

        # Only this newly created and fully identified fixture can be stopped.
        worker = inspect_container(cid)
        check(worker['Id'] == cid and worker['Name'] == '/pvz-live-' + sid
              and worker['Config']['Labels']['lab.pvz.session'] == sid
              and any(m['Destination'] == '/out' and m['Source'] == '/var/tmp/pvz-live-' + sid
                      for m in worker['Mounts']), 'foreign Worker')
        subprocess.run(['docker', 'kill', cid], check=True, capture_output=True, timeout=20)
        for _ in range(80):
            if inspect_container(cid) is None:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('test Worker still present')
        for r in (call('session', 'show'), call('session', 'list')['sessions'][0],
                  call('observe', '--brief', error='worker_exited'),
                  call('checkpoint', 'list', error='worker_exited'),
                  call('checkout', cp['checkpoint'], error='worker_exited')):
            check(not r['worker_alive'] and r['blocked'] and not r['checkout_allowed']
                  and 'observation' not in r, 'reported a dead game as playable')
        check(call('request', 'show', refused['request_id'])['status'] == 'failed',
              'missing historical receipt')
    finally:
        if backup.exists() and not cursor.exists():
            backup.rename(cursor)
        call('close')
    check(call('session', 'list')['sessions'] == [] and not Path(created['socket']).exists(),
          'managed service not released')
    out = state / 'trial.pvz'
    export_native(state / 'state' / 'sessions' / sid, out, record_id='resilience')
    record = Recording.open(out)
    rejected = record.header['metadata']['rejections']
    check([r['code'] for r in rejected] == ['card_unavailable']
          and len(list(record.branch('b0').actions())) == 1
          and not list(record.branch('b1').actions())
          and record.frame(record.branch('b1').tip).tick == 1206, 'invalid audit or lineage')
    return dict(flags=created['flags'], seed=created['seed'], cursor_recovered=True,
                explicit_lease=True, worker_exit_detected=True, closed=True,
                rejections=[r['code'] for r in rejected], branches=record.branch_ids)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game', type=Path)
    parser.add_argument('scenario', type=Path)
    parser.add_argument('state', type=Path)
    args = parser.parse_args()
    print(json.dumps(exercise(args.game.resolve(), args.scenario.resolve(), args.state.resolve()),
                     indent=2))
