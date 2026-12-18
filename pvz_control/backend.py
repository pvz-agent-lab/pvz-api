"""One active session, one serialized write path, independent client transports."""
import json
import re
import secrets
import sqlite3
import threading
import time
import traceback
import uuid

from .protocol import VERSION, digest, encode, observation, snapshot_hash
from .worker import WorkerGone

READS = {'observe', 'session.show', 'session.list', 'checkpoint.list', 'branch.list',
         'request.show', 'record.project'}
LEASE_OPS = {'lease.acquire','lease.renew','lease.release'}
PARAMS = {
    'session.create': {'seed'}, 'session.close': set(), 'session.show': set(), 'session.list': set(),
    'observe': set(), 'request.show': {'id'}, 'lease.acquire': set(), 'lease.renew': set(),
    'lease.release': set(), 'advance': {'ticks'}, 'commit.plant': {'slot','row','col'},
    'commit.shovel-shell': {'row','col'}, 'checkpoint.capture': set(), 'checkpoint.list': set(),
    'checkpoint.release': {'checkpoint'}, 'checkout': {'checkpoint','fork_strategy','fallback_policy'},
    'branch.list': set(),
    'record.project': {'id','target'},
}
ID = re.compile(r'[a-zA-Z0-9_.-]{1,96}')
POSITION = re.compile(r'([1-9][0-9]{0,9}):([0-9]{1,10}):([0-9]{1,10})')


def token(b):
    return f"{b['generation']}:{b['tick']}:{b['state_version']}"


def check(condition, code):
    if not condition:
        raise Rejected(code)


class Rejected(Exception):
    """Rejected before applying any change to the game."""


def validate(msg):
    check(msg.get('protocol') == VERSION,'bad_protocol')
    check(isinstance(msg.get('request_id'),str) and ID.fullmatch(msg['request_id']),'invalid_id')
    op = msg.get('op')
    check(isinstance(op,str) and op in PARAMS,'unknown_method')
    fields={'protocol','op','request_id','params'}
    if op not in ('session.create','session.list','request.show'):
        fields.add('session_id')
        check(isinstance(msg.get('session_id'),str),'invalid_session')
        if op not in READS:
            fields.add('at')
            check(isinstance(msg.get('at'),str) and POSITION.fullmatch(msg['at']),'invalid_boundary')
            if op!='lease.acquire':
                fields.add('lease')
                check(isinstance(msg.get('lease'),str) and msg['lease'].isascii(),'lease_required')
    p=msg.get('params')
    check(set(msg)==fields and isinstance(p,dict) and set(p)==PARAMS[op],'invalid_params')
    ranges={'seed':(1,2**31-1), 'ticks':(1,5000), 'slot':(1,10), 'row':(1,6), 'col':(1,9),
            'target':(0,2**32-1)}
    for k,v in p.items():
        if k in ranges:
            lo,hi=ranges[k]
            check(type(v) is int and lo<=v<=hi,'invalid_'+k)
        else:
            check(isinstance(v,str) and ID.fullmatch(v),'invalid_'+k)
    if op=='checkout':
        check(p['fork_strategy']=='native_restore' and p['fallback_policy']=='deny','unsupported_strategy')


