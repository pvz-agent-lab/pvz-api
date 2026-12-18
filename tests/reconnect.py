"""Daemon restart, not game restart. Run with an isolated test state directory."""
import argparse
from contextlib import closing, contextmanager
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

from live import ROOT, Client, check, cli, reject, test_run, tile
from pvz_control.worker import inspect_container

# Hold the daemon precisely after reading the native reply, before updating the
# journal or sending a byte to the SDK. Never instrument the production protocol.
STOP_AFTER_REPLY = """
from pvz_control.worker import WineWorker
import os,signal
receive = WineWorker.receive
def intercept(self,seq,rid,*a,**kw):
    result=receive(self,seq,rid,*a,**kw)
    if rid=='puff-before-delivery':
        (self.folder/'delivery-paused').write_text(str(seq))
        os.kill(os.getpid(),signal.SIGSTOP)
    return result
WineWorker.receive=intercept
from pvz_control.cli import main
raise SystemExit(main())
"""


@contextmanager
def server(game,state,intercept=False):
    with tempfile.TemporaryDirectory(dir='/tmp',prefix='pvz-reattach-') as temp:
        sock=str(Path(temp)/'daemon.sock')
        entry=['-c',STOP_AFTER_REPLY] if intercept else [str(ROOT/'pvz')]
        with (state/'daemon.log').open('ab') as log:
            proc=subprocess.Popen([sys.executable,'-B',*entry,'--socket',sock,'daemon',
                                   '--game',str(game),'--state',str(state)],cwd=ROOT,
                                  stdout=log,stderr=log)
            try:
                deadline=time.monotonic()+100
                while not Path(sock).is_socket():
                    check(proc.poll() is None and time.monotonic()<deadline,'daemon startup failed')
                    time.sleep(.05)
                yield sock,proc
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=65)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()


def view(sock,sid):
    listed,=cli(sock,'session','list')['sessions']
    current=cli(sock,'observe','-s',sid)
    with Client(sock) as client:
        other=client.observe(sid)
    for field in ('session_id','worker_id','container_id','instance_id','prefix_id',
                  'boundary','branch','state_hash','at'):
        check(listed[field]==current[field]==other[field],field+' differs across clients')
    checkpoints=cli(sock,'checkpoint','list','-s',sid)['checkpoints']
    branches=cli(sock,'branch','list','-s',sid)['branches']
    return dict(identity={k:current[k] for k in ('worker_id','container_id','instance_id','prefix_id')},
                boundary=current['boundary'],branch=current['branch'],state_hash=current['state_hash'],
                checkpoints=checkpoints,branches=branches)


