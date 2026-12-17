"""Offline audit of selected live actions. No game or server access."""
from pathlib import Path
import argparse
import gzip
import hashlib
import json


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def audit(root, fixture, route):
    record=load(root/f'verified-{route}.json')
    sid=record['session']
    check(len(sid)==32 and all(c in '0123456789abcdef' for c in sid),'bad session ID')
    folder=root/'sessions'/sid
    check(load(folder/'profile.json')['seed']==record['seed']==fixture['seed'],'wrong seed')
    with (folder/'events.jsonl').open(encoding='utf8') as log:
        events=[json.loads(line) for line in log]
    path=fixture['prefix']+fixture[route]
    check(len(events)==1+len(path)+(route=='loss'),'missing or extra operations')
    check(events[0]['op']=='session.create' and events[0]['after']['tick']==1,'wrong root')
    prior=events[0]['after']
    frames=0
    commits=0
    for n,(step,e,saved) in enumerate(zip(path,events[1:],record['evidence'],strict=False),1):
        trace=e['native']
        check(e['session_id']==sid and e['before']==prior and e['branch']=='b0','branch or boundary')
        check(e['op']==step['op'] and e['params']==step['params'],'changed input')
        check(e['request_id']==saved['request_id'] and trace['code']=='ok','wrong receipt')
        check(trace['trace']==f'{n:06d}.jsonl.gz','trace path')
        check(e['after']['generation']==1 and e['after']['tick']==step['tick'],'unexpected generation or tick')
        sha=hashlib.sha256()
        count=0
        with gzip.open(folder/trace['trace'],'rb') as stream:
            for raw in stream:
                count+=1
                sha.update(raw)
        check(count==trace['frames']==step['params'].get('ticks',1),'missing frame')
        check(sha.hexdigest()==saved['trace_sha256']==trace['trace_sha256']==step['trace_sha256'],
              f"trace changed at {step['step']}")
        prior=e['after']
        frames+=count
        commits+=int(e['op']=='commit.plant')
    check(len(record['evidence'])==len(path)==record['matched_segments'],'wrong segment count')
    check(frames==record['matched_frames'],'wrong frame count')
    if route=='loss':
        last=events[-1]
        trace=last['native']
        check(last['before']==prior and trace['code']=='game_lost' and trace['ui']==4,'missing loss')
        check(trace['trace']==f'{len(path)+1:06d}.jsonl.gz','loss path')
        raw=gzip.decompress((folder/trace['trace']).read_bytes())
        check(hashlib.sha256(raw).hexdigest()==trace['trace_sha256'],'loss hash')
        rows=[json.loads(line) for line in raw.splitlines()]
        check(len(rows)==trace['executed_ticks']==31 and rows[-1]['event']=='game_lost','loss event')
        check(rows[-1]['tick']==rows[-2]['tick']==7267 and rows[-1]['ui']==4,'loss boundary')
    else:
        with gzip.open(folder/events[-1]['native']['trace'],'rb') as f:
            end=json.loads(list(f)[-1])
        cores=[p for p in end['plants'] if p[3] in (37,41,42) and not p[9] and p[4]>0]
        check((end['tick'],end['wave'],end['sun'],len(cores))==(9796,5,8615,12),'unexpected end')
    return dict(route=route,segments=len(path),frames=frames,plant_calls=commits,
                outcome=record['outcome'],end=record['boundary'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    args=p.parse_args()
    data=load(Path(__file__).with_name('playback.json'))
    print(json.dumps([audit(args.root,data,k) for k in ('loss','wave5')],indent=2))