class Journal:
    def __init__(self, path):
        self.db=sqlite3.connect(path,check_same_thread=False)
        with self.db:
            self.db.execute('''CREATE TABLE IF NOT EXISTS requests(
                id TEXT PRIMARY KEY, fingerprint TEXT, operation TEXT, session_id TEXT,
                started REAL, ended REAL, status TEXT, response TEXT)''')
            self.db.execute('CREATE TABLE IF NOT EXISTS live(slot INTEGER PRIMARY KEY, data TEXT)')
            self.db.execute('CREATE TABLE IF NOT EXISTS pending(slot INTEGER PRIMARY KEY, data TEXT)')
            self.db.execute("UPDATE requests SET status='unknown' WHERE status='running'")
            # A cached create/acquire receipt cannot grant access after restart.
            for rid,raw in self.db.execute(
                    "SELECT id,response FROM requests WHERE operation IN ('session.create','lease.acquire') "
                    "AND response IS NOT NULL AND response LIKE '%\"lease\"%'").fetchall():
                old=json.loads(raw)
                if 'lease' in old:
                    old.pop('lease')
                    old.update(lease_active=False,lease_revoked=True)
                    self.db.execute('UPDATE requests SET response=? WHERE id=?',(encode(old).decode(),rid))

    def active(self):
        return tuple(json.loads(row[0]) if row else None for row in
                     (self.db.execute('SELECT data FROM live WHERE slot=1').fetchone(),
                      self.db.execute('SELECT data FROM pending WHERE slot=1').fetchone()))

    def get(self, rid):
        return self.db.execute('SELECT fingerprint,status,response FROM requests WHERE id=?',
                               (rid,)).fetchone()

    def begin(self, msg, sid=None):
        with self.db:
            self.db.execute('INSERT INTO requests VALUES(?,?,?,?,?,NULL,?,NULL)',
                            (msg['request_id'],digest(msg),msg['op'],sid or msg.get('session_id'),time.time(),'running'))
            if sid is not None and msg['op'] not in LEASE_OPS and msg['op']!='session.close':
                intent={k:v for k,v in msg.items() if k!='lease'}
                intent['session_id']=sid
                self.db.execute('INSERT INTO pending VALUES(1,?)',(encode(intent).decode(),))

    def finish(self, msg, reply, session=None):
        status='unknown' if reply.get('unknown') else ('succeeded' if reply['ok'] else 'failed')
        with self.db:
            self.db.execute('UPDATE requests SET status=?,ended=?,response=?,session_id=? WHERE id=?',
                            (status,time.time(),encode(reply).decode(),reply.get('session_id'),msg['request_id']))
            # A lease update never consumes a pending native action. On a
            # timeout keep the last verified tip and intent for a later probe.
            if msg['op'] in LEASE_OPS or (session and session.blocked and reply.get('error')=='execution_unknown'):
                return
            self.db.execute('DELETE FROM pending')
            if session is None:
                self.db.execute('DELETE FROM live')
            elif hasattr(session.worker,'identity'):
                self.db.execute('INSERT OR REPLACE INTO live VALUES(1,?)',
                                (encode(session.snapshot()).decode(),))


