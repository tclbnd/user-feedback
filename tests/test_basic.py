from pathlib import Path
import math
import random
import struct
import tempfile
import unittest

import pcastat


class BasicPcaTests(unittest.TestCase):
    def test_small_orthogonal_axes(self):
        rows = [
            -2.0, -1.0, 1.0,
            -2.0,  1.0, 1.0,
             2.0, -1.0, 1.0,
             2.0,  1.0, 1.0,
        ]
        res = pcastat.audit(rows, 2, k=1)
        self.assertTrue(res["ok"])
        self.assertEqual(res["n"], 4)
        self.assertEqual(res["positive"], 4)
        self.assertAlmostEqual(res["eigenvalues"][0], 4.0, places=9)
        self.assertAlmostEqual(res["eigenvalues"][1], 1.0, places=9)
        self.assertAlmostEqual(res["total_variance"], 5.0, places=9)
        self.assertAlmostEqual(res["cumulative_k"], 0.8, places=9)
        self.assertAlmostEqual(res["reconstruction_mse"], 1.0, places=9)
        self.assertAlmostEqual(res["condition_number"], 4.0, places=9)

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "s.bin"
            pcastat.generate(p, rows=60, features=4, seed=11)
            res = pcastat.audit_file(p, k=2)
            self.assertTrue(res["ok"])
            self.assertEqual(res["features"], 4)
            self.assertAlmostEqual(sum(res["explained_ratio"]), 1.0, places=9)

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            pcastat.audit([1.0, 2.0, -1.0], 2, k=1)
        with self.assertRaises(ValueError):
            pcastat.audit([1.0, 2.0, 1.0], 2, k=3)


