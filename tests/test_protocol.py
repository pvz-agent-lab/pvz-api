"""Small protocol tests. tests/live.py supplies the game evidence."""
import contextlib
import gzip
import io
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from pvz_control.backend import Backend
from pvz_control.protocol import VERSION, MAX_BYTES, receive, snapshot_hash
from pvz_control.tactics import validate


class Transport:
    def __init__(self, folder):
        self.folder=folder
        self.name='protocol-test'
        self.calls=0
        row=dict(event='observe',n=0,tick=1,ui=3,sun=100,wave=1,refresh=100,
                 cards=[],plants=[],zombies=[],mt='internal')
        self.first=({'seq':0,'code':'ok','blocked':False,'generation':1,'version':0,
                     'state_hash':snapshot_hash(row),'trace':'000000.jsonl.gz',
                     'trace_sha256':'bad','frames':1},row)
        self.seq=0
        self.last='root'
        self.completed=False
        self.has_reply=False

    def __call__(self,sid,seed):
        return self

    def identity(self):
        return dict(seq=self.seq,last_request=self.last,instance_id='test')

    def attach(self,sid,expected):
        self.seq,self.last=expected['seq'],expected['last_request']
        return self

    def inspect(self):
        ticks=10 if self.completed else 0
        status=dict(seq=int(self.completed),last_request='write' if self.completed else 'root',
                    generation=1,version=ticks,branch='b0',blocked=False,handles=[])
        return status,dict(self.first[1],tick=1+ticks)

    def recover_reply(self,seq,rid):
        if self.has_reply:
            self.seq,self.last=seq,rid
            _,row=self.inspect()
            return dict(self.first[0],seq=seq,request_id=rid,version=10,executed_ticks=10,
                        state_hash=snapshot_hash(row)),row

    def acknowledge(self):
        pass

    def alive(self):
        return True

    def call(self,*args,**kwargs):
        self.calls+=1
        raise TimeoutError('in-flight operation')

    def close(self):
        pass


