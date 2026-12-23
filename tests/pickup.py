"""Real-game regression for native pickup, card affordability and tile queries."""
import argparse
import json
from pathlib import Path

from live import Client, FE_SCENARIO, check, cli, daemon, reject, test_run
from pvz_control.trajectory import Recording
from pvz_control.trajectory.export_native import export_native


def exercise(sock, state):
    # Force a ready but unaffordable card, then make it affordable via flight.
    spec = json.loads(FE_SCENARIO.read_text())
    spec['sun'] = 25
    scene = state / 'resource-test.json'
    scene.write_text(json.dumps(spec))
    with Client(sock) as api:
        r = api.create(233026638, scenario=scene)
        sid, lease = r['session_id'], r['lease']

        def write(method, *args, **kw):
            nonlocal r
            r = method(sid, *args, at=r['at'], lease=lease, **kw)
            return r

        def view():
            result = api.observe(sid)
            check(result['at'] == r['at'] and result['state_hash'] == r['state_hash'],
                  'read or refusal changed state')
            return result['observation']

        try:
            query = cli(sock, 'query', 'can-plant', 10, 1, 4, '-s', sid)
            check(not query['can_plant'] and query['reason'] == 'insufficient_sun'
                  and query['card']['ready'] and not query['card']['usable']
                  and query['card']['cost'] == 50, 'ready vs affordable')
            check(view()['cards'][1]['cost'] == 75, 'imitator cost')
            denied = cli(sock, 'plant', 10, 1, 4, '-s', sid, '--at', r['at'],
                         '--lease', lease, error='card_unavailable')
            check(denied['reason'] == 'insufficient_sun', 'missing rejection reason')
            # Two fresh twin suns share a screen pixel at tick 1038.
            write(api.advance, 1037)
            pair = [x['id'] for x in view()['items'] if x['type'] == 4
                    and (int(x['x']), int(x['y'])) == (40, 331)]
            check(len(set(pair)) == 2, 'missing same-pixel pair')
            stack = write(api.capture)['checkpoint']
            for target in pair:
                write(api.collect, target)
                check([x['id'] for x in view()['items'] if x['collecting']] == [target],
                      'same-pixel pickup selected the wrong item')
                write(api.checkout, stack)
            write(api.advance, 63)
            items = [x for x in view()['items'] if x['type'] == 4]
            check(len(items) >= 2, 'missing sun')
            target = items[0]['id']
            check(api.can_plant(sid, 8, 1, 4)['can_plant'], 'valid free card rejected')
            cp = write(api.capture)['checkpoint']
            parent = r['at']
            args = ('collect', target, '-s', sid, '--at', parent, '--lease', lease,
                    '--request-id', 'pickup-test')
            r = cli(sock, *args)
            check(cli(sock, *args)['at'] == r['at'], 'pickup was not idempotent')
            check(view()['sun'] == 25 and [x['id'] for x in view()['items']
                  if x['collecting']] == [target], 'wrong target or early credit')
            reject('already_collected', api.collect, sid, target, at=r['at'], lease=lease)
            flight = write(api.capture)['checkpoint']
            settled = write(api.advance, 125)
            check(view()['sun'] == 50 and api.can_plant(sid, 10, 1, 4)['can_plant'],
                  'sun did not arrive')
            reject('item_missing', api.collect, sid, target, at=r['at'], lease=lease)
            write(api.checkout, flight)
            check(view()['sun'] == 25, 'in-flight credit changed')
            check(write(api.advance, 125)['state_hash'] == settled['state_hash'], 'flight diverged')
            write(api.checkout, cp)
            reject('stale_generation', api.collect, sid, target, at=parent, lease=lease)
            write(api.collect, target)
            check(write(api.advance, 125)['state_hash'] == settled['state_hash'], 'pickup diverged')
            write(api.plant, 10, 1, 4)
            check(api.can_plant(sid, 10, 1, 5)['reason'] == 'cooldown', 'missing cooldown')
            write(api.checkout, cp)
            for item in items[:4]:
                write(api.collect, item['id'])
            write(api.advance, 125)
            check(view()['sun'] == 125, 'overlapping sun credit')
            write(api.plant, 3, 1, 4)
            write(api.advance, 105)
            tile = api.can_plant(sid, 8, 1, 4)
            check(not tile['can_plant'] and tile['reason'] == 'not_on_crater'
                  and any(g['type'] == 2 and g['row'] == 1 and g['col'] == 4
                          and g['value'] == 17995 for g in view()['grid_items']), 'crater query')
            denied = cli(sock, 'plant', 8, 1, 4, '-s', sid, '--at', r['at'],
                         '--lease', lease, error='invalid_target')
            check(denied['plant_reject'] == tile['plant_reject'], 'query and commit disagree')
            view()
        finally:
            api.close(sid, at=api.observe(sid)['at'], lease=lease)
    path = state / 'pickup.pvz'
    export_native(state / 'sessions' / sid, path, record_id='pickup')
    recording = Recording.open(path)
    check(len(recording.branch_ids) == 6, 'branch export')
    print('pickup, restore, query, refusal and offline export verified')


def legacy(sock):
    """Read an old Worker without inventing cost or accepting v4 actions."""
    with Client(sock) as api:
        r = api.create(233026638, scenario=FE_SCENARIO)
        sid, lease = r['session_id'], r['lease']
        try:
            card = api.observe(sid)['observation']['cards'][0]
            check(card['readiness_only'] and 'cost' not in card, 'legacy readiness')
            reject('unsupported_worker', api.can_plant, sid, 1, 1, 4)
            reject('unsupported_worker', api.collect, sid, 1, at=r['at'], lease=lease)
            current = api.observe(sid)
            check(current['at'] == r['at'] and current['state_hash'] == r['state_hash'],
                  'legacy refusal changed state')
            api.advance(sid, 1, at=r['at'], lease=lease)
        finally:
            api.close(sid, at=api.observe(sid)['at'], lease=lease)
    print('legacy readiness, refusal and advance verified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game', type=Path)
    parser.add_argument('state', type=Path)
    parser.add_argument('--legacy', action='store_true',
                        help='set PVZ_IMAGE to an older Worker and verify fallback')
    args = parser.parse_args()
    folder = args.state.resolve()
    with test_run(folder), daemon(args.game.resolve(), folder) as sock:
        if args.legacy:
            legacy(sock)
        else:
            exercise(sock, folder)