class Session:
    def __init__(self, sid, worker, clock):
        self.sid, self.worker, self.clock = sid,worker,clock
        self.blocked=False
        self.branch='b0'
        self.branches=[]
        self.saved={}
        self.lease=None
        self.expires=0
        self.lease_seconds=30
        self.boundary=None
        self.row=None
        self.log=(worker.folder/'events.jsonl').open('a+',encoding='utf-8',buffering=1)
        self.state_hash=None

    def snapshot(self):
        return dict(sid=self.sid,worker=self.worker.identity(),branch=self.branch,
                    branches=self.branches,saved=self.saved,boundary=self.boundary,
                    state_hash=self.state_hash,blocked=self.blocked,log_end=self.log.tell())

    def recover(self, data):
        for key in ('branch','branches','saved','boundary','state_hash','blocked'):
            setattr(self,key,data[key])
        # Never deserialize a lease, even after graceful shutdown.

    def reconcile_log(self, committed):
        # A crash after _event but before the SQLite transaction may leave a
        # partial or full uncommitted tail. Rebuild just that tail from the
        # authoritative worker receipt. Never duplicate a native action.
        if self.log.tell() < committed:
            raise ValueError('committed native events are missing')
        if self.log.tell() > committed:
            self.log.seek(committed)
            self.log.truncate()

    def verify(self, status, row):
        expected=self.worker.identity()
        b=self.boundary
        valid=(row and b and status['seq']==expected['seq']
               and status['last_request']==expected['last_request']
               and status['branch']==self.branch==self.branches[-1]['branch']
               and self.branches[-1]['tip']==b
               and b['generation']==status['generation'] and b['tick']==row['tick']
               and b['state_version']==status['version']
               and row['ui'] in (3,4) and b['phase']==('lost' if row['ui']==4 else 'fight')
               and status['blocked']==(b['phase']=='lost')
               and sorted(cp['handle'] for cp in self.saved.values())==status['handles']
               and self.state_hash==snapshot_hash(row))
        if not valid:
            raise ValueError('worker and journal disagree on active state')
        self.row=row

    def info(self):
        identity=self.worker.identity() if hasattr(self.worker,'identity') else {}
        return dict(session_id=self.sid, worker_id=self.worker.name, branch=self.branch,
                    **{k:identity[k] for k in ('instance_id','container_id','prefix_id') if k in identity},
                    at=token(self.boundary), boundary=self.boundary,
                    blocked=self.blocked or self.boundary['phase']=='lost',
                    checkout_allowed=not self.blocked and bool(self.saved),
                    state_hash=self.state_hash, lease_active=self.expires>self.clock(),
                    worker_alive=self.worker.alive())

    def grant(self):
        self.lease=secrets.token_hex(16)
        self.expires=self.clock()+self.lease_seconds
        return dict(lease=self.lease, lease_seconds=self.lease_seconds)

    def authorize(self, msg):
        op=msg['op']
        check(msg['at']==token(self.boundary),'stale_observation')
        if op not in {'session.close','lease.acquire','lease.renew','lease.release'}:
            check(not self.blocked,'worker_blocked')
            check(self.boundary['phase']!='lost' or op=='checkout','game_over')
        if op=='lease.acquire':
            check(self.clock()>=self.expires,'lease_busy')
        else:
            check(self.lease and secrets.compare_digest(msg['lease'],self.lease),'lease_required')
            check(self.clock()<self.expires,'lease_expired')

    def _event(self, msg, before, receipt):
        item=dict(request_id=msg['request_id'],op=msg['op'],params=msg['params'],
                  session_id=self.sid,branch=self.branch,before=before,after=self.boundary,
                  native=receipt)
        self.log.write(encode(item).decode()+'\n')

    def execute(self,msg,*,recovered=None):
        op,p=msg['op'],msg['params']
        if op=='lease.acquire':
            grant=self.grant()
            return dict(self.info(),**grant)
        if op=='lease.renew':
            self.expires=self.clock()+self.lease_seconds
            return dict(self.info(),lease_seconds=self.lease_seconds)
        if op=='lease.release':
            self.expires=0
            self.lease=None
            return self.info()
        if op=='checkpoint.list':
            return dict(self.info(), checkpoints=sorted(self.saved.values(), key=lambda cp:cp['handle']))
        if op=='branch.list':
            return dict(self.info(), branches=self.branches)
        if op=='session.show':
            return self.info()
        if op=='observe':
            check(not self.blocked,'worker_blocked')
            check(self.worker.alive(),'worker_exited')
            return dict(self.info(), observation=observation(self.row))
        if op=='session.close':
            self.close()
            return dict(session_id=self.sid,closed=True)
        before=self.boundary
        extra={}
        if op=='session.create':
            receipt,row=self.worker.first
            if recovered is None:
                extra=self.grant()
        else:
            args=(0,0,0)
            if op in ('checkpoint.release','checkout'):
                cp=self.saved.get(p['checkpoint'])
                check(cp is not None,'checkpoint_missing')
                args=(cp['handle'],0,0)
                cmd='release' if op=='checkpoint.release' else 'restore'
            elif op=='advance':
                cmd='advance'
                args=(p['ticks'],0,0)
            elif op in ('commit.plant','commit.shovel-shell'):
                cmd='plant' if op=='commit.plant' else 'shovel'
                args=(p.get('slot',0), p['row'],p['col'])
            else:
                check(op=='checkpoint.capture','unknown_method')
                cmd='capture'
            receipt,row=(recovered if recovered is not None else
                         self.worker.call(cmd,before,args,request_id=msg['request_id']))
        code=receipt['code']
        if receipt['blocked']:
            if (code=='game_lost' and op=='advance' and receipt['ui']==4
                    and row and row['ui']==4 and row['event']=='game_lost'
                    and 0<receipt['executed_ticks']<=p['ticks']
                    and receipt['generation']==before['generation']
                    and receipt['frames']==receipt['executed_ticks']
                    and receipt['version']==before['state_version']+receipt['executed_ticks']):
                self.boundary=dict(session_id=self.sid,generation=receipt['generation'],
                                   tick=row['tick'],state_version=receipt['version'],phase='lost')
                self.row,self.state_hash=row,receipt['state_hash']
                self.branches[-1]['tip']=self.boundary
                self._event(msg,before,receipt)
                return dict(self.info(),ok=False,error='game_lost',outcome='loss',unknown=False,
                            before=before,receipt=receipt)
            self.blocked=True
            self._event(msg,before,receipt)
            return dict(self.info(),ok=False,error=code,unknown=True,receipt=receipt)
        new=dict(session_id=self.sid,generation=receipt['generation'],tick=row['tick'],
                 state_version=receipt['version'],phase='fight')
        if before:
            if op=='checkout' and code=='ok':
                valid=(receipt['ui']==3 and row['ui']==3 and new['generation']==before['generation']+1
                       and new['state_version']==0
                       and receipt['state_hash']==cp['state_hash'])
            else:
                ticks=p['ticks'] if op=='advance' and code=='ok' else 0
                change=ticks+int(op.startswith('commit.') and code=='ok')
                valid=(new['generation']==before['generation'] and new['tick']==before['tick']+ticks
                       and new['state_version']==before['state_version']+change
                       and receipt['executed_ticks']==ticks
                       and (change>0 or receipt['state_hash']==self.state_hash))
            if not valid:
                self.blocked=True
                self._event(msg,before,receipt)
                return dict(self.info(),ok=False,error='boundary_mismatch',unknown=True,receipt=receipt)
        self.boundary,self.row,self.state_hash=new,row,receipt['state_hash']
        if code=='ok':
            if op in ('session.create','checkout'):
                parent=None
                if op=='checkout':
                    parent=dict(branch=cp['branch'],boundary=cp['boundary'],checkpoint=cp['checkpoint'])
                    extra.update(fork_strategy='native_restore',fallback_used=False)
                self.branch=f'b{len(self.branches)}'
                self.branches.append(dict(branch=self.branch,parent=parent,root=new))
            self.branches[-1]['tip']=new
            if op=='checkpoint.capture':
                key='cp-'+uuid.uuid4().hex[:12]
                self.saved[key]=dict(checkpoint=key,branch=self.branch,boundary=new,
                                     state_hash=self.state_hash,handle=receipt['handle'])
                extra['checkpoint']=key
            if op=='checkpoint.release':
                del self.saved[p['checkpoint']]
        self._event(msg,before,receipt)
        if code!='ok':
            extra.update(ok=False,error=code)
        return dict(self.info(),before=before,receipt=receipt,**extra)

    def close(self):
        self.worker.close()
        self.log.close()


