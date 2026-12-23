"""Source/kit integrity tests. No Docker, game, toolchain or network required."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux worker build")
class NativeBuild(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = self.base / "AvZ"
        self.repo.mkdir()
        self.pin = self.base / "tools" / "pin_avz.sh"
        self.pin.parent.mkdir()
        shutil.copyfile(ROOT / "tools" / "pin_avz.sh", self.pin)
        (self.base / "native" / "online").mkdir(parents=True)
        self.git("init", "-q")
        for f in ["inc/a.h", "src/a.cpp", "tools/injector/src/i.cpp",
                  "tools/en1051/build.sh", "LICENSE"]:
            p = self.repo / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("first")
        self.git("add", ".")
        self.commit()
        self.revision = self.git("rev-parse", "HEAD")
        subprocess.run(["bash", self.pin, self.repo, self.revision], check=True)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def commit(self):
        self.git("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                 "commit", "-qam", "test")

    def prepare(self, source, dest):
        return subprocess.run(["bash", self.pin, "--prepare", source, dest],
                              capture_output=True, text=True)

    def test_uses_locked_commit_even_after_head_moves(self):
        (self.repo / "src/a.cpp").write_text("second")
        self.commit()
        export = self.base / "export"
        self.prepare(self.repo, export).check_returncode()
        self.assertEqual("first", (export / "src/a.cpp").read_text())
        self.prepare(export, self.base / "clean").check_returncode()
        (export / "src/a.cpp").write_text("edited")
        failure = self.prepare(export, self.base / "tampered")
        self.assertNotEqual(0, failure.returncode)
        self.assertIn("digest mismatch", failure.stderr)

    def test_pin_rejects_branch(self):
        result = subprocess.run(["bash", self.pin, self.repo, "HEAD"], capture_output=True)
        self.assertNotEqual(0, result.returncode)

    def test_changed_kit_is_rejected_before_docker(self):
        kit = self.base / "kit"
        kit.write_bytes(b"edited")
        result = subprocess.run(["bash", ROOT / "tools/assemble_worker.sh", kit,
                                 "0" * 64, "unused", "unused"], capture_output=True)
        self.assertNotEqual(0, result.returncode)
        self.assertIn(b"digest mismatch", result.stderr)
