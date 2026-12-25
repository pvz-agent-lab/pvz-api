"""No game, running daemon or runs/ directory required."""
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
FIXTURES = TESTS / 'fixtures' / 'trajectory'
sys.path.insert(0, str(TESTS.parent))
from pvz_api.protocol import encode, snapshot_hash
from pvz_api.trajectory import FrameRef, Recording, RecordingError
from pvz_api.trajectory.export_native import export_native


class PublicSamples(unittest.TestCase):
    def test_reader_without_online_or_strategy_modules(self):
        # Run outside this process's import cache.
        subprocess.run([sys.executable, '-B', '-c', """
import sys
for name in ('client', 'policies', 'tactics'):
    sys.modules['pvz_api.' + name] = None
from pvz_api.trajectory import Recording
r = Recording.open('tests/fixtures/trajectory/hammer.pvz')
assert r.branch_ids == ('root', 'keep', 'shovel')
"""], check=True, cwd=TESTS.parent)

    def test_recovery(self):
        recording = Recording.open(FIXTURES / 'recovery.pvz')
        loss, adjusted = recording.branch('b0'), recording.branch('b1')
        self.assertEqual(adjusted.parent, FrameRef('recover02', 's42', 265))
        self.assertEqual(recording.frame(adjusted.parent).tick, 4696)
        self.assertEqual(recording.frame(adjusted.tip).tick, 9796)
        self.assertEqual(recording.frame(FrameRef('recover02', 's72', 234)).tick, 6110)
        comparison = recording.diff('b0', 'b1')
        for diff in (comparison.action, comparison.state):
            self.assertEqual(diff.reason, 'different')
            self.assertEqual(diff.left, FrameRef('recover02', 's44', 1))
            self.assertEqual(diff.right, FrameRef('recover02', 's59', 1))
        same_tick = [a for a in adjusted.actions() if a.tick == 4431]
        self.assertEqual([(a.params['slot'], a.state['sun']) for a in same_tick],
                         [(7, 9465), (3, 9340)])
        terminal = list(loss.transitions())[-1]
        self.assertEqual((terminal.params, terminal.executed_ticks, terminal.outcome),
                         ({'ticks': 70}, 31, 'game_lost'))
        tail = [recording.frame(FrameRef('recover02', 's57', i)) for i in (30, 31)]
        self.assertEqual([(f.tick, f.phase) for f in tail], [(7267, 'fight'), (7267, 'lost')])
        # An independent historical fixture pins all 107 confirmed input segments.
        playback = json.loads((TESTS / 'playback.json').read_text(encoding='utf-8'))
        for branch, suffix in ((loss, 'loss'), (adjusted, 'wave5')):
            actual = [(t.op, t.params, t.receipt['trace_sha256']) for t in branch.transitions()
                      if t.op != 'root' and t.outcome == 'ok']
            wanted = [(s['op'], s['params'], s['trace_sha256'])
                      for s in playback['prefix'] + playback[suffix]]
            self.assertEqual(actual, wanted)

    def test_hammer(self):
        recording = Recording.open(FIXTURES / 'hammer.pvz')
        keep, shovel = recording.branch('keep'), recording.branch('shovel')
        self.assertEqual(keep.parent, shovel.parent)
        self.assertEqual(keep.parent, FrameRef('hammer', 's173', 1))
        self.assertEqual(recording.frame(keep.parent).tick, 5306)

        def shell(ref):
            return next((p['hp'] for p in recording.frame(ref).state['plants']
                         if p['id'] == 3697541123), None)

        self.assertEqual(shell(keep.parent), 3460)
        self.assertEqual(shell(keep.tip), 3436)
        self.assertIsNone(shell(shovel.tip))
        self.assertEqual([(a.tick, a.op) for a in shovel.actions()], [(5306, 'commit.shovel-shell')])
        for branch in (keep, shovel):
            states = [(f.tick, z['state']) for f in branch.frames() if f.tick in (5330, 5331)
                      for z in f.state['zombies'] if z['id'] == 3749380103]
            self.assertEqual(states, [(5330, 70), (5331, 1)])


