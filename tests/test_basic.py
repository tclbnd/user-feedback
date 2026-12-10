import random
import struct
import tempfile
import unittest
from pathlib import Path

from lmomentstat import audit, audit_file


class BasicLmoments(unittest.TestCase):
    def test_symmetric_three_points(self):
        rep = audit([0.0, 1.0, 2.0, 1.0, 4.0, 1.0], shard_rows=2)
        self.assertEqual((rep["ok"], rep["n"], rep["positive"]), (True, 3, 3))
        self.assertAlmostEqual(rep["l1"], 2.0, places=12)
        self.assertAlmostEqual(rep["l2"], 8.0 / 9.0, places=12)
        self.assertAlmostEqual(rep["l_skew"], 0.0, places=12)

    def test_file_roundtrip(self):
        blob = struct.pack("<8sQQdddddd", b"LMOM01\0\0", 3, 0, 0.0, 1.0, 2.0, 1.0, 4.0, 1.0)
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "sample.bin"
            fp.write_bytes(blob)
            rep = audit_file(fp)
            self.assertAlmostEqual(rep["l1"], 2.0, places=12)
            self.assertAlmostEqual(rep["l2"], 8.0 / 9.0, places=12)


class Invariants(unittest.TestCase):
    def setUp(self):
        rng = random.Random(20261210)
        self.atoms = [(rng.uniform(-3, 9), rng.uniform(0.5, 40)) for _ in range(200)]
        self.base = audit([v for a in self.atoms for v in a], shard_rows=7)

    def _flat(self, atoms):
        return [v for a in atoms for v in a]

    def test_shuffle_split_shard_zero_weight(self):
        rng = random.Random(7)
        atoms = list(self.atoms)
        # split every atom into two same-value records
        split = [(x, w / 3.0) for x, w in atoms] + [(x, w - w / 3.0) for x, w in atoms]
        # add legal zero-weight outliers
        split += [(1e308, 0.0), (-1e308, 0.0)]
        rng.shuffle(split)
        for shard in (1, 13, 4096, 100000):
            rep = audit(self._flat(split), shard_rows=shard)
            for k in ("l1", "l2", "l_skew", "l_kurt"):
                self.assertAlmostEqual(rep[k], self.base[k], places=10)

    def test_shift_and_scale(self):
        for d, s in ((1e8, 1.0), (0.0, -2.5), (1e6, 3.0)):
            atoms = [(x * s + d, w) for x, w in self.atoms]
            rep = audit(self._flat(atoms))
            self.assertAlmostEqual(rep["l1"], self.base["l1"] * s + d, delta=1e-8 * max(1.0, abs(d)))
            self.assertAlmostEqual(rep["l2"], self.base["l2"] * abs(s), delta=1e-8 * max(1.0, abs(d)))
            self.assertAlmostEqual(rep["l_skew"], self.base["l_skew"] * (1 if s > 0 else -1), places=8)
            self.assertAlmostEqual(rep["l_kurt"], self.base["l_kurt"], places=8)

    def test_weight_unit_and_layout(self):
        scaled = [(x, w * 1e300) for x, w in self.atoms]
        rep = audit(self._flat(scaled))
        for k in ("l1", "l2", "l_skew", "l_kurt"):
            self.assertAlmostEqual(rep[k], self.base[k], places=8)
        with tempfile.TemporaryDirectory() as td:
            outs = []
            counts = [max(1, int(w * 8)) for _, w in self.atoms]
            for layout in (0, 1):
                fp = Path(td) / f"l{layout}.bin"
                with fp.open("wb") as f:
                    f.write(struct.pack("<8sQQ", b"LMOM01\0\0", len(self.atoms), layout))
                    for (x, _), c in zip(self.atoms, counts):
                        f.write(struct.pack("<dd", x, c / 8.0) if layout == 0 else struct.pack("<dQ", x, c))
                outs.append(audit_file(fp, shard_rows=5))
            for k in ("l1", "l2", "l_skew", "l_kurt"):
                self.assertAlmostEqual(outs[0][k], outs[1][k], places=10)

    def test_extreme_magnitudes(self):
        for s in (1e160, 1e-180):
            rep = audit(self._flat([(x * s, w) for x, w in self.atoms]))
            self.assertAlmostEqual(rep["l1"], self.base["l1"] * s, delta=abs(s) * 1e-8)
            self.assertAlmostEqual(rep["l_skew"], self.base["l_skew"], places=8)
        rep = audit([-1e308, 1.0, 1e308, 1.0])
        self.assertTrue(rep["ok"])
        self.assertAlmostEqual(rep["l1"], 0.0, places=280)

    def test_degenerate_single_value(self):
        rep = audit([5.0, 2.0, 5.0, 3.0, 9.0, 0.0])
        self.assertEqual((rep["l1"], rep["l2"]), (5.0, 0.0))
        self.assertIsNone(rep["l_skew"])
        self.assertIsNone(rep["l_kurt"])


class Validation(unittest.TestCase):
    def test_bad_values(self):
        for rows in ([1.0, -1.0], [float("nan"), 1.0], [1.0, float("inf")],
                     [float("inf"), 0.0], [1.0, 0.0], [1.0], []):
            with self.assertRaises(ValueError, msg=repr(rows)):
                audit(rows)

    def test_bad_types(self):
        for rows in ([1.0, True], ["1.0", 2.0], [None, 1.0], 5, "abc"):
            with self.assertRaises(ValueError, msg=repr(rows)):
                audit(rows)
        for shard in (0, -1, 2.5, "8", True):
            with self.assertRaises(ValueError, msg=repr(shard)):
                audit([1.0, 1.0, 2.0, 1.0], shard_rows=shard)

    def test_bad_files(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            cases = {
                "magic": b"BADMAGIC" + struct.pack("<QQ", 1, 0) + struct.pack("<dd", 1.0, 1.0),
                "short": struct.pack("<8sQQ", b"LMOM01\0\0", 1, 0),
                "extra": struct.pack("<8sQQ", b"LMOM01\0\0", 1, 0) + struct.pack("<dd", 1.0, 1.0) + b"x",
                "layout": struct.pack("<8sQQ", b"LMOM01\0\0", 1, 7) + struct.pack("<dd", 1.0, 1.0),
                "count": struct.pack("<8sQQ", b"LMOM01\0\0", 2, 0) + struct.pack("<dd", 1.0, 1.0),
                "bigcnt": struct.pack("<8sQQ", b"LMOM01\0\0", 1, 1) + struct.pack("<dQ", 1.0, 2**53 + 2),
            }
            for name, blob in cases.items():
                fp = td / name
                fp.write_bytes(blob)
                with self.assertRaises(ValueError, msg=name):
                    audit_file(fp)
            with self.assertRaises(OSError):
                audit_file(td / "missing.bin")


if __name__ == "__main__":
    unittest.main()
