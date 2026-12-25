"""Fresh game per route. Replay only acknowledged operations, never checkouts."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pvz_control import Client, ControlError


def replay(client,route):
    data=json.loads(Path(__file__).with_name('playback.json').read_text())
    scenario=Path(__file__).resolve().parent/'fixtures/scenarios/fe-2022.json'
    cursor=client.create(data['seed'],scenario=scenario)
    session=cursor['session_id']
    lease=cursor['lease']
    evidence=[]
    try:
        digest = 'trace_sha256_v4' if 'cost' in client.observe(session)['observation']['cards'][0] else 'trace_sha256'
        for row in data['prefix']+data[route]:
            if row['op'] not in ('advance','commit.plant','commit.shovel-shell'):
                raise ValueError('unexpected operation')
            cursor=client.request(row['op'],session=session,at=cursor['at'],lease=lease,**row['params'])
            if (cursor['receipt']['trace_sha256']!=row[digest] or
                    cursor['boundary']['tick']!=row['tick']):
                raise AssertionError(f"first divergent segment at {row['step']}, {cursor['at']}")
            evidence.append(dict(step=row['step'],at=cursor['at'],request_id=cursor['request_id'],
                                 frames=cursor['receipt']['frames'],trace_sha256=row[digest]))
        observation=client.observe(session)['observation']
        cores=[p for p in observation['plants'] if p['type'] in (37,41,42)
               and p['hp']>0 and not p['crushed']]
        if route=='loss':
            try:
                client.advance(session,70,at=cursor['at'],lease=lease)
                raise AssertionError('expected original loss')
            except ControlError as err:
                cursor=err.reply
                if (err.code!='game_lost' or cursor.get('unknown',True) or
                        cursor['receipt']['ui']!=4 or cursor['receipt']['executed_ticks']!=31 or
                        cursor['boundary']['tick']!=7267):
                    raise
        elif (observation['wave']!=5 or len(cores)!=12 or observation['sun']!=8615):
            raise AssertionError('unexpected final board')
        return dict(route=route,seed=data['seed'],session=session,matched_segments=len(evidence),
                    matched_frames=sum(r['frames'] for r in evidence),boundary=cursor['boundary'],
                    wave=observation['wave'],sun=observation['sun'],cores=len(cores),
                    outcome=cursor.get('outcome','window_end'),evidence=evidence)
    finally:
        # No attempt to retry an uncertain mutation. Release this disposable session.
        status=client.request('session.show',session=session)
        client.close(session,at=status['at'],lease=lease)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    parser.add_argument('--route',choices=['loss','wave5'],default='wave5')
    args=parser.parse_args()
    with Client() as client:
        result=replay(client,args.route)
    args.output.write_text(json.dumps(result,indent=2)+'\n')
    print({k:v for k,v in result.items() if k!='evidence'})