class Backend:
    def __init__(self, factory, path, clock=time.monotonic):
        self.factory,self.clock=factory,clock
        self.session=None
        self.journal=Journal(path)
        self.lock=threading.Lock()
        self.stopped=False
        if hasattr(factory,'attach'):
            self._reattach()

    def _reattach(self):
        data,pending=self.journal.active()
        if not data and not pending:
            return
        sid=data['sid'] if data else pending['session_id']
        if pending and pending['session_id']!=sid:
            raise ValueError('pending request belongs to another session')
        try:
            worker=self.factory.attach(sid,data['worker'] if data else None)
        except WorkerGone:
            # Container is gone. A history entry never resurrects its process.
            with self.journal.db:
                self.journal.db.execute('DELETE FROM live')
                self.journal.db.execute('DELETE FROM pending')
            return
        status,row=worker.inspect()
        s=Session(sid,worker,self.clock)
        if data:
            s.recover(data)
        self.session=s
        if pending:
            rid=pending['request_id']
            seq=worker.seq+1 if data else 0
            native_id=rid if data else 'root'
            result=dict(ok=False,error='execution_unknown',unknown=True,session_id=sid)
            native=None
            if status['seq']==seq and status['last_request']==native_id:
                native=worker.recover_reply(seq,native_id)
            if native is not None:
                # Reconsume the completed reply. Never send another game action.
                s.reconcile_log(data['log_end'] if data else 0)
                if not data:
                    worker.first=native
                result=s.execute(pending,recovered=native)
            elif not data:
                raise RuntimeError('missing initial worker receipt')
            elif status['seq']!=worker.seq:
                s.blocked=True
            if not s.blocked:
                s.verify(status,row)
            reply=dict(protocol=VERSION,request_id=rid,ok=True)
            reply.update(result)
            self.journal.finish(pending,reply,s)
        elif not s.blocked:
            s.verify(status,row)
        if not s.blocked:
            worker.acknowledge()

    def dispatch(self,msg):
        with self.lock:
            base=dict(protocol=VERSION,request_id=msg.get('request_id'),ok=True)
            try:
                check(not self.stopped,'daemon_stopping')
                validate(msg)
                return {**base, **self._request(msg)}
            except Rejected as exc:
                return dict(base,ok=False,error=str(exc))
            except Exception:
                traceback.print_exc()
                if self.session:
                    self.session.blocked=True
                return dict(base,ok=False,error='execution_unknown',unknown=True)

    def _request(self,msg):
        op,rid=msg['op'],msg['request_id']
        s=self.session
        if op=='session.list':
            return dict(sessions=[] if not s else [s.info()])
        if op=='request.show':
            record=self.journal.get(msg['params']['id'])
            check(record,'request_not_found')
            prior=json.loads(record[2]) if record[2] else None
            if prior:
                prior.pop('lease',None)
            return dict(status=record[1],response=prior)
        if op not in ('session.create','session.close') or (op=='session.close' and s):
            check(s and s.sid==msg['session_id'],'session_not_found')
            if op=='record.project':
                from .records import project
                params=msg['params']
                journal=self.journal.get(params['id'])
                check(journal and journal[1] in ('succeeded','failed'),'record_missing')
                entry=json.loads(journal[2])
                check(entry['ok'] or (entry.get('error')=='game_lost' and entry.get('unknown') is False),
                      'record_missing')
                check(entry.get('session_id')==s.sid and 'receipt' in entry,'record_missing')
                try:
                    data=project(s.worker.folder,entry['receipt'],params['target'])
                    check(len(encode(data))<1800000,'projection_too_large')
                except (KeyError, ValueError, TypeError, OSError, EOFError, IndexError):
                    raise Rejected('record_corrupt')
                return data
            if op in READS:
                return s.execute(msg)
            # Stale writes are rejected before checking the cached receipt.
            check(int(msg['at'].split(':')[0])==s.boundary['generation'],'stale_generation')
        record=self.journal.get(rid)
        if record:
            check(record[0]==digest(msg),'request_conflict')
            check(record[2] is not None,'execution_unknown')
            return json.loads(record[2])
        if op=='session.create':
            check(not s,'session_busy')
        else:
            check(s,'session_not_found')
            s.authorize(msg)
        sid=uuid.uuid4().hex if op=='session.create' else s.sid
        self.journal.begin(msg,sid)
        try:
            if op=='session.create':
                worker=self.factory(sid,msg['params']['seed'])
                try:
                    s=Session(sid,worker,self.clock)
                except BaseException:
                    worker.close()
                    raise
                self.session=s
            result=s.execute(msg)
            if op=='session.close':
                self.session=None
        except Rejected as exc:
            result=dict(ok=False,error=str(exc),session_id=msg.get('session_id'))
        except Exception:
            traceback.print_exc()
            if s:
                s.blocked=True
            result=dict(ok=False,error='execution_unknown',unknown=True,session_id=msg.get('session_id'))
        reply=dict(protocol=VERSION,request_id=rid,ok=True)
        reply.update(result)
        self.journal.finish(msg,reply,self.session)
        if self.session and not self.session.blocked and hasattr(self.session.worker,'acknowledge'):
            self.session.worker.acknowledge()
        return reply

    def shutdown(self):
        with self.lock:
            self.stopped=True
            try:
                if self.session:
                    self.session.log.close()
            finally:
                self.journal.db.close()
