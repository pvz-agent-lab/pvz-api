"""Verify a saved live session without a game, daemon, or network."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def state_hash(row):
    state={k:v for k,v in row.items() if k not in ('event','n')}
    raw=json.dumps(state,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def audit(root):
    result=json.loads((root/'acceptance.json').read_text())
    require(result['status']=='matched','acceptance incomplete')
    sid=result['session_id']
    folder=root/'sessions'/sid
    require(folder.resolve().parent==(root/'sessions').resolve(),'invalid session')
    events=[json.loads(line) for line in (folder/'events.jsonl').read_text().splitlines()]
    require(len(events)==result['native_events'],'event count')
    seen={}
    prior=None
    states={}
    for seq,e in enumerate(events):
        r=e['native']
        rid=e['request_id']
        require(e['session_id']==sid and rid not in seen and r['seq']==seq,'identity or sequence')
        require(prior==e['before'],'broken lineage')
        prior=e['after']
        seen[rid]=e
        trace=f'{seq:06d}.jsonl.gz'
        require(r['trace']==trace,'wrong trace name')
        checksum=hashlib.sha256()
        count=0
        with gzip.open(folder/trace,'rb') as f:
            for raw in f:
                row=json.loads(raw)
                checksum.update(raw)
                count+=1
                if e['op']=='advance':
                    require(row['n']==count and row['tick']==e['before']['tick']+count,'skipped tick')
                require(row['ui']==3 and row['mxcsr']==0x1f80 and row['x87']==0x27f,'profile mismatch')
        require(checksum.hexdigest()==r['trace_sha256'] and count==r['frames'],f'corrupted {trace}')
        require(count==max(1,r['executed_ticks']) and state_hash(row)==r['state_hash'],'end state')
        require(prior['tick']==row['tick'] and prior['generation']==r['generation']
                and prior['state_version']==r['version'],'wrong boundary')
        if e['op']=='checkpoint.capture':
            states[r['handle']]=r['state_hash']
        if e['op']=='checkout':
            require(e['before']['generation']+1==prior['generation'],'generation not advanced')
            require(prior['state_version']==0 and r['state_hash'] in states.values(),'bad restore')
    for arm in ('prefix', 'A', 'B'):
        for proof in result['receipts'][arm]:
            original=events[proof['seq']]
            require(original['native']==proof, 'recorded receipt mismatch')
    return {'verified_native_events':len(events),'session_id':sid,'final_boundary':prior,
            'reported_P0_comparisons':result['compared_boundaries']}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    print(json.dumps(audit(parser.parse_args().root),indent=2))
