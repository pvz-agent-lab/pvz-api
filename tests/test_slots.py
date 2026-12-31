"""Additional offline checks. PVZ_SLOT_DIR is a fresh PVZ-104 matrix directory."""

import json
import os
import struct
import unittest
from pathlib import Path
from zipfile import ZipFile

from slot_refs import definitions, identities, split, typed, word


class ArenaTests(unittest.TestCase):
    def test_exact_members(self):
        bases = tuple(i * 65536 for i in range(1, 113))
        table = definitions(bases, 10, 10)
        self.assertEqual(len(table), 211)
        self.assertEqual(table[bases[6 + 52]], (52, 0))
        self.assertNotIn(bases[6 + 52] + 1, table)
        self.assertNotIn(bases[6 + 52] + 356, table)

    def test_alias_and_overflow(self):
        bases = tuple(i * 65536 for i in range(1, 113))
        for bad in [0, 1, 0xFFFFFFFC, bases[1], bases[-2]]:
            with self.assertRaises(ValueError):
                definitions(bases[:-1] + (bad,), 10, 10)


def change(b, at, value):
    result = bytearray(b)
    struct.pack_into("<I", result, at, value)
    return bytes(result)


@unittest.skipUnless(os.getenv("PVZ_SLOT_DIR"), "requires local recordings")
class SlotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = Path(os.environ["PVZ_SLOT_DIR"])
        cls.z = ZipFile(cls.base / "fix-fog/snapshots.zip")
        cls.addClassCleanup(cls.z.close)
        cls.a, cls.b = split(cls.z.read("A/0"))
        cls.labels = typed(cls.a, cls.b)

    def test_alias_loss_in_stock(self):
        with ZipFile(self.base / "stock-fog/snapshots.zip") as z:
            c = z.read("C/0")
            start = len(c) - word(c, 4) + 4 + 0x564C + 16
            for side in "AB":
                b = z.read(side + "/0")
                self.assertEqual(c[start : start + 3480], b[start : start + 3480])
                self.assertTrue(
                    all(word(b, start + i * 348 + 4) == word(c, len(c) - 2048) for i in range(10))
                )
                # Address equality would be inconclusive, never evidence of rebinding.
                if word(b, len(b) - 2048) != word(c, len(c) - 2048):
                    self.assertNotEqual(word(b, start + 4), word(b, len(b) - 2048))

    def test_three_way_and_reuse(self):
        m = json.loads((self.base / "fix-fog/run.json").read_bytes())
        self.assertEqual(len(m["commits"]), 302)
        self.assertEqual((m["commits"][1]["sun"], m["commits"][-1]["tick"]), (7800, 899))
        for seq in (0, 1, 2, 119, 301):
            x, y, z = [identities(self.z.read(f"{k}/{seq}")) for k in "CAB"]
            self.assertEqual(x, y)
            self.assertEqual(y, z)
        for side in "CAB":
            roots, b = split(self.z.read(side + "/2"))
            start = len(b) - word(b, 4) + 4 + 0x564C + 16
            for i in range(10):
                row = start + i * 348
                v = word(b, row + 344)
                self.assertTrue(v >> 16 and (v & 65535) == i)
                self.assertEqual(word(b, row + 4), roots[1])

    def test_wrong_board_and_emitter(self):
        addr = next(at for at, key in self.labels.items() if key == ("board",))
        for bad in (0, self.a[0]):
            with self.assertRaises(ValueError):
                typed(self.a, change(self.b, addr, bad))
        ptr = next(at for at, key in self.labels.items() if key == ("emitter.definition", 52, 0))
        with self.assertRaises(ValueError):
            typed(self.a, change(self.b, ptr, word(self.b, ptr) + 1))
        # A different, legal definition passes range checks but must differ by role.
        self.assertNotEqual(self.labels, typed(self.a, change(self.b, ptr, self.a[6])))

    def test_unrelated_byte_stays_visible(self):
        from reference.rc2_audit import classify

        at = next(at for at, key in self.labels.items() if key == ("board",)) + 4
        b = change(self.b, at, word(self.b, at) ^ 1)
        self.assertEqual(typed(self.a, b), self.labels)
        result = classify(self.b, b, verified=True, retired=self.labels)
        self.assertEqual(result["residual"], {"zombies.free": 1})

    def test_old_format_and_generation(self):
        with self.assertRaises(ValueError):
            split(self.b)
        roots, b = split(self.z.read("C/1"))
        from reference.rc2_audit import layout

        at = next(i for n, i, j in layout(b) if n == "effects.links") + 12
        with self.assertRaises(ValueError):
            typed(roots, change(b, at, word(b, at) ^ 65536))


if __name__ == "__main__":
    unittest.main()
