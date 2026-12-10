import math
import random
import struct
import tempfile
import unittest
from pathlib import Path

from distcmp import audit, audit_file

MAGIC = b"DCMP01\0\0"
DBL_MAX = 1.7976931348623157e308


def write_binary(path, rows, layout=0, *, n=None, layout_id=None,
                 magic=MAGIC, extra=b"", truncate=0):
    fmt = struct.Struct("<ddd") if layout == 0 else struct.Struct("<ddQ")
    payload = b"".join(
        fmt.pack(float(x), float(w), float(g) if layout == 0 else int(g))
        for x, w, g in rows
    )
    header = struct.pack(
        "<8sQQ",
        magic,
        len(rows) if n is None else n,
        layout if layout_id is None else layout_id,
    )
    blob = header + payload + extra
    if truncate:
        blob = blob[:-truncate]
    Path(path).write_bytes(blob)


class NumericalContractTests(unittest.TestCase):
    def test_negative_positive_tie_uses_smallest_coordinate(self):
        rows = [(1.0, 1.0, 0), (2.0, 1.0, 1),
                (3.0, 1.0, 1), (4.0, 1.0, 0)]
        rep = audit(rows, shard_rows=2)
        self.assertEqual(rep["unique_points"], 4)
        self.assertEqual(rep["ks_stat"], 0.5)
        self.assertEqual(rep["ks_at"], 1.0)
        self.assertEqual(rep["ks_signed"], 0.5)
        self.assertAlmostEqual(rep["w1_distance"], 1.0, places=12)
        self.assertAlmostEqual(rep["w1_normalized"], 1.0 / 3.0, places=12)

    def test_split_minus_zero_shuffle_and_shard_are_stable(self):
        rows = [
            (1.0, 0.5, 0), (1.0, 0.5, 0),
            (2.0, 0.25, 1), (2.0, 0.75, 1),
            (3.0, 0.5, 1), (3.0, 0.5, 1),
            (4.0, 0.25, 0), (4.0, 0.75, 0),
            (-0.0, 0.0, 0), (0.0, 0.0, 1),
        ]
        expected = audit(rows, shard_rows=1)
        shuffled = rows[:]
        random.Random(9182).shuffle(shuffled)
        for shard in (1, 2, 7, 4096, 10**100):
            rep = audit(shuffled, shard_rows=shard)
            self.assertEqual(rep["unique_points"], expected["unique_points"])
            self.assertEqual(rep["ks_at"], 1.0)
            self.assertAlmostEqual(rep["ks_stat"], 0.5, places=14)
            self.assertAlmostEqual(rep["ks_signed"], 0.5, places=14)
            self.assertAlmostEqual(rep["w1_distance"], expected["w1_distance"], places=12)
            self.assertAlmostEqual(rep["w1_normalized"], expected["w1_normalized"], places=12)

    def test_many_tiny_fragments_shuffle_and_layouts(self):
        rows = [(0.0, 1.0, 0)]
        rows.extend((0.0, 1e-12, 0) for _ in range(4000))
        rows.append((1.0, 1.0, 1))
        expected_weight = 1.0 + 4000.0 * 1e-12
        rep = audit(rows, shard_rows=37)
        self.assertAlmostEqual(rep["weight_0"], expected_weight, places=15)
        self.assertEqual(rep["unique_points"], 2)
        self.assertEqual((rep["ks_at"], rep["ks_signed"], rep["w1_distance"]),
                         (0.0, 1.0, 1.0))

        shuffled = rows[:]
        random.Random(517).shuffle(shuffled)
        shuffled_rep = audit(shuffled, shard_rows=1)
        self.assertEqual(shuffled_rep["weight_0"], rep["weight_0"])
        self.assertEqual(shuffled_rep["ks_at"], rep["ks_at"])
        self.assertEqual(shuffled_rep["ks_signed"], rep["ks_signed"])
        self.assertEqual(shuffled_rep["w1_distance"], rep["w1_distance"])

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            for layout in (0, 1):
                path = td / f"fragments-{layout}.bin"
                write_binary(path, rows, layout)
                file_rep = audit_file(path, shard_rows=13)
                self.assertEqual(file_rep["n"], len(rows))
                self.assertEqual(file_rep["positive"], len(rows))
                self.assertEqual(file_rep["unique_points"], 2)
                self.assertEqual(file_rep["weight_0"], rep["weight_0"])
                self.assertEqual(file_rep["weight_1"], rep["weight_1"])
                self.assertEqual(file_rep["ks_at"], rep["ks_at"])
                self.assertEqual(file_rep["ks_signed"], rep["ks_signed"])
                self.assertEqual(file_rep["w1_distance"], rep["w1_distance"])

    def test_identical_and_single_point_degenerate_values(self):
        same = [(1.0, 2.0, 0), (2.0, 3.0, 0),
                (1.0, 2.0, 1), (2.0, 3.0, 1),
                (1e308, 0.0, 0)]
        rep = audit(same)
        self.assertEqual((rep["unique_points"], rep["ks_stat"],
                          rep["ks_signed"], rep["ks_at"]), (2, 0.0, 0.0, 1.0))
        single = audit([(-0.0, 1.0, 0), (0.0, 2.0, 1)])
        self.assertEqual(single["unique_points"], 1)
        self.assertEqual(single["ks_at"], 0.0)
        self.assertEqual(math.copysign(1.0, single["ks_at"]), 1.0)
        self.assertEqual(single["w1_distance"], 0.0)
        self.assertEqual(single["w1_normalized"], 0.0)

    def test_extreme_span_never_confuses_subtraction_and_overflow(self):
        finite = [
            (-1.2e308, 1.0, 0), (-1.2e308, 1.0, 1),
            (1.2e308, 1.0, 0), (1.2e308, 3.0, 1),
        ]
        rep = audit(finite)
        self.assertTrue(math.isfinite(rep["w1_distance"]))
        self.assertTrue(math.isfinite(rep["w1_normalized"]))
        self.assertTrue(0.0 <= rep["w1_normalized"] <= 1.0)
        self.assertTrue(math.isclose(rep["w1_distance"], 6.0e307, rel_tol=1e-12))
        self.assertTrue(math.isclose(rep["w1_normalized"], 0.25, rel_tol=1e-12))

        boundary = [(-DBL_MAX, 1.0, 0), (DBL_MAX, 1.0, 0), (DBL_MAX, 2.0, 1)]
        rep = audit(boundary)
        self.assertEqual(rep["w1_distance"], DBL_MAX)
        self.assertTrue(math.isfinite(rep["w1_normalized"]))

        with self.assertRaises(OverflowError):
            audit([(-DBL_MAX, 1.0, 0), (DBL_MAX, 1.0, 1)])
        with self.assertRaises(OverflowError):
            audit([(0.0, 1e308, 0), (1.0, 1e308, 0), (2.0, 1e308, 1)])

    def test_subnormal_coordinate_scale(self):
        rows = [(-1e-320, 1.0, 0), (0.0, 1.0, 1),
                (1e-320, 1.0, 0), (1e-320, 1.0, 1)]
        rep = audit(rows)
        self.assertTrue(math.isfinite(rep["w1_distance"]) and rep["w1_distance"] > 0.0)
        self.assertTrue(math.isclose(rep["w1_normalized"], 0.25, rel_tol=1e-10))

    def test_invariants(self):
        base = [(1.0, 1.0, 0), (2.0, 2.0, 0), (3.0, 1.0, 0),
                (2.0, 1.0, 1), (4.0, 2.0, 1), (5.0, 1.0, 1)]
        ref = audit(base)

        for shift in (10.0, -12345.678, 1e9, 1e12):
            moved = audit([(x + shift, w, g) for x, w, g in base])
            self.assertEqual(moved["ks_stat"], ref["ks_stat"])
            self.assertEqual(moved["ks_signed"], ref["ks_signed"])
            self.assertEqual(moved["w1_distance"], ref["w1_distance"])
            self.assertAlmostEqual(moved["ks_at"], ref["ks_at"] + shift, places=6)
            self.assertAlmostEqual(moved["w1_normalized"], ref["w1_normalized"], places=12)

        for scale, bias in ((2.0, 10.0), (0.5, -3.0), (1e-100, 0.0), (1e100, 1.0)):
            scaled = audit([(scale * x + bias, w, g) for x, w, g in base])
            self.assertAlmostEqual(scaled["ks_stat"], ref["ks_stat"], places=12)
            self.assertAlmostEqual(scaled["w1_normalized"], ref["w1_normalized"], places=12)
            self.assertTrue(math.isclose(scaled["w1_distance"],
                                         scale * ref["w1_distance"], rel_tol=1e-10))
            self.assertTrue(math.isclose(scaled["ks_at"],
                                         scale * ref["ks_at"] + bias, rel_tol=1e-10))

        swapped = audit([(x, w, 1 - g) for x, w, g in base])
        self.assertEqual(swapped["ks_stat"], ref["ks_stat"])
        self.assertEqual(swapped["ks_at"], ref["ks_at"])
        self.assertEqual(swapped["w1_distance"], ref["w1_distance"])
        self.assertEqual(swapped["w1_normalized"], ref["w1_normalized"])
        self.assertEqual(swapped["ks_signed"], -ref["ks_signed"])
        self.assertEqual(swapped["weight_0"], ref["weight_1"])
        self.assertEqual(swapped["weight_1"], ref["weight_0"])

        for factor in (2.0, 0.5, 1000.0, 1e-100):
            scaled_w = audit([(x, w * factor, g) for x, w, g in base])
            self.assertAlmostEqual(scaled_w["ks_stat"], ref["ks_stat"], places=12)
            self.assertAlmostEqual(scaled_w["ks_signed"], ref["ks_signed"], places=12)
            self.assertAlmostEqual(scaled_w["w1_distance"], ref["w1_distance"], places=10)
            self.assertAlmostEqual(scaled_w["w1_normalized"], ref["w1_normalized"], places=12)