class TestProtocol(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)
        self.transport=Transport(self.path)
        self.now=0
        self.db=self.path/'status.sqlite'
        self.owner=Backend(self.transport,self.db,clock=lambda:self.now)
        self.addCleanup(lambda:self.owner.shutdown())
        self.root=self.owner.dispatch(dict(protocol=VERSION,request_id='create',op='session.create',
                                           params={'seed':1}))
        self.assertTrue(self.root['ok'])

    def msg(self,op='advance',rid='write',**changes):
        msg=dict(protocol=VERSION,request_id=rid,session_id=self.root['session_id'],
                 at=self.root['at'],lease=self.root['lease'],op=op,params={'ticks':10})
        msg.update(changes)
        return msg

    def test_expiry_and_reacquire(self):
        self.now=30
        self.assertEqual(self.owner.dispatch(self.msg())['error'],'lease_expired')
        new=self.msg('lease.acquire','new',params={})
        del new['lease']
        renewed=self.owner.dispatch(new)
        self.assertNotEqual(renewed['lease'],self.root['lease'])
        self.assertEqual(self.owner.dispatch(self.msg())['error'],'lease_required')
        self.assertEqual(self.transport.calls,0)

    def test_ambiguous_write_never_retried(self):
        with contextlib.redirect_stderr(io.StringIO()):
            result=self.owner.dispatch(self.msg())
        self.assertTrue(result['unknown'])
        self.assertEqual(self.owner.dispatch(self.msg()),result)
        self.assertEqual(self.owner.dispatch(self.msg(rid='other'))['error'],'worker_blocked')
        checkout=self.msg('checkout','restore',params=dict(checkpoint='cp-unknown',
                           fork_strategy='native_restore',fallback_policy='deny'))
        self.assertEqual(self.owner.dispatch(checkout)['error'],'worker_blocked')
        self.assertEqual(self.transport.calls,1)
        self.assertEqual(self.owner.journal.get('write')[1],'unknown')

    def test_restart_marks_pending_unknown(self):
        self.owner.journal.begin(self.msg())
        self.owner.shutdown()
        self.owner=Backend(None,self.db)
        self.assertEqual(self.owner.journal.get('write')[1],'unknown')
        self.assertEqual(self.transport.calls,0)

    def restart(self):
        self.owner.shutdown()
        self.owner=Backend(self.transport,self.db,clock=lambda:self.now)

    def test_restart_before_publish_never_sends_intent(self):
        self.owner.journal.begin(self.msg(),self.root['session_id'])
        self.restart()
        self.assertEqual(self.owner.journal.get('write')[1],'unknown')
        self.assertTrue(self.owner.dispatch(self.msg())['unknown'])
        self.assertEqual(self.owner.dispatch(self.msg(rid='next'))['error'],'lease_required')
        cached=self.owner.dispatch(dict(protocol=VERSION,request_id='create',op='session.create',
                                        params={'seed':1}))
        self.assertNotIn('lease',cached)
        self.assertTrue(cached['lease_revoked'])
        self.assertEqual(self.owner.session.info()['at'],self.root['at'])
        self.assertIsNone(self.owner.journal.active()[1])
        self.assertEqual(self.transport.calls,0)

    def test_missing_then_late_reply_is_reconciled_once(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(self.owner.dispatch(self.msg())['unknown'])
        self.transport.completed=True
        self.restart()
        self.assertEqual(self.owner.journal.get('write')[1],'unknown')
        self.assertTrue(self.owner.session.info()['blocked'])
        acquire=self.msg('lease.acquire','new',params={})
        del acquire['lease']
        lease=self.owner.dispatch(acquire)['lease']
        self.assertEqual(self.owner.dispatch(self.msg(rid='other',lease=lease))['error'],'worker_blocked')
        self.transport.has_reply=True
        self.restart()
        self.assertEqual(self.owner.journal.get('write')[1],'succeeded')
        self.assertEqual(self.owner.session.info()['at'],'1:11:10')
        self.assertFalse(self.owner.session.info()['lease_active'])
        self.assertIsNone(self.owner.journal.active()[1])
        self.restart()
        self.assertEqual(self.transport.calls,1)
        self.assertEqual(len((self.path/'events.jsonl').read_text().splitlines()),2)

    def test_interrupted_journal_commit_replaces_only_the_tail(self):
        self.owner.journal.begin(self.msg(),self.root['session_id'])
        self.owner.session.log.write('{"uncommitted":')
        self.transport.completed=self.transport.has_reply=True
        self.restart()
        events=[json.loads(line) for line in (self.path/'events.jsonl').read_text().splitlines()]
        self.assertEqual([e['request_id'] for e in events],['create','write'])
        self.assertEqual(self.transport.calls,0)

    def test_mismatched_branch_checkpoint_or_state_rejected(self):
        status,row=self.transport.inspect()
        for key,value in [('branch','b1'),('handles',[1]),('version',4),('last_request','other')]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                self.owner.session.verify({**status,key:value},row)
        with self.assertRaises(ValueError):
            self.owner.session.verify(status,dict(row,sun=125))

    def test_bad_boundary_and_invalid_ticks(self):
        for value,error in [('2:1:0','stale_generation'),('1:1:1','stale_observation'),
                            ('1:2:0','stale_observation'),('malformed','invalid_boundary')]:
            self.assertEqual(self.owner.dispatch(self.msg(at=value))['error'],error)
        for ticks in [0,-1,True,1.2,'42',5001]:
            self.assertEqual(self.owner.dispatch(self.msg(params={'ticks':ticks}))['error'],'invalid_ticks')
        self.assertEqual(self.transport.calls,0)

    def test_corrupt_record_is_not_a_failed_action(self):
        with gzip.open(self.path/'000000.jsonl.gz','wb') as f:
            f.write((json.dumps(self.transport.first[1])+'\n').encode())
        def read(op,params):
            return self.owner.dispatch(dict(protocol=VERSION,request_id='r',op=op,params=params,
                                            session_id=self.root['session_id']))
        self.assertEqual(read('record.project',{'id':'create','target':0})['error'],'record_corrupt')
        reply=read('observe',{})
        self.assertTrue(reply['ok'])
        self.assertNotIn('mt',reply['observation'])

    def test_base_excludes_hidden_maintenance(self):
        plan=dict(version='v1',horizon=100,base=[],intervention=[dict(at=0,op='shovel-shell',row=5,col=2)])
        validate(plan)
        with self.assertRaises(ValueError):
            validate(dict(plan,maintenance=True))
        with self.assertRaises(ValueError):
            validate(dict(plan,base=plan['intervention']))
        with self.assertRaises(ValueError):
            validate(dict(plan,base=[dict(at=2,op='plant',slot=6,row=5,col=2)]))

    def test_oversized_frame(self):
        left,right=socket.socketpair()
        with left,right:
            left.sendall(struct.pack('<I',MAX_BYTES+1))
            with self.assertRaises(ValueError):
                receive(right)


if __name__=='__main__':
    unittest.main(verbosity=2)
