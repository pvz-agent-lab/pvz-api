"""End-to-end CLI/SDK and real engine acceptance. No simulated worker."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pvz_control import Client, ControlError
from pvz_control.protocol import snapshot_hash

BIN=Path(os.getenv('PVZ_BIN', ROOT/'pvz')).resolve()
FE_SCENARIO=ROOT/'tests/fixtures/scenarios/fe-2022.json'


def inspect_container(cid):
    p=subprocess.run(['docker','container','inspect',cid],capture_output=True,text=True)
    if p.returncode and 'No such' in p.stderr:
        return None
    p.check_returncode()
    return json.loads(p.stdout)[0]


def check(condition, message):
    if not condition:
        raise ValueError(message)


@contextmanager
def test_run(state):
    """Only clean up workers created in this fresh fixture, after its daemon exits."""
    state.mkdir(exist_ok=False,parents=True,mode=0o700)
    try:
        yield
    except BaseException:
        for profile in state.glob('sessions/*/profile.json'):
            sid=profile.parent.name
            if json.loads(profile.read_text())['session_id']!=sid:
                continue
            worker=inspect_container('pvz-live-'+sid)
            if worker and worker['Config']['Labels'].get('lab.pvz.session')==sid:
                subprocess.run(['docker','stop','-t','2',worker['Id']],check=True)
        raise


@contextmanager
def daemon(game,state):
    with tempfile.TemporaryDirectory(prefix='pvz-test-',dir='/tmp') as tmp:
        path=str(Path(tmp)/'test.sock')
        with (state/'daemon.log').open('ab') as log:
            proc=subprocess.Popen([BIN,'--socket',path,'daemon',
                                   '--state',str(state),'--game',str(game)],stdout=log,stderr=log)
            try:
                end=time.monotonic()+120
                while not Path(path).is_socket():
                    check(proc.poll() is None and time.monotonic()<end,'daemon start failed')
                    time.sleep(.1)
                yield path
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=75)


def cli(sock,*words,error=None):
    env={k:v for k,v in os.environ.items() if not k.startswith('PVZ_')}
    p=subprocess.run([BIN,'--socket',sock,*map(str,words)],
                     capture_output=True,timeout=100,env=env)
    reply=json.loads(p.stdout)
    check(p.returncode==(2 if error else 0) and reply.get('error')==error,
          f"unexpected CLI reply {reply.get('error')} {reply.get('request_id')}")
    return reply


def reject(code,func,*args,**kwargs):
    try:
        func(*args,**kwargs)
    except ControlError as exc:
        check(exc.code==code,f'{exc.code}, expected {code}')
    else:
        raise ValueError(f'{code} was not enforced')


def position(reply):
    return reply['at'],reply['state_hash']


def tile(reply,row,col):
    return [(p['type'],p['hp']) for p in reply['observation']['plants']
            if p['row']==row and p['col']==col and not p['crushed']]


def exercise(sock,state):
    r=cli(sock,'session','create','--seed',1773310299,'--scenario',FE_SCENARIO)
    sid=r['session_id']
    lease=r['lease']
    receipts={'prefix':[r['receipt']], 'A':[], 'B':[]}
    def write(*words,at=None,**options):
        return cli(sock,*words,'-s',sid,'--at',at or r['at'],'--lease',lease,**options)
    with Client(sock) as sdk:
        check(position(sdk.observe(sid))==position(r),'CLI -> SDK handoff')
        reject('lease_busy',sdk.request,'lease.acquire',session=sid,at=r['at'])
        r=sdk.advance(sid,1100,at=r['boundary'],lease=lease,request_id='prefix')
        receipts['prefix'].append(r['receipt'])
        check(r['boundary']['tick']==1101,'incorrect prefix')
        check(position(cli(sock,'observe','-s',sid))==position(r),'SDK -> CLI handoff')
        r=write('checkpoint','capture')
        parent=r
        cp=r['checkpoint']
        print('shared parent',sid,r['at'],cp,flush=True)

        def plan(kind):
            nonlocal r
            for ticks,action in [(200,(1,1,4)),(500,(3,5,5)),(2000,None)]:
                r=sdk.advance(sid,ticks,at=r['at'],lease=lease)
                receipts[kind].append(r['receipt'])
                if action:
                    slot,row,col=action
                    r=write('commit','plant','--slot',slot,'--row',row,'--col',col)
                    check(r['before']['tick']==r['boundary']['tick'],'commit advanced time')
                    receipts[kind].append(r['receipt'])
            obs=sdk.observe(sid)
            check(obs['observation']['wave']==2 and obs['observation']['sun']==9790,'bad cross-wave end')
            return obs

        receipts['A'].append(parent['receipt'])
        a=plan('A')
        print('base crossed wave',a['at'],flush=True)
        r=write('checkout',cp)
        receipts['B'].append(r['receipt'])
        check(r['state_hash']==parent['state_hash'] and r['boundary']['generation']==2,'restore mismatch')
        reject('stale_generation',sdk.advance,sid,1,at=parent['at'],lease=lease)
        reject('stale_generation',sdk.advance,sid,1100,at='1:1:0',lease=lease,request_id='prefix')
        check(position(sdk.observe(sid))==position(r),'stale write advanced game')
        before=r['at']
        r=sdk.plant(sid,8,5,7,at=before,lease=lease,request_id='puff')
        receipts['B'].append(r['receipt'])
        check(r==write('commit','plant','--slot',8,'--row',5,'--col',7,'--request-id','puff',at=before),
              'duplicate did not return original receipt')
        reject('request_conflict',sdk.plant,sid,8,5,6,at=before,lease=lease,request_id='puff')
        write('advance',1,at=before,error='stale_observation')
        check(position(sdk.observe(sid))==position(r),'duplicate or stale write changed state')
        check(tile(sdk.observe(sid),5,7)==[(8,300)],'puff missing')
        b=plan('B')
        print('puff crossed wave',b['at'],flush=True)
        check(a['state_hash']!=b['state_hash'],'branch action made no difference')

        # Deliberate pumpkin removal is a third, separate branch.
        r=sdk.checkout(sid,cp,at=r['at'],lease=lease)
        check(r['state_hash']==parent['state_hash'],'second restore')
        intact=tile(sdk.observe(sid),5,2)
        r=write('commit','shovel-shell','--row',5,'--col',2)
        bare=tile(sdk.observe(sid),5,2)
        check(intact==[(42,300),(30,4000)] and bare==[(42,300)],'shovel changed core')
        reject('no_pumpkin',sdk.shovel_shell,sid,5,2,at=r['at'],lease=lease)
        r=sdk.advance(sid,1,at=r['at'],lease=lease)
        check(tile(sdk.observe(sid),5,2)==bare,'unexpected automatic repair')
        r=sdk.plant(sid,6,5,2,at=r['at'],lease=lease)
        repaired=tile(sdk.observe(sid),5,2)
        check(repaired==intact,'explicit repair failed')
        print('shell removed and replaced explicitly',flush=True)

        r=write('checkout',cp)
        check(r['state_hash']==parent['state_hash'],'third restore')
        r=write('checkpoint','release',cp)
        reject('checkpoint_missing',sdk.checkout,sid,cp,at=r['at'],lease=lease)
        check(not cli(sock,'checkpoint','list','-s',sid)['checkpoints'],'released handle')
        branches=cli(sock,'branch','list','-s',sid)['branches']
        check(len(branches)==4 and all(x['parent']['branch']=='b0' for x in branches[1:]),'wrong lineage')
        write('lease','release')
        reject('lease_required',sdk.advance,sid,1,at=r['at'],lease=lease)
        newer=cli(sock,'lease','acquire','-s',sid,'--at',r['at'])
        lease=newer['lease']
        sdk.request('lease.renew',session=sid,at=r['at'],lease=lease)
        check(position(sdk.observe(sid))==position(r),'lease changed game')
        comparison=sdk.compare(sid,json.loads((ROOT/'examples/ice-doom-puff.json').read_text()),at=r['at'],lease=lease,target=3749576708)
        futures=comparison['teacher_futures']
        check([futures[k]['target']['last_hp'] for k in 'AB']==[2700,2640],'giant HP mismatch')
        check([futures[k]['end_hash'] for k in 'AB']==[a['state_hash'],b['state_hash']],'comparison drift')
        check(all(futures[k]['target']['first_hammer_tick'] is None for k in 'AB'),'unexpected hammer')
        check('mt' not in comparison['observation_now'] and comparison['selected_action'] is None,
              'teacher boundary')
        (state/'comparison.json').write_text(json.dumps(comparison,indent=2)+'\n')
        r=sdk.observe(sid)
        check(r['at']==comparison['at'] and r['state_hash']==parent['state_hash'],'did not return to parent')
        plan=json.loads((ROOT/'examples/shovel-shell.json').read_text())
        shell=sdk.compare(sid,plan,at=r['at'],lease=lease)
        check(not shell['teacher_futures']['A']['core_and_shell_damage'],'base silently changed shell')
        shell_b=shell['teacher_futures']['B']
        check(not shell_b['core_and_shell_damage'],'explicit removal counted as combat damage')
        removal,=shell_b['explicit_shell_removals']
        check((removal['row'],removal['col'],removal['hp_before'])==(5,2,4000),'shell removal missing')
        (state/'shell.json').write_text(json.dumps(shell,indent=2)+'\n')
        r=sdk.observe(sid)
        plan['intervention']*=2
        try:
            sdk.compare(sid,plan,at=r['at'],lease=lease)
            raise ValueError('unexpected success for two shell removals')
        except ControlError as exc:
            check(exc.code=='no_pumpkin' and exc.reply['returned_to_parent'],'failed recovery')
        r=sdk.observe(sid)
        check(r['state_hash']==parent['state_hash'],'wrong parent after known rejection')
        check(not sdk.request('checkpoint.list',session=sid)['checkpoints'],'leaked capture')
        reactive=json.loads((ROOT/'examples/pepper-watch.json').read_text())
        report=sdk.compare(sid,reactive,at=r['at'],lease=lease,target=3749576708)
        (state/'reactive.json').write_text(json.dumps(report,indent=2)+'\n')
        a1,b1=[report['teacher_futures'][k] for k in 'AB']
        check(a1['policy_hash']==b1['policy_hash'],'different base programs')
        check([d['elapsed'] for d in a1['decisions'] if d['action']]==[900],'expected pepper')
        check(not any(d['action'] for d in b1['decisions']),'unexpected pepper after freeze')
        check(a1['continuation']['memory']['shots']==1 and b1['continuation']['memory']['shots']==0,
              'memory shared between arms')
        r=sdk.observe(sid)
        saved=write('checkpoint','capture')['checkpoint']
        r=sdk.run_policy(sid,reactive,at=r['at'],lease=lease,steps=963)
        split=state/'split.json'
        split.write_text(json.dumps(r,indent=2)+'\n')
        check(r['continuation']['due']==1000,'lost pending wait')
        reject('policy_error',sdk.run_policy,sid,reactive,at=r['at'],
               lease=lease,arm='B',resume=r['continuation'])
        r=sdk.run_policy(sid,reactive,at=r['at'],lease=lease,resume=r['continuation'])
        check(r['state_hash']==a1['end_hash'] and not any(d['action'] for d in r['decisions']),
              'continuation drift or double fire')
        r=write('checkout',saved)
        r=sdk.run_policy(sid,reactive,at=r['at'],lease=lease,arm='B')
        check(r['state_hash']==b1['end_hash'],'different result from standalone intervention')
        r=write('checkout',saved)
        r=write('checkpoint','release',saved)
        check(r['state_hash']==parent['state_hash'],'lost policy test root')
        branches=cli(sock,'branch','list','-s',sid)['branches']
        print('LLM comparison, SDK shell and failed intervention verified',r['at'],flush=True)
        write('session','close')
        check(not sdk.request('session.list')['sessions'],'close failed')
    folder=state/'sessions'/sid
    events=[json.loads(x) for x in (folder/'events.jsonl').read_text().splitlines()]
    check(sum(e['request_id']=='puff' for e in events)==1,'duplicate reached native game')
    check(sum(e['request_id']=='prefix' for e in events)==1,'stale request reached native game')
    for key in ('A','B'):
        actions=futures[key]['events']
        check([e['trace_sha256'] for e in actions]==[rc['trace_sha256'] for rc in receipts[key][1:]],
              f'{key} high-level comparison diverged from manual commands')
    return {'session_id':sid,'parent':parent['boundary'],'branches':branches,'receipts':receipts,
            'shell':{'intact':intact,'shoveled':bare,'repaired':repaired},'native_events':len(events)}


def compare(state, result, reference):
    """Compare semantic states. The local step number resets on each advance call."""
    folder=state/'sessions'/result['session_id']
    hashes=json.loads((reference/'verification.json').read_text())['sha256']
    matches={}
    for tag,source in [('prefix','ABA/prefix.jsonl'),('A','ABA/0-A.jsonl'),('B','BAB/0-B.jsonl')]:
        expected=reference/source
        check(hashlib.sha256(expected.read_bytes()).hexdigest()==hashes[source],'P0 reference changed')
        count=0
        with expected.open('rb') as ref:
            for receipt in result['receipts'][tag]:
                sha=hashlib.sha256()
                with gzip.open(folder/receipt['trace'],'rb') as file:
                    for raw in file:
                        sha.update(raw)
                        line=ref.readline()
                        check(line,f'{tag} extra boundary {count}')
                        row,other=json.loads(raw),json.loads(line)
                        if snapshot_hash(row)!=snapshot_hash(other):
                            fields=[k for k in row if k not in ('event','n') and other.get(k)!=row[k]]
                            raise ValueError(f'{tag} mismatch at {count}, tick {row["tick"]}: {fields}')
                        count+=1
                check(sha.hexdigest()==receipt['trace_sha256'],'corrupt recording')
            check(not ref.readline(),f'{tag} missing suffix')
        matches[tag]=count
    return matches


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game',type=Path)
    parser.add_argument('state',type=Path)
    parser.add_argument('--reference',type=Path,default=ROOT.parent/'avz/build/cross09')
    args=parser.parse_args()
    state=args.state.resolve()
    with test_run(state), daemon(args.game,state) as sock:
        result=exercise(sock,state)
    with daemon(args.game,state) as sock:
        prior=cli(sock,'request','show','puff')
        check(prior['status']=='succeeded' and prior['response']['receipt']==result['receipts']['B'][1],
              'request journal failed restart')
        check(not cli(sock,'session','list')['sessions'],'stale active session')
    result['compared_boundaries']=compare(state,result,args.reference)
    result['status']='matched'
    (state/'acceptance.json').write_text(json.dumps(result,indent=2)+'\n')
    print(result['status'],result['compared_boundaries'])


if __name__=='__main__':
    main()
