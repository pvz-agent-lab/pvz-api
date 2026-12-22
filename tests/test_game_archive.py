"""Worker input tests with synthetic ZIP members. No game or Docker required."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from pvz_control.workers.wine import game


class GameArchive(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / 'input.zip'
        self.install = self.root / 'game'
        self.files = {name: name.encode() for name in (*game.BINARIES, *game.ASSETS)}
        hashes = {k: hashlib.sha256(self.files[k]).hexdigest() for k in game.BINARIES}
        expected = patch.object(game, 'BINARIES', hashes)
        expected.start()
        self.addCleanup(expected.stop)

    def pack(self, prefix=''):
        with ZipFile(self.archive, 'w') as archive:
            for name, data in self.files.items():
                archive.writestr(prefix + name, data)

    def test_root_and_allowlist(self):
        self.files['../unexpected'] = b'ignored'
        self.files['userdata/users.dat'] = b'ignored'
        self.files['BASS.DLL'] = self.files.pop('bass.dll')
        self.pack()
        game.prepare(self.archive, self.install)
        self.assertTrue((self.install / 'bass.dll').is_file())
        self.assertFalse((self.root / 'unexpected').exists())
        self.assertFalse((self.install / 'userdata').exists())

    def test_mixed_or_ambiguous_roots(self):
        self.files['other/PlantsVsZombies.exe'] = b'duplicate'
        self.pack('game/')
        with self.assertRaisesRegex(ValueError, 'expected one'):
            game.prepare(self.archive, self.install)

    def test_duplicate_normalized_member(self):
        self.files['BASS.DLL'] = b'duplicate'
        self.pack()
        with self.assertRaisesRegex(ValueError, 'ambiguous game file'):
            game.prepare(self.archive, self.install)

    def test_changed_input_between_hash_and_mount(self):
        self.pack()
        with self.assertRaisesRegex(ValueError, 'changed during startup'):
            game.prepare(self.archive, self.install, '0'*64)
        self.assertFalse(self.install.exists())
