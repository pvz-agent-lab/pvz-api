"""Offline checks. PVZ_HANDOFF_DIR selects a local --single 1046 recording."""
from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
import struct
import unittest
from zipfile import ZipFile

from native_handoff import Frame, Trial, pool_state, schedule, verdict


class ComparisonTests(unittest.TestCase):
    def test_schedule(self):
        runs = list(schedule(139, 49))
        self.assertEqual(len(runs), 55)
        self.assertEqual(runs[:3], [(0, 45), (1, 40), (0, 35)])
        self.assertEqual(sum(n for _, n in runs), 1381)

    def test_unexplained_bytes_prevent_equality(self):
        original = Frame({'tick': 2}, {}, b'abc', b'a', {}, ())
        with ZipFile(BytesIO(), 'w') as store:
            trial = Trial('test', store)
            trial.compare(original, replace(original, blob=b'abd'))
            self.assertEqual(trial.first_byte['offset'], 2)
            self.assertEqual(verdict([trial.result()])[1:], ('incomparable', 2))

    def test_wrong_binding(self):
        original = Frame({'tick': 2}, {}, b'abc', b'a', {}, (False,))
        with ZipFile(BytesIO(), 'w') as store:
            trial = Trial('test', store)
            trial.compare(original, replace(original, blob=b'axy', resolved=(True,)))
            self.assertEqual(trial.first['plant_binding'], 2)
            self.assertEqual(verdict([trial.result()]), ('failed', 'different', 1))


@unittest.skipUnless(os.getenv('PVZ_HANDOFF_DIR'), 'requires a private single-handoff run')
class ParticleLifetimeTests(unittest.TestCase):
    def test_expired_id_stays_expired_on_slot_reuse(self):
        folder = Path(os.environ['PVZ_HANDOFF_DIR'])
        report = json.loads((folder/'report.json').read_text())
        self.assertEqual(report['receiver_tick'], 1046)

        def state(name):
            blob = store.read(name)
            length, = struct.unpack_from('<I', blob, 4)
            return pool_state(blob, len(blob)-length)

        with ZipFile(folder/'snapshots.zip') as store:
            parent, before = state('parent/1169')
            self.assertEqual(parent['systems'][0], 15)  # free-list head
            self.assertFalse(before[8])
            control, expected = state('reference/1170')
            actual, after = state('single/1170')
            self.assertFalse(expected[8])
            self.assertGreater(control['systems'][4][15] >> 16, 0)
            self.assertFalse(after[8], 'stale plant reference resolved to the new system')
            self.assertEqual(control, actual)
            self.assertEqual(state('reference/1179'), state('single/1179'))
        trial, = report['trials']
        self.assertEqual((trial['compared'], trial['loads']), (86, 1))
        self.assertEqual(trial['first'], {})
        self.assertEqual(report['regression'], 'passed')
        if trial['raw_mismatches']:
            self.assertEqual(report['full_snapshot'], 'incomparable')


if __name__ == '__main__':
    unittest.main()