class RobustnessPcaTests(unittest.TestCase):
    @staticmethod
    def _random_rows(p, n=240, seed=57, weights=True):
        rng = random.Random(seed)
        rows = []
        for i in range(n):
            z1 = rng.gauss(0.0, 2.0)
            z2 = rng.gauss(0.0, 1.0)
            for j in range(p):
                rows.append(
                    (0.8 if j % 2 == 0 else -0.4) * z1
                    + (0.3 * (j % 3) - 0.2) * z2
                    + rng.gauss(0.0, 0.35 + 0.05 * j)
                )
            if weights:
                rows.append(0.0 if i % 31 == 0 else 0.5 + (i % 7) * 0.25)
            else:
                rows.append(1.0)
        return rows

    @staticmethod
    def _orthonormal(p, seed=3):
        rng = random.Random(seed)
        a = [[rng.gauss(0.0, 1.0) for _ in range(p)] for _ in range(p)]
        q = []
        for c in range(p):
            v = [a[r][c] for r in range(p)]
            for vec in q:
                d = sum(v[k] * vec[k] for k in range(p))
                v = [v[k] - d * vec[k] for k in range(p)]
            norm = math.sqrt(sum(x * x for x in v))
            q.append([x / norm for x in v])
        return q

    @staticmethod
    def _rotate(rows, p, q):
        stride = p + 1
        out = []
        for i in range(len(rows) // stride):
            base = i * stride
            x = rows[base:base + p]
            w = rows[base + p]
            out.extend(sum(q[a][j] * x[j] for j in range(p)) for a in range(p))
            out.append(w)
        return out

    @staticmethod
    def _shift(rows, p, offsets):
        stride = p + 1
        out = []
        for i in range(len(rows) // stride):
            base = i * stride
            out.extend(rows[base + j] + offsets[j] for j in range(p))
            out.append(rows[base + p])
        return out

    @staticmethod
    def _assert_close(testcase, x, y, rtol=1e-7, atol=1e-9, label=""):
        testcase.assertTrue(
            math.isfinite(x) and math.isfinite(y)
            and math.isclose(x, y, rel_tol=rtol, abs_tol=atol),
            "not close %s: %r vs %r (rtol=%s atol=%s)" % (label, x, y, rtol, atol),
        )

    @classmethod
    def _assert_spectrum_close(cls, testcase, a, b, rtol=1e-7, atol=1e-9):
        testcase.assertEqual(len(a["eigenvalues"]), len(b["eigenvalues"]))
        for idx, (x, y) in enumerate(zip(a["eigenvalues"], b["eigenvalues"])):
            testcase.assertTrue(math.isfinite(x), "non-finite eigenvalue")
            testcase.assertGreaterEqual(x, -1e-12 * max(1.0, a["eigenvalues"][0]))
            cls._assert_close(testcase, x, y, rtol, atol, "eig%d" % idx)
        for key in ("explained_ratio",):
            for idx, (x, y) in enumerate(zip(a[key], b[key])):
                cls._assert_close(testcase, x, y, rtol, 1e-12, "%s[%d]" % (key, idx))
        for key in ("cumulative_k", "effective_rank", "spectral_entropy"):
            cls._assert_close(testcase, a[key], b[key], rtol, 1e-10, key)
        ca, cb = a["condition_number"], b["condition_number"]
        if ca is None or cb is None:
            testcase.assertIsNone(ca)
            testcase.assertIsNone(cb)
        else:
            cls._assert_close(testcase, ca, cb, 1e-7, 1e-9, "condition")

    def test_large_baseline_shift_is_invariant_and_finite(self):
        rows = self._random_rows(6)
        base = pcastat.audit(rows, 6, k=3)
        shifted = self._shift(rows, 6, [1e9 * (j + 1) for j in range(6)])
        moved = pcastat.audit(shifted, 6, k=3)
        self._assert_spectrum_close(self, base, moved, rtol=1e-6, atol=1e-7)
        self.assertAlmostEqual(sum(moved["explained_ratio"]), 1.0, places=9)
        self.assertLessEqual(moved["cumulative_k"], 1.0 + 1e-12)
        self.assertTrue(all(math.isfinite(v) for v in moved["eigenvalues"]))
        self.assertTrue(math.isfinite(moved["spectral_entropy"]))
        self.assertTrue(math.isfinite(moved["reconstruction_mse"]))

    def test_orthogonal_rotation_p3_to_p16_invariant(self):
        for p in (3, 4, 8, 12, 16):
            rows = self._random_rows(p, n=160, seed=100 + p)
            base = pcastat.audit(rows, p, k=min(3, p))
            q = self._orthonormal(p, seed=p)
            rotated = pcastat.audit(self._rotate(rows, p, q), p, k=min(3, p))
            self._assert_spectrum_close(self, base, rotated, rtol=1e-10, atol=1e-10)

    def test_global_scale_invariance_of_dimensionless_fields(self):
        rows = self._random_rows(5, n=120, seed=9)
        base = pcastat.audit(rows, 5, k=2)
        for factor in (1e6, 1e-6, 7.5):
            scaled = []
            stride = 6
            for i in range(len(rows) // stride):
                b = i * stride
                scaled.extend(rows[b + j] * factor for j in range(5))
                scaled.append(rows[b + 5])
            got = pcastat.audit(scaled, 5, k=2)
            # Dimensional spectrum scales by factor**2 ...
            for idx, (x, y) in enumerate(zip(base["eigenvalues"], got["eigenvalues"])):
                self._assert_close(self, y, x * factor * factor, 1e-10, 1e-9,
                                   "scaled eig%d" % idx)
            self._assert_close(self, got["total_variance"],
                               base["total_variance"] * factor * factor, 1e-10, 1e-9,
                               "scaled total_variance")
            self._assert_close(self, got["reconstruction_mse"],
                               base["reconstruction_mse"] * factor * factor, 1e-10, 1e-9,
                               "scaled reconstruction_mse")
            # ... while all dimensionless fields stay invariant.
            for idx, (x, y) in enumerate(zip(base["explained_ratio"], got["explained_ratio"])):
                self._assert_close(self, y, x, 1e-10, 1e-12, "scaled ratio%d" % idx)
            for key in ("cumulative_k", "effective_rank", "spectral_entropy"):
                self._assert_close(self, got[key], base[key], 1e-10, 1e-10, "scaled " + key)
            cb, cg = base["condition_number"], got["condition_number"]
            if cb is None or cg is None:
                self.assertIsNone(cb)
                self.assertIsNone(cg)
            else:
                self._assert_close(self, cg, cb, 1e-9, 1e-9, "scaled condition")

    def test_weight_unit_scale_and_row_permutation(self):
        rows = self._random_rows(4, n=200, seed=21)
        base = pcastat.audit(rows, 4, k=2)
        rescaled = []
        stride = 5
        for i in range(len(rows) // stride):
            b = i * stride
            rescaled.extend(rows[b:b + 4])
            rescaled.append(rows[b + 4] * 1e4)
        self._assert_spectrum_close(self, base, pcastat.audit(rescaled, 4, k=2),
                                    rtol=1e-12, atol=1e-12)
        idx = list(range(len(rows) // stride))
        random.Random(42).shuffle(idx)
        permuted = []
        for i in idx:
            permuted.extend(rows[i * stride:(i + 1) * stride])
        self._assert_spectrum_close(self, base, pcastat.audit(permuted, 4, k=2),
                                    rtol=1e-12, atol=1e-12)

    def test_shard_rows_do_not_change_results(self):
        rows = self._random_rows(6, n=180, seed=33)
        base = pcastat.audit(rows, 6, k=3, shard_rows=4096)
        for shard in (1, 2, 7, 64):
            got = pcastat.audit(rows, 6, k=3, shard_rows=shard)
            self._assert_spectrum_close(self, base, got, rtol=1e-12, atol=1e-12)

    def test_degenerate_collinear_constant_and_single_sample(self):
        collinear = []
        for i in range(30):
            x = float(i)
            collinear.extend([x, 2.0 * x + 1.0, 0.0 if i % 5 == 0 else 1.0])
        r = pcastat.audit(collinear, 2, k=1)
        self.assertIsNone(r["condition_number"])
        self.assertAlmostEqual(r["eigenvalues"][1], 0.0, delta=1e-12)
        self.assertAlmostEqual(sum(r["explained_ratio"]), 1.0, places=9)

        constant = []
        for i in range(30):
            constant.extend([float(i), 5.0, 1.0])
        r = pcastat.audit(constant, 2, k=1)
        self.assertIsNone(r["condition_number"])
        self.assertAlmostEqual(r["eigenvalues"][1], 0.0, delta=1e-12)

        single = [3.0, 4.0, 1.0]
        r = pcastat.audit(single, 2, k=1)
        self.assertEqual(r["positive"], 1)
        self.assertEqual(r["total_variance"], 0.0)
        self.assertEqual(r["eigenvalues"], [0.0, 0.0])
        self.assertEqual(r["condition_number"], None)
        self.assertEqual(r["spectral_entropy"], 0.0)

    def test_zero_weight_records_ignored_in_count_and_stats(self):
        rows = []
        for i in range(20):
            rows.extend([float(i), 2.0 * i, 0.0 if i % 2 == 0 else 1.0])
        r = pcastat.audit(rows, 2, k=1)
        self.assertEqual(r["n"], 20)
        self.assertEqual(r["positive"], 10)
        # Only the ten positive-weight rows (i odd) participate.
        expected = pcastat.audit(
            [v for i in range(20) if i % 2 == 1 for v in rows[i * 3:(i + 1) * 3]],
            2, k=1)
        self._assert_spectrum_close(self, expected, r, rtol=1e-12, atol=1e-12)
        with self.assertRaises(ValueError):
            pcastat.audit([1.0, 2.0, 0.0] * 3 + [3.0, 4.0, 0.0], 2, k=1)

    def test_sixteen_features_and_native_wide_path(self):
        rows = self._random_rows(16, n=200, seed=77)
        r = pcastat.audit(rows, 16, k=4)
        self.assertEqual(len(r["eigenvalues"]), 16)
        self.assertTrue(all(e >= 0.0 for e in r["eigenvalues"]))
        self.assertAlmostEqual(sum(r["explained_ratio"]), 1.0, places=9)
        q = self._orthonormal(16, seed=16)
        rotated = pcastat.audit(self._rotate(rows, 16, q), 16, k=4)
        self._assert_spectrum_close(self, r, rotated, rtol=1e-9, atol=1e-9)

    def test_file_format_rejections_and_roundtrip_shards(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            good = tmp / "s.bin"
            pcastat.generate(good, rows=80, features=8, seed=5)
            r = pcastat.audit_file(good, k=3, shard_rows=3)
            self.assertEqual(r["features"], 8)
            self.assertAlmostEqual(sum(r["explained_ratio"]), 1.0, places=9)

            raw = good.read_bytes()
            variants = {
                "magic.bin": b"BADMAGIC!" + raw[8:],
                "trunc.bin": raw[:-64],
                "trail.bin": raw + b"\x00\x00",
            }
            hdr17 = struct.pack("<8sQQ", pcastat.MAGIC, 10, 17)
            variants["p17.bin"] = hdr17 + b"\x00" * (10 * 18 * 8)
            for name, data in variants.items():
                path = tmp / name
                path.write_bytes(data)
                with self.assertRaises((ValueError, OSError)):
                    pcastat.audit_file(path, k=1)
            with self.assertRaises(OSError):
                pcastat.audit_file(tmp / "missing.bin", k=1)

    def test_outputs_are_finite_for_extreme_but_legal_scale(self):
        # Large but finite feature scale: dimensional fields stay finite and the
        # dimensionless spectrum remains well-defined.
        rows = []
        for i in range(60):
            rows.extend([1e12 * (i % 7), 1e12 + float(i), 1.0])
        r = pcastat.audit(rows, 2, k=1)
        self.assertTrue(all(math.isfinite(v) for v in r["eigenvalues"]))
        self.assertTrue(math.isfinite(r["total_variance"]))
        self.assertTrue(math.isfinite(r["spectral_entropy"]))
        self.assertTrue(r["condition_number"] is None
                        or math.isfinite(r["condition_number"]))


if __name__ == "__main__":
    unittest.main()