def interrupt(sock,proc,sid,at,lease,rid,args,marker):
    job=subprocess.Popen([sys.executable,'-B',str(ROOT/'pvz'),'--socket',sock,*args,
                          '-s',sid,'--at',at,'--lease',lease,'--request-id',rid],
                         stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        deadline=time.monotonic()+30
        while not marker.exists() or not marker.stat().st_size:
            check(time.monotonic()<deadline and job.poll() is None,'missed '+rid+' barrier')
            time.sleep(.002)
        proc.kill()
        proc.wait(timeout=10)
        check(marker.exists(),'missed '+rid+' interruption window')
        output,_=job.communicate(timeout=10)
        check(json.loads(output)['error']=='transport_unknown','unexpected client result')
    finally:
        for process in (job,proc):
            if process.poll() is None:
                process.kill()
                process.wait()


def interrupt_advance(sock,proc,sid,r,lease,box,rid,ticks):
    # A non-empty reply.tmp means the game is writing intermediate frames.
    interrupt(sock,proc,sid,r['at'],lease,rid,['advance',str(ticks)],box/'reply.tmp')
    reply=box/f"reply-{r['receipt']['seq']+1}"
    deadline=time.monotonic()+30
    while not reply.is_file():
        check(time.monotonic()<deadline,'worker did not finish without daemon')
        time.sleep(.05)
    time.sleep(1)


def exercise(game,state,delay):
    with server(game,state) as (sock,proc):
        r=cli(sock,'session','create','--seed',1773310299)
        sid,lease=r['session_id'],r['lease']
        folder=state/'sessions'/sid
        cid=r['container_id']
        box=Path('/var/tmp')/r['worker_id']
        started=inspect_container(cid)['State']['StartedAt']
        with Client(sock) as client:
            r=client.advance(sid,1100,at=r['at'],lease=lease)
            parent=client.capture(sid,at=r['at'],lease=lease)
            cp=parent['checkpoint']
            r=client.checkout(sid,cp,at=r['at'],lease=lease)
            r=client.advance(sid,17,at=r['at'],lease=lease)
        original=view(sock,sid)
        proc.terminate()
        check(proc.wait(timeout=20)==0,'normal shutdown failed')
        normal_start=time.monotonic()
    check(inspect_container(cid)['State']['Running'],'worker died on stop')
    print('normal stop, waiting',delay,'seconds',flush=True)
    time.sleep(delay)
    normal_elapsed=time.monotonic()-normal_start
    with server(game,state) as (sock,proc):
        graceful=view(sock,sid)
        check(graceful==original,'normal reattachment changed state')
        check(not cli(sock,'session','show','-s',sid)['lease_active'],'normal restart kept lease')
        with Client(sock) as client:
            reject('lease_required',client.advance,sid,1,at=r['at'],lease=lease)
            lease=client.request('lease.acquire',session=sid,at=r['at'])['lease']
            prev=r['at']
            r=client.checkout(sid,cp,at=r['at'],lease=lease)
            reject('stale_generation',client.advance,sid,1,at=prev,lease=lease)
            check(r['state_hash']==parent['state_hash'],'wrong restored parent')
            r=client.advance(sid,27,at=r['at'],lease=lease)
            cp2=client.capture(sid,at=r['at'],lease=lease)['checkpoint']
        prekill=view(sock,sid)
        proc.kill()
        proc.wait(timeout=10)
        begin=time.monotonic()
    print('SIGKILL, waiting',delay,'seconds',flush=True)
    time.sleep(delay)
    elapsed=time.monotonic()-begin
    check(inspect_container(cid)['State']['StartedAt']==started,'worker restarted')
    with server(game,state,intercept=True) as (sock,proc):
        forced=view(sock,sid)
        check(forced==prekill,'SIGKILL reattachment changed state')
        check(not cli(sock,'session','show','-s',sid)['lease_active'],'crash kept lease')
        with Client(sock) as client:
            reject('lease_required',client.advance,sid,1,at=r['at'],lease=lease)
            lease=client.request('lease.acquire',session=sid,at=r['at'])['lease']
            prev=r['at']
            r=client.checkout(sid,cp,at=r['at'],lease=lease)
            reject('stale_generation',client.advance,sid,1,at=prev,lease=lease)
            check(r['state_hash']==parent['state_hash'],'wrong restored parent after crash')
            subject='puff-before-delivery'
            marker=folder/'delivery-paused'
            interrupt(sock,proc,sid,r['at'],lease,subject,
                      ['commit','plant','--slot','8','--row','5','--col','7'],marker)
            seq=int(marker.read_text())
            check((box/f'reply-{seq}').is_file(),'no durable worker reply')
    with server(game,state) as (sock,proc):
        with Client(sock) as client:
            status=client.query(subject)
            recovered=status['response']
            check(status['status']=='succeeded' and recovered['receipt']['seq']==seq,
                  'original receipt not reconciled')
            check(recovered['receipt']['request_id']==subject,'wrong request id')
            current=client.observe(sid)
            check(current['instance_id']==original['identity']['instance_id'],'game changed')
            check(tile(current,5,7)==[(8,300)],'lost or duplicate plant')
            check(current['boundary']['state_version']==r['boundary']['state_version']+1 and
                  current['boundary']['tick']==r['boundary']['tick'],'action boundary')
            check(not current['lease_active'],'writer survived crash')
            reject('lease_required',client.advance,sid,1,at=current['at'],lease=lease)
            new=client.request('lease.acquire',session=sid,at=current['at'])['lease']
            check(client.plant(sid,8,5,7,at=r['at'],lease=lease,request_id=subject)==recovered,
                  'same request should return cached receipt')
            check(client.observe(sid)['at']==current['at'],'repeat executed')
            r=client.checkout(sid,cp2,at=current['at'],lease=new)
            check(r['state_hash']==forced['state_hash'],'second checkpoint lost')
            reject('stale_generation',client.advance,sid,1,at=current['at'],lease=new)
            r=client.advance(sid,8,at=r['at'],lease=new)
            advancing='bounded-advance'
            interrupt_advance(sock,proc,sid,r,new,box,advancing,1600)
    with server(game,state) as (sock,proc):
        with Client(sock) as client:
            done=client.query(advancing)
            end=done['response']
            current=client.observe(sid)
            check(done['status']=='succeeded' and end['receipt']['executed_ticks']==1600
                  and end['before']==r['boundary'] and end['boundary']==current['boundary']
                  and current['boundary']['tick']==r['boundary']['tick']+1600
                  and current['state_hash']==end['state_hash'] and not current['lease_active']
                  and current['instance_id']==original['identity']['instance_id'],
                  'advance did not stop at the requested boundary')
            new=client.request('lease.acquire',session=sid,at=current['at'])['lease']
            other=client.checkout(sid,cp2,at=current['at'],lease=new)
            other=client.advance(sid,8,at=other['at'],lease=new)
            check(other['state_hash']==r['state_hash'],'different advance starting point')
            losing='advance-until-loss'
            interrupt_advance(sock,proc,sid,other,new,box,losing,2400)
    with server(game,state) as (sock,proc):
        with Client(sock) as client:
            loss=client.query(losing)
            lost=loss['response']
            terminal=client.observe(sid)
            check(loss['status']=='failed' and lost['error']=='game_lost' and lost['unknown'] is False
                  and lost['before']==other['boundary'] and lost['boundary']==terminal['boundary']
                  and terminal['boundary']['phase']=='lost' and terminal['checkout_allowed']
                  and 0<lost['receipt']['executed_ticks']<2400 and not terminal['lease_active']
                  and terminal['instance_id']==original['identity']['instance_id'],
                  'unattended defeat not reconciled')
            new=client.request('lease.acquire',session=sid,at=terminal['at'])['lease']
            current=client.checkout(sid,cp,at=terminal['at'],lease=new)
            check(current['state_hash']==parent['state_hash']
                  and current['boundary']['generation']==terminal['boundary']['generation']+1,
                  'failed to restore after unattended loss')
            client.close(sid,at=current['at'],lease=new)
            check(not client.request('session.list')['sessions'],'session still listed')
        check(inspect_container(cid) is None and not box.exists(),'worker resources not released')
        events=[json.loads(line) for line in (folder/'events.jsonl').read_text().splitlines()]
        check(sum(e['request_id']==subject for e in events)==1,'duplicate receipt')
        check([e['native']['seq'] for e in events]==list(range(len(events))),'native serial gap')
    return dict(session=sid,normal=graceful,forced=forced,absence_seconds=round(elapsed,2),
                normal_absence_seconds=round(normal_elapsed,2),
                normal_state_unchanged=graceful==original,forced_state_unchanged=forced==prekill,
                pending=dict(request_id=subject,status=status['status'],executions=1,
                             before=recovered['before'],after=recovered['boundary']),
                in_flight=dict(request_id=advancing,before=r['boundary'],executed_ticks=1600,
                               after=end['boundary'],state_hash=end['state_hash']),
                defeat=dict(request_id=losing,before=other['boundary'],after=lost['boundary'],
                            executed_ticks=lost['receipt']['executed_ticks'],state_hash=lost['state_hash']),
                last=current['boundary'],native_events=len(events),resources_released=True)


def audit(state,report):
    """Check the closed run and emit a summary without private endpoints or tokens."""
    folder=state/'sessions'/report['session']
    instance=report['normal']['identity']['instance_id']
    events=[]
    with closing(sqlite3.connect((state/'journal.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        check(db.execute('PRAGMA integrity_check').fetchone()==('ok',),'journal integrity')
        check(not db.execute('SELECT 1 FROM live UNION ALL SELECT 1 FROM pending').fetchone(),
              'live session or pending intent after close')
        for line in (folder/'events.jsonl').read_text().splitlines():
            event=json.loads(line)
            native=event['native']
            rid=event['request_id']
            raw,=db.execute('SELECT response FROM requests WHERE id=?',(rid,)).fetchone()
            check(json.loads(raw)['receipt']==native and native['instance']==instance,
                  'journal or instance mismatch')
            with gzip.open(folder/native['trace']) as trace:
                check(hashlib.sha256(trace.read()).hexdigest()==native['trace_sha256'],'trace changed')
            boundary=event['after']
            events.append(dict(seq=native['seq'],op=event['op'],branch=event['branch'],
                               at=[boundary[k] for k in ('generation','tick','state_version')],
                               code=native['code'],state_hash=native['state_hash']))
    check(len(events)==report['native_events'],'missing native events')
    return dict(instance_sha256=hashlib.sha256(instance.encode()).hexdigest(),
                normal_seconds=report['normal_absence_seconds'],forced_seconds=report['absence_seconds'],
                normal_unchanged=report['normal_state_unchanged'],forced_unchanged=report['forced_state_unchanged'],
                checkpoints=[len(report[k]['checkpoints']) for k in ('normal','forced')],
                plant_executions=report['pending']['executions'],resources_released=report['resources_released'],
                events=events)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game',type=Path)
    parser.add_argument('state',type=Path)
    parser.add_argument('--delay',type=int,default=95)
    args=parser.parse_args()
    state=args.state.resolve()
    with test_run(state):
        report=exercise(args.game.resolve(),state,args.delay)
    (state/'restart.json').write_text(json.dumps(report,indent=2)+'\n')
    (state/'summary.json').write_text(json.dumps(audit(state,report),indent=2)+'\n')
    print('passed',report['session'],report['absence_seconds'],report['pending'],flush=True)
