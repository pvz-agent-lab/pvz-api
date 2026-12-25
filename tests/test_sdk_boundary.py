"""Public SDK boundary, including imports from a clean interpreter."""
import subprocess
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ClientBoundary(unittest.TestCase):
    def test_only_control_primitives(self):
        subprocess.run([sys.executable, '-B', '-c', """
import importlib.util, sys
sys.modules['pvz_events'] = sys.modules['fe_liangyi'] = None
import pvz_api
from pvz_api import Client, ControlError
assert set(pvz_api.__all__) == {'Client', 'ControlError'}
assert not hasattr(Client, 'compare') and not hasattr(Client, 'run_policy')
for name in ('tactics', 'policies'):
    assert importlib.util.find_spec('pvz_api.' + name) is None
for op in ('request', 'observe', 'advance', 'plant', 'shovel', 'shovel_shell', 'capture', 'checkout', 'release', 'query'):
    assert callable(getattr(Client, op))
"""], cwd=ROOT, check=True)

    def test_legacy_import_identity(self):
        from pvz_api import Client, ControlError
        from pvz_api.trajectory import Recording, FrameRef
        from pvz_control import Client as OldClient, ControlError as OldError
        from pvz_control.trajectory.reader import Recording as OldRecording
        from pvz_control.trajectory import FrameRef as OldFrameRef
        self.assertIs(Client, OldClient)
        self.assertIs(ControlError, OldError)
        self.assertIs(Recording, OldRecording)
        self.assertIs(FrameRef, OldFrameRef)

    def test_card_names(self):
        from pvz_api.brief import card_name
        for kind, expected in [(8,'模仿小喷'),(0,'模仿豌豆'),(14,'模仿冰')]:
            self.assertEqual(card_name(dict(type=48, imitator=kind)), expected)
