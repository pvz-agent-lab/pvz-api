"""Synthetic history and storage failures, independent of any native game instance."""
import gzip
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pvz_control.trajectory import FrameRef, Recording, RecordingError, Writer


def sample(tick, sun=100):
    return {'tick': tick, 'state': {} if sun is None else {'sun': sun}}


def advance(writer, name, sid, start, count, **kwargs):
    return writer.append(name, sid, op='advance', params={'ticks': count}, executed_ticks=count,
                         frames=(sample(t) for t in range(start + 1, start + count + 1)), **kwargs)


class Trajectory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'test.pvz'

    def create(self):
        writer = Writer(self.path, record_id='R', build={'name': 'synthetic'}, root={'id': 'start'},
                        coverage={'state': ['sun'], 'events': []})
        writer.branch('A')
        self.start = writer.append('A', 'root', op='root', frames=[sample(5876)])
        return writer

    def test_fork_inside_segment_keep_original_suffix_and_append_parent(self):
        fork = FrameRef('R', 'S', 234)
        with self.create() as w:
            end = advance(w, 'A', 'S', 5876, 500, receipt={'updates': 500})
            w.branch('B', parent=fork)
            planted = w.append('B', 'ice', op='commit.plant', params=dict(slot=1, row=1, col=1),
                               expected_tip=fork, frames=[sample(6110, 25)])
            w.branch('C', parent=planted)
            with self.assertRaisesRegex(RecordingError, 'stale_tip'):
                advance(w, 'A', 'later', 6376, 10, expected_tip=fork)
            advance(w, 'A', 'later', 6376, 10, expected_tip=end)
            advance(w, 'B', 'other', 6110, 1)

        record = Recording.open(self.path)
        a, b = record.branch('A'), record.branch('B')
        self.assertEqual([f.tick for f in a.frames()], list(range(5876, 6387)))
        self.assertEqual([f.tick for f in b.frames()], list(range(5876, 6111)) + [6110, 6111])
        self.assertEqual(b.parent, fork)
        self.assertEqual(record.branch('C').tip, planted)
        self.assertEqual(list(b.frames(start=fork))[1].ref, planted)
        with self.assertRaises(ValueError):
            list(b.frames(start=end))
        full, prefix = list(a.transitions())[1], list(b.transitions())[1]
        self.assertEqual((full.after, full.executed_ticks, full.outcome), (end, 500, 'ok'))
        self.assertEqual((prefix.after, prefix.executed_ticks, prefix.outcome), (fork, 234, 'prefix'))
        self.assertEqual((full.sha256, full.receipt), (prefix.sha256, prefix.receipt))
        lines = gzip.decompress(self.path.read_bytes()).splitlines(keepends=True)
        self.assertEqual(full.sha256, hashlib.sha256(lines[3]).hexdigest())
        self.assertEqual(len(json.loads(lines[3])['frames']), 500)
        self.assertEqual(record.frame(end).tick, 6376)
        record.frame(end).state.clear()
        self.assertEqual(record.frame(end).state, {'sun': 100})

    def test_action_and_state_divergence_are_independent(self):
        with self.create() as w:
            for i, (name, slot, sun) in enumerate([('A', 1, 99), ('B', 2, 98), ('copy', 1, 99),
                                                    ('gap', 1, None)]):
                if i:
                    w.branch(name, parent=self.start)
                w.append(name, name + '-plant', op='commit.plant', params=dict(row=1, col=1, slot=slot),
                         frames=[sample(5876)], receipt={'request': i, 'generation': i})
                w.append(name, name + '-step', op='advance', params={'ticks': 1},
                         executed_ticks=1, frames=[sample(5877, sun)])
        record = Recording.open(self.path)
        diff = record.diff('A', 'B')
        self.assertEqual(diff.action.left.segment_id, 'A-plant')
        self.assertEqual(diff.state.right.segment_id, 'B-step')
        self.assertIsNone(record.diff('copy', 'A').action)
        self.assertIsNone(record.diff('copy', 'A').state)
        self.assertEqual(record.diff('A', 'gap').state.reason, 'gap')

    def test_segment_size_is_not_an_input_difference(self):
        with self.create() as w:
            w.branch('B', parent=self.start)
            advance(w, 'A', 'two', 5876, 2)
            advance(w, 'B', 'first', 5876, 1)
            advance(w, 'B', 'last', 5877, 1)
        diff = Recording.open(self.path).diff('A', 'B')
        self.assertIsNone(diff.action)
        self.assertIsNone(diff.state)

    def test_round_end_needs_flags_and_stops_the_branch(self):
        with self.create() as w:
            args=dict(op='advance',params={'ticks':10},outcome='round_complete',
                      executed_ticks=2,frames=[sample(5877),dict(sample(5878),phase='round_complete')])
            for proof in ({},dict(previous_flags=2022,flags=2024,ui=3),
                          dict(previous_flags=2022,flags=2022,ui=2)):
                with self.assertRaises(RecordingError):
                    w.append('A','bad',receipt=proof,**args)
            end=w.append('A','done',receipt=dict(previous_flags=2022,flags=2024,ui=2),**args)
            with self.assertRaises(RecordingError):
                advance(w,'A','invalid',5878,1)
        r=Recording.open(self.path)
        self.assertEqual(r.frame(end).phase,'round_complete')
        self.assertEqual(list(r.branch('A').transitions())[-1].receipt['flags'],2024)

    def test_unconfirmed_result_does_not_move_tip_and_loss_blocks_writes(self):
        with self.create() as w:
            for ref in (FrameRef('other', 'root', 1), FrameRef('R', 'root', 2)):
                with self.assertRaises(RecordingError):
                    w.branch('bad', parent=ref)
            with self.assertRaises(RecordingError):
                advance(w, 'A', 'unknown', 5876, 1, outcome='unknown')
            with self.assertRaises(RecordingError):
                advance(w, 'A', 'root', 5876, 1)
            partial = w.append('A', 'ok', op='advance', expected_tip=self.start,
                               params={'ticks': 20}, frames=[sample(5877)], executed_ticks=1,
                               outcome='partial')
            terminal = w.append('A', 'loss', op='advance', params={'ticks': 2}, executed_ticks=1,
                                expected_tip=partial, outcome='game_lost',
                                frames=[dict(sample(5877), phase='lost')])
            with self.assertRaises(RecordingError):
                advance(w, 'A', 'bad', 5877, 1)
        record = Recording.open(self.path)
        self.assertEqual(record.branch('A').tip, terminal)
        self.assertEqual(record.frame(terminal).phase, 'lost')
        with self.assertRaises(ValueError):
            w.branch('late', parent=partial)
        with self.assertRaises(FileExistsError):
            self.create()

    def test_corruption_classes(self):
        with self.create() as w:
            advance(w, 'A', 'S', 5876, 2)
        blob = self.path.read_bytes()
        lines = gzip.decompress(blob).splitlines(keepends=True)
        for code, data in [
            ('unsealed', gzip.compress(b''.join(lines[:-1]))),
            ('truncated', blob[:-4]),
            ('missing_segment', gzip.compress(b''.join(lines[:3] + lines[4:]))),
            ('corrupt', gzip.compress(b''.join(lines).replace(b'"sun":100', b'"sun":200'))),
            ('corrupt', gzip.compress(b''.join(lines + [lines[-1]]))),
            ('unsupported_version', gzip.compress(b''.join(lines).replace(b'/0.1', b'/2.0'))),
        ]:
            with self.subTest(code=code):
                self.path.write_bytes(data)
                with self.assertRaises(RecordingError) as exc:
                    Recording.open(self.path)
                self.assertEqual(exc.exception.code, code)

    def test_no_seal_on_exception(self):
        with self.assertRaisesRegex(RuntimeError, 'interrupt'):
            with self.create():
                raise RuntimeError('interrupt')
        with self.assertRaisesRegex(RecordingError, 'unsealed'):
            Recording.open(self.path)


if __name__ == '__main__':
    unittest.main()