class NativeExport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.session = root / 'sessions' / 'test'
        self.session.mkdir(parents=True)
        self.path = root / 'record.pvz'
        profile = dict(session_id='test', profile='test', archive_sha256='1'*64,
                       binaries={'libavz.dll': '2'*64}, seed=7)
        (self.session / 'profile.json').write_bytes(encode(profile))
        self.db = sqlite3.connect(root / 'journal.sqlite')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE requests(id,operation,session_id,status,response)')
        self.events = []
        self.add('session.create', 'observe', {'seed': 7}, 1)
        self.add('checkpoint.capture', 'capture', {}, 1)
        self.add('advance', 'advance', {'ticks': 1}, 2)
        self.add('checkout', 'restore', {'checkpoint': 'private-handle'}, 1)
        self.add('advance', 'advance', {'ticks': 1}, 2)
        self.db.commit()

    def add(self, op, kind, params, tick, *, refusal=None, sun=99):
        seq = len(self.events)
        before = self.events[-1]['after'] if seq else None
        branch = 'b0' if seq < 3 else 'b1'
        after = dict(tick=tick, state_version=tick-1, generation=1 if seq < 3 else 2,
                     phase='fight', session_id='test')
        row = dict(tick=tick, n=int(op == 'advance'), event=kind, ui=3, wave=1, sun=sun,
                   refresh=50, cards=[], plants=[], zombies=[], mt='private-rng')
        raw = encode(row) + b'\n'
        trace = f'{seq:06d}.jsonl.gz'
        (self.session / trace).write_bytes(gzip.compress(raw))
        native = dict(seq=seq, frames=1, generation=after['generation'], version=tick-1,
                      code='ok', ui=3, state_hash=snapshot_hash(row), trace=trace,
                      trace_sha256=hashlib.sha256(raw).hexdigest(), executed_ticks=row['n'])
        common = dict(session_id='test', branch=branch, before=before, request_id=f'private-{seq}')
        self.events.append(dict(**common, after=after, op=op, params=params, native=native))
        reply = dict(**common, ok=True, boundary=after, receipt=native, lease='private-lease',
                     state_hash=native['state_hash'])
        if refusal:
            native.update(code=refusal, request_id=common['request_id'], blocked=False)
            reply.update(ok=False, error=refusal)
        elif op == 'checkpoint.capture':
            reply['checkpoint'] = 'private-handle'
        self.db.execute("INSERT INTO requests VALUES(?,?,'test',?,?)",
                        (common['request_id'], op, 'failed' if refusal else 'succeeded', json.dumps(reply)))

    def test_shovel_refusal_does_not_consume_a_frame(self):
        self.add('commit.shovel', 'shovel_plant', dict(plant_id=77), 2, refusal='plant_missing')
        self.add('advance', 'advance', dict(ticks=1), 3)
        self.db.commit()
        self.export()
        record = Recording.open(self.path)
        self.assertEqual(record.header['metadata']['rejections'][0]['code'], 'plant_missing')
        self.assertEqual(list(record.branch('b1').actions()), [])

    def test_verified_refusals_are_not_actions(self):
        self.add('commit.plant', 'plant', dict(slot=1, row=1, col=4), 2, refusal='invalid_target')
        self.add('commit.shovel-shell', 'shovel', dict(row=1, col=4), 2, refusal='no_pumpkin')
        self.add('advance', 'advance', dict(ticks=1), 3)
        self.db.commit()
        self.export()
        recording = Recording.open(self.path)
        audit = recording.header['metadata']['rejections']
        self.assertEqual([(r['seq'], r['code']) for r in audit],
                         [(5, 'invalid_target'), (6, 'no_pumpkin')])
        self.assertEqual(list(recording.branch('b1').actions()), [])
        self.assertEqual(recording.branch('b1').tip, FrameRef('test', 's7', 1))
        self.assertNotIn(b'private-', gzip.decompress(self.path.read_bytes()))

    def test_refusal_cannot_hide_changed_state(self):
        self.add('commit.plant', 'plant', dict(slot=1, row=1, col=4), 2,
                 refusal='card_unavailable', sun=49)
        self.db.commit()
        with self.assertRaisesRegex(ValueError, 'changed state'):
            self.export()
        self.assert_unsealed()

    def test_unconfirmed_or_wrong_refusal_is_not_skipped(self):
        for i, (reason, status) in enumerate([('card_unavailable', 'unknown'),
                                               ('unconfirmed_action', 'failed'),
                                               ('no_pumpkin', 'failed')]):
            with self.subTest(reason=reason):
                self.path = self.path.with_name(f'bad-{i}.pvz')
                self.events = self.events[:5]
                self.db.execute("DELETE FROM requests WHERE id='private-5'")
                self.add('commit.plant', 'plant', dict(slot=1, row=1, col=4), 2, refusal=reason)
                self.db.execute("UPDATE requests SET status=? WHERE id='private-5'", (status,))
                self.db.commit()
                with self.assertRaisesRegex(ValueError, 'unconfirmed'):
                    self.export()
                self.assert_unsealed()

    def export(self):
        (self.session / 'events.jsonl').write_bytes(b''.join(encode(e)+b'\n' for e in self.events))
        export_native(self.session, self.path, record_id='test')

    def assert_unsealed(self):
        with self.assertRaises(RecordingError) as failed:
            Recording.open(self.path)
        self.assertEqual(failed.exception.code, 'unsealed')

    def test_restore_and_projection(self):
        self.export()
        record = Recording.open(self.path)
        self.assertEqual(record.branch('b1').parent, FrameRef('test', 's0', 1))
        self.assertNotIn(b'private-', gzip.decompress(self.path.read_bytes()))

    def test_runtime_scenario_is_checked_and_redacted(self):
        profile = self.session / 'profile.json'
        info = dict(id='private-label', mode=14, source='save', sha256='a'*64, save_sha256='b'*64)
        profile.write_bytes(encode(dict(json.loads(profile.read_bytes()), scenario=info)))
        self.events[0]['params']['scenario'] = info
        for key, response in self.db.execute('SELECT id,response FROM requests').fetchall():
            self.db.execute('UPDATE requests SET response=? WHERE id=?',
                            (json.dumps(dict(json.loads(response), scenario=info)), key))
        self.db.commit()
        self.export()
        root = Recording.open(self.path).header['root']
        self.assertEqual(root['scenario'], {k:v for k,v in info.items() if k != 'id'})
        self.assertNotIn('seed', root)
        self.assertNotIn(b'private-', gzip.decompress(self.path.read_bytes()))
        self.events[0]['params']['scenario'] = dict(info, sha256='c'*64)
        with self.assertRaisesRegex(ValueError, 'invalid session root'):
            self.export()
        self.events[0]['params']['scenario'] = info
        self.db.execute("UPDATE requests SET response=replace(response,?,?) WHERE id='private-2'",
                        ('a'*64,'c'*64))
        self.db.commit()
        self.path = self.path.with_name('mismatch.pvz')
        with self.assertRaisesRegex(ValueError, 'journal scenario mismatch'):
            self.export()
        self.assert_unsealed()

    def test_window_starts_at_capture_and_excludes_incomplete_tail(self):
        rows = b''.join(encode(e) + b'\n' for e in self.events)
        (self.session / 'events.jsonl').write_bytes(rows + b'{"incomplete"')
        export_native(self.session, self.path, record_id='window', first=1, last=4,
                      branch_names={'b0': 'root', 'b1': 'other'})
        record = Recording.open(self.path)
        self.assertEqual(record.branch('other').parent, FrameRef('window', 's1', 1))
        self.assertEqual(record.branch('other').evidence['checkout']['seq'], 3)

    def test_unconfirmed_receipt(self):
        self.db.execute("UPDATE requests SET status='unknown' WHERE id='private-2'")
        self.db.commit()
        with self.assertRaisesRegex(ValueError, 'unconfirmed'):
            self.export()
        self.assert_unsealed()

    def test_unknown_capture_is_not_a_parent(self):
        self.events[3]['params']['checkpoint'] = 'different'
        with self.assertRaisesRegex(ValueError, 'captured parent'):
            self.export()
        self.assert_unsealed()

    def test_missing_journal_reply(self):
        self.db.execute("DELETE FROM requests WHERE operation='checkpoint.capture'")
        self.db.commit()
        with self.assertRaisesRegex(ValueError, 'missing journal'):
            self.export()
        self.assert_unsealed()

    def test_modified_trace(self):
        trace = self.session / '000002.jsonl.gz'
        trace.write_bytes(gzip.compress(gzip.decompress(trace.read_bytes()).replace(b'99', b'98')))
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.export()
        self.assert_unsealed()


if __name__ == '__main__':
    unittest.main()
