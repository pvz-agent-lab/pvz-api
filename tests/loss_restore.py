"""EN 1051: restore a live parent after a real defeat, then take the other route."""
import argparse
import json
from pathlib import Path
from live import FE_SCENARIO, ROOT, Client, ControlError, check, daemon, reject, test_run


def exercise(sock,folder):
    route=json.loads((ROOT/'tests/playback.json').read_text())
    with Client(sock) as sdk:
        current=sdk.create(route['seed'],scenario=FE_SCENARIO)
        sid=current['session_id']
        lease=current['lease']
        worker=current['worker_id']

        def run(part):
            nonlocal current
            for item in route[part]:
                current=sdk.request(item['op'],session=sid,at=current['at'],lease=lease,**item['params'])
                check(current['worker_id']==worker,'worker changed')
                check(current['receipt']['trace_sha256']==item['trace_sha256'],
                      f"divergence in {part} at {item['step']}")
            sdk.request('lease.renew',session=sid,at=current['at'],lease=lease)

        run('prefix')
        parent=sdk.capture(sid,at=current['at'],lease=lease)
        cp=parent['checkpoint']

        def restore():
            nonlocal current
            old=current
            current=sdk.checkout(sid,cp,at=old['boundary'],lease=lease)
            check(current['worker_id']==worker and current['state_hash']==parent['state_hash'],
                  'restore did not reach original parent')
            check(current['boundary']['generation']==old['boundary']['generation']+1,
                  'restore did not advance generation')
            reject('stale_generation',sdk.advance,sid,1,at=old['at'],lease=lease)
            print('restored',old['at'],'->',current['at'],flush=True)

        run('loss')
        try:
            sdk.advance(sid,70,at=current['at'],lease=lease)
            raise AssertionError('loss expected')
        except ControlError as exc:
            current=exc.reply
            check(exc.code=='game_lost' and current['checkout_allowed'] and not current['unknown'],
                  'not a confirmed loss')
        terminal=current['boundary']
        check(terminal['tick']==7267 and terminal['phase']=='lost','wrong terminal')
        reject('game_over',sdk.advance,sid,1,at=current['at'],lease=lease)
        reject('game_over',sdk.plant,sid,1,1,3,at=current['at'],lease=lease)
        reject('checkpoint_missing',sdk.checkout,sid,'invalid',at=current['at'],lease=lease)
        restore()
        run('wave5')
        good=sdk.observe(sid)
        check(good['observation']['wave']==5 and good['boundary']['tick']==9796,'unexpected suffix')
        restore()

        # Both arms run in this worker. A is allowed to lose before the horizon.
        moves=[dict(op='plant',at=i['tick']-parent['boundary']['tick'],**i['params'])
               for i in route['wave5'] if i['op']=='commit.plant']
        plan=dict(version='terminal-test-1',horizon=5000,base=[],intervention=moves)
        report=sdk.compare(sid,plan,at=current['at'],lease=lease)
        (folder/'comparison.json').write_text(json.dumps(report,indent=2)+'\n')
        a,b=[report['teacher_futures'][k] for k in 'AB']
        check(a['outcome']=='loss' and a['executed_ticks']<5000,'expected early defeat')
        check(b['outcome']=='window_end' and b['executed_ticks']==5000,'B did not complete')
        current=sdk.observe(sid)
        check(current['state_hash']==parent['state_hash'] and current['worker_id']==worker,
              'comparison did not return to parent')
        check(len(sdk.request('checkpoint.list',session=sid)['checkpoints'])==1,'leaked checkpoint')
        status=dict(seed=route['seed'],parent=parent['boundary'],terminal=terminal,
                    other_route=good['boundary'],verified_segments=len(route['wave5']),
                    comparison={k:{key:data[key] for key in ('outcome','end_tick','executed_ticks')}
                                for k,data in [('A',a),('B',b)]},final=current['boundary'])
        sdk.release(sid,cp,at=current['at'],lease=lease)
        sdk.close(sid,at=current['at'],lease=lease)
    return status


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game',type=Path)
    parser.add_argument('state',type=Path)
    args=parser.parse_args()
    with test_run(args.state), daemon(args.game,args.state) as sock:
        result=exercise(sock,args.state)
    (args.state/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))
