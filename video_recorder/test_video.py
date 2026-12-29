"""Offline tests. Run python3 -m unittest video_recorder.test_video."""
import io
import contextlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pvz_api.trajectory import Recording, Writer
from . import loader, branches, record


class VideoTests(unittest.TestCase):
    def test_independent_visibility_options(self):
        options = ('--hide-fog', '--hide-drops', '--hide-sun')
        for n in range(8):
            args = [flag for i, flag in enumerate(options) if n & (1 << i)]
            opts = record.arguments(['1', 'video', *args])
            layers, mask = record.visibility(opts)
            self.assertEqual(mask, n)
            self.assertEqual(layers, dict(fog=bool(n & 1), drops=bool(n & 2), sun=bool(n & 4)))
        for args in (['1', 'logic', '--hide-fog'], ['1', 'video', '--hide-s']):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                record.arguments(args)

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)
        path = self.path/'sealed.pvz'
        with Writer(path, record_id='match', build={'id': 'test'},
                    root={'source': 'session.create'}, coverage={'state': ['sun'], 'events': []},
                    metadata={'source_session_sha256': '1'*64}) as w:
            def proof(n, gen=1):
                return dict(seq=n, generation=gen, code='ok', trace_sha256='e'*64)

            w.branch('a')
            w.append('a', 's0', op='root', frames=[dict(tick=1, state={'sun': 500})],
                     receipt=proof(0))
            parent = w.append('a', 's1', op='advance', params={'ticks': 5}, executed_ticks=5,
                              frames=[dict(tick=t, state={'sun': 500}) for t in range(2, 7)],
                              receipt=proof(1))
            w.branch('b', parent=parent)
            for n in (2, 3):
                w.append('b', 's'+str(n), op='commit.plant',
                         params=dict(slot=n, row=1, col=n),
                         frames=[dict(tick=6, state={'sun': 500-25*n})], receipt=proof(n, 2))
        self.record = Recording.open(path)

    def plan(self, name):
        return loader.prepare(loader.select(self.record, name), 1, 20)

    def test_same_tick_and_rewind(self):
        a, b = self.plan('a'), self.plan('b')
        self.assertEqual([f['tick'] for f in b['frames']], [1, 6])
        self.assertEqual([f['segment_id'] for f in b['frames']], ['s0', 's3'])
        self.assertEqual([f['generation'] for f in b['frames']], [1, 2])
        for plan in (a, b):
            for i, row in enumerate(plan['frames']):
                row['media'] = i
        first, timeline = branches.splice(a['frames'], b['frames'])
        self.assertEqual(first, 1)
        self.assertEqual([(f['media'], f['branch']) for f in timeline],
                         [(0, 'a'), (1, 'a'), (2, 'b')])
        with self.assertRaisesRegex(ValueError, 'no divergent'):
            branches.splice(a['frames'], a['frames'])

    def test_reject_incomplete_evidence(self):
        with self.assertRaises(ValueError):
            loader.select(self.record, 'a', (self.record, 'b'))
        with self.assertRaisesRegex(ValueError, 'full native'):
            loader.command(SimpleNamespace(op='advance', params={}, outcome='prefix', segment_id='s1'))
        with self.assertRaisesRegex(ValueError, 'fps'):
            loader.prepare([], 0, 30)

    def test_signed_target(self):
        self.assertEqual(loader.command(SimpleNamespace(op='commit.collect',
                         params={'item_id': 0xffffffff})), ['collect', -1, 0, 0])

    def test_missing_or_short_frame(self):
        with patch.object(record, 'BOX', self.path):
            for short in (False, True):
                if short:
                    (self.path/'frame-0').write_bytes(b'one')
                errors = []
                record.consume([dict(tick=6)], SimpleNamespace(poll=lambda: 2),
                               SimpleNamespace(stdin=io.BytesIO()), threading.Event(), errors)
                self.assertIn('media=0 tick=6', errors[0])
                self.assertIn('short frame' if short else 'missing frame', errors[0])

    def test_missing_state_row(self):
        path = self.path/'reply'
        path.write_bytes(b'')
        with self.assertRaisesRegex(ValueError, 'missing state'):
            record.inspect_reply(path, {'count': 1}, 0, None, False)

    def test_reject_wrong_public_frame(self):
        path = self.path/'reply'
        path.write_text(json.dumps(dict(tick=9))+'\n')
        with patch.object(record, '_project', return_value={}):
            with self.assertRaisesRegex(ValueError, 'boundary 1, tick 9'):
                record.inspect_reply(path, {'count': 1, 'public': ['bogus']}, 0,
                                     record.hashlib.sha256(), False)