class ValidationTests(unittest.TestCase):
    def test_python_input_validation(self):
        valid = [(1.0, 1.0, 0), (2.0, 1.0, 1)]
        self.assertTrue(audit(valid, shard_rows=10**100)["ok"])
        invalid_rows = [
            [],
            [1.0, 2.0, 0.0, 3.0],
            [(1.0, 1.0, 2)],
            [(1.0, 1.0, 2.0)],
            [(1.0, -1.0, 0), (2.0, 1.0, 1)],
            [(float("nan"), 0.0, 0), (1.0, 1.0, 1)],
            [(1.0, float("inf"), 0), (2.0, 1.0, 1)],
            [(1.0, 1.0, float("nan")), (2.0, 1.0, 1)],
            [(1.0, 0.0, 0), (2.0, 0.0, 1)],
            [(1.0, 1.0, 0), (2.0, 0.0, 1)],
            [(True, 1.0, 0), (2.0, 1.0, 1)],
            [("x", 1.0, 0), (2.0, 1.0, 1)],
            b"DCMP01",
            "DCMP01",
            None,
            123,
        ]
        for rows in invalid_rows:
            with self.subTest(rows=rows):
                with self.assertRaises(ValueError):
                    audit(rows)

        for shard in (0, -1, 1.5, "4096", True, None):
            with self.subTest(shard=shard):
                with self.assertRaises(ValueError):
                    audit(valid, shard_rows=shard)

    def test_binary_layouts_and_malformed_files(self):
        rows = [(1.0, 1.0, 0), (2.0, 1.0, 0),
                (3.0, 1.0, 1), (4.0, 1.0, 1)]
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            for layout in (0, 1):
                path = td / f"layout{layout}.bin"
                write_binary(path, rows, layout)
                rep = audit_file(path, shard_rows=2)
                self.assertEqual((rep["unique_points"], rep["ks_at"],
                                  rep["ks_signed"]), (4, 2.0, 1.0))
                self.assertAlmostEqual(rep["w1_normalized"], 2.0 / 3.0, places=12)
                self.assertEqual(audit_file(path, shard_rows=10**80)["ks_stat"], 1.0)

            malformed = {
                "empty": b"",
                "short": b"DCMP01",
            }
            for name, blob in malformed.items():
                path = td / f"{name}.bin"
                path.write_bytes(blob)
                with self.subTest(file=name):
                    with self.assertRaises(ValueError):
                        audit_file(path)

            cases = [
                ("magic", dict(magic=b"BADMAGIC")),
                ("layout", dict(layout_id=9)),
                ("truncated", dict(truncate=3)),
                ("extra", dict(extra=b"\0")),
                ("nzero", dict(n=0)),
            ]
            for name, kwargs in cases:
                path = td / f"{name}.bin"
                write_binary(path, rows, **kwargs)
                with self.subTest(file=name):
                    with self.assertRaises(ValueError):
                        audit_file(path)

            bad_group0 = [(1.0, 1.0, 0), (2.0, 1.0, 2.0),
                          (3.0, 1.0, 1), (4.0, 1.0, 1)]
            path = td / "bad-group0.bin"
            write_binary(path, bad_group0, 0)
            with self.assertRaises(ValueError):
                audit_file(path)

            bad_group1 = [(1.0, 1.0, 0), (2.0, 1.0, 3),
                           (3.0, 1.0, 1), (4.0, 1.0, 1)]
            path = td / "bad-group1.bin"
            write_binary(path, bad_group1, 1)
            with self.assertRaises(ValueError):
                audit_file(path)

            nan_zero = [(float("nan"), 0.0, 0), (2.0, 1.0, 0), (3.0, 1.0, 1)]
            path = td / "nan-zero.bin"
            write_binary(path, nan_zero, 0)
            with self.assertRaises(ValueError):
                audit_file(path)

            with self.assertRaises(OSError):
                audit_file(td / "missing.bin")


if __name__ == "__main__":
    unittest.main()
