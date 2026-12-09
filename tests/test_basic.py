import math
import os
import random
import struct
import tempfile
import unittest
from pathlib import Path

from wassstat import audit, audit_file, HEADER, MAGIC, ROW

# 受限沙箱下系统临时目录可能不可写；允许通过 TMPDIR 指向工作区目录。
_TMP = os.environ.get("WASS_TEST_TMP")
if _TMP:
    os.makedirs(_TMP, exist_ok=True)


def temp_dir():
    return tempfile.TemporaryDirectory(dir=_TMP)


def reference(rows):
    """按 README 定义独立实现的纯 Python 参考口径（精确阶梯积分，无网格近似）。"""
    groups = {0: [], 1: []}
    for x, w, g in rows:
        if w > 0:
            groups[int(g)].append((float(x), float(w)))

    # 每组：聚合并列 -> 归一化 -> 支撑点与右连续累积质量
    build = {}
    for g, pts in groups.items():
        total = sum(w for _, w in pts)
        agg = {}
        for x, w in pts:
            agg[x] = agg.get(x, 0.0) + w
        xs = sorted(agg)
        cum, acc = [], 0.0
        for x in xs:
            acc += agg[x] / total
            cum.append(acc)
        cum[-1] = 1.0
        build[g] = (xs, cum)

    (x0, c0), (x1, c1) = build[0], build[1]
    zs = sorted(set(x0) | set(x1))

    def right_cdf(xs, cum, t):
        best = 0.0
        for x, c in zip(xs, cum):
            if x <= t and c > best:
                best = c
        return best

    ks = max(abs(right_cdf(x0, c0, z) - right_cdf(x1, c1, z)) for z in zs)
    w1 = sum((zs[i + 1] - zs[i]) *
             abs(right_cdf(x0, c0, zs[i]) - right_cdf(x1, c1, zs[i]))
             for i in range(len(zs) - 1))

    # W2：在合并的累积质量断点上对阶梯分位数差逐段积分
    i = j = 0
    lower = 0.0
    acc2 = 0.0
    k0, k1 = len(c0), len(c1)
    while i < k0 or j < k1:
        b0 = c0[i] if i < k0 else 1.0
        b1 = c1[j] if j < k1 else 1.0
        upper = min(b0, b1, 1.0)
        du = upper - lower
        if du > 0:
            d = x0[i] - x1[j]
            acc2 += du * d * d
        if i < k0 and b0 <= upper:
            i += 1
        if j < k1 and b1 <= upper:
            j += 1
        lower = upper
    return w1, math.sqrt(acc2), ks


def close(a, b, tol=1e-9):
    return math.isclose(a, b, rel_tol=tol, abs_tol=1e-12)


def write_bin(path, rows, layout=0):
    with open(path, "wb") as fh:
        fh.write(HEADER.pack(MAGIC, len(rows), layout))
        for x, w, g in rows:
            if layout == 0:
                fh.write(ROW.pack(x, w, g))
            else:
                fh.write(struct.pack("<ddd", x, w, float(g)))


class ExactValues(unittest.TestCase):
    def test_two_separate_points(self):
        report = audit([-2, 2, 0, 3, 4, 1], shard_rows=1)
        self.assertTrue(report["ok"])
        self.assertEqual(report["n"], 2)
        self.assertEqual(report["positive"], [1, 1])
        self.assertEqual((report["w1"], report["w2"], report["ks"],
                          report["shift_ratio"]), (5, 5, 1, 1))

    def test_one_shared_point_from_file(self):
        payload = struct.pack("<8sQQddqddq", b"WASS01\0\0", 2, 0, 8, 4, 0, 8, 2, 1)
        with temp_dir() as directory:
            path = Path(directory) / "shared.bin"
            path.write_bytes(payload)
            report = audit_file(path)
        self.assertTrue(report["ok"])
        self.assertEqual(report["n"], 2)
        self.assertEqual(report["positive"], [1, 1])
        self.assertEqual((report["w1"], report["w2"], report["ks"]), (0, 0, 0))
        self.assertIsNone(report["shift_ratio"])

    def test_weighted_against_hand_calc(self):
        # A: x=0 权 3、x=4 权 1；B: x=0 权 1、x=8 权 3；零权 15 为离群点
        rows = [(0, 3, 0), (4, 1, 0), (0, 1, 1), (8, 3, 1), (15, 0, 1)]
        flat = [v for row in rows for v in row]
        report = audit(flat)
        self.assertEqual(report["positive"], [2, 2])
        self.assertTrue(close(report["w1"], 5.0))
        self.assertTrue(close(report["w2"], 6.0))
        self.assertTrue(close(report["ks"], 0.75))
        self.assertTrue(close(report["shift_ratio"], 5.0 / 6.0))

    def test_same_mean_different_shape(self):
        # 均值同为 0，但点质量与三峰形状不同——旧引擎会误报全零
        rows = [(0, 1, 0), (-2, 1, 1), (0, 2, 1), (2, 1, 1)]
        report = audit([v for row in rows for v in row])
        self.assertTrue(close(report["w1"], 1.0))
        self.assertTrue(close(report["w2"], math.sqrt(2.0)))
        self.assertTrue(close(report["ks"], 0.25))
        self.assertTrue(close(report["shift_ratio"], 1.0 / math.sqrt(2.0)))

    def test_coincident_distributions_ratio_undefined(self):
        # 两组归一化后都是 x=1 占 2/5、x=5 占 3/5，完全重合
        rows = [(1, 2, 0), (5, 3, 0), (1, 4, 1), (5, 6, 1)]
        report = audit([v for row in rows for v in row])
        self.assertEqual(report["w1"], 0.0)
        self.assertEqual(report["w2"], 0.0)
        self.assertEqual(report["ks"], 0.0)
        self.assertIsNone(report["shift_ratio"])


class Invariance(unittest.TestCase):
    BASE = [(0, 1, 0), (4, 2, 0), (-3, 1, 1), (2, 3, 1), (9, 0, 1)]

    def _audit(self, rows, **kw):
        return audit([v for row in rows for v in row], **kw)

    def test_shared_baseline_shift(self):
        before = self._audit(self.BASE)
        shifted = [(x + 1234.5, w, g) for x, w, g in self.BASE]
        after = self._audit(shifted)
        for key in ("w1", "w2", "ks", "shift_ratio"):
            self.assertTrue(close(before[key], after[key]), key)

    def test_unit_scale(self):
        before = self._audit(self.BASE)
        for s in (3.7, -2.5, 0.125):
            scaled = [(s * x, w, g) for x, w, g in self.BASE]
            after = self._audit(scaled)
            self.assertTrue(close(after["w1"], abs(s) * before["w1"]))
            self.assertTrue(close(after["w2"], abs(s) * before["w2"]))
            self.assertTrue(close(after["ks"], before["ks"]))
            self.assertTrue(close(after["shift_ratio"], before["shift_ratio"]))

    def test_per_group_weight_units(self):
        before = self._audit(self.BASE)
        rescaled = [(x, w * (11.0 if g == 0 else 0.25), g) for x, w, g in self.BASE]
        after = self._audit(rescaled)
        for key in ("w1", "w2", "ks", "shift_ratio"):
            self.assertTrue(close(before[key], after[key]), key)

    def test_record_reorder_and_ties(self):
        before = self._audit(self.BASE)
        rng = random.Random(7)
        shuffled = self.BASE[:]
        rng.shuffle(shuffled)
        # 仅追加零权并列与零权离群记录：不改变任何归一化分布
        shuffled += [(0, 0, 0), (4, 0, 0), (1e9, 0, 0), (-1e9, 0, 1),
                     (2, 0, 1), (-3, 0, 1)]
        after = self._audit(shuffled)
        for key in ("w1", "w2", "ks", "shift_ratio"):
            self.assertTrue(close(before[key], after[key]), key)

    def test_ties_that_preserve_normalized_shape(self):
        # 把组 0 的每条权重拆成两个同值并列（总和不变），分布完全一致
        before = self._audit(self.BASE)
        split = []
        for x, w, g in self.BASE:
            if g == 0 and w > 0:
                split += [(x, w * 0.3, g), (x, w * 0.7, g)]
            else:
                split.append((x, w, g))
        after = self._audit(split)
        for key in ("w1", "w2", "ks", "shift_ratio"):
            self.assertTrue(close(before[key], after[key]), key)

    def test_batching_does_not_matter(self):
        flat = [v for row in self.BASE for v in row]
        ref = audit(flat, shard_rows=1)
        for size in (1, 2, 3, 7, 4096):
            report = audit(flat, shard_rows=size)
            self.assertEqual(report, ref)

    def test_sample_swap(self):
        report = self._audit(self.BASE)
        swapped = [(x, w, 1 - g) for x, w, g in self.BASE]
        other = self._audit(swapped)
        self.assertEqual(other["positive"], report["positive"][::-1])
        for key in ("w1", "w2", "ks", "shift_ratio"):
            self.assertTrue(close(report[key], other[key]), key)

    def test_packed_layouts_equivalent(self):
        with temp_dir() as directory:
            p0 = Path(directory) / "a.bin"
            p1 = Path(directory) / "b.bin"
            write_bin(p0, self.BASE, layout=0)
            write_bin(p1, self.BASE, layout=1)
            self.assertEqual(audit_file(p0), audit_file(p1))
            self.assertEqual(audit_file(p0), self._audit(self.BASE))


class Rejection(unittest.TestCase):
    def assert_rejected(self, rows):
        with self.assertRaises(ValueError):
            audit([v for row in rows for v in row])

    def test_negative_weight(self):
        self.assert_rejected([(1, -0.1, 0), (2, 1, 1)])

    def test_nonfinite_value_and_weight(self):
        self.assert_rejected([(float("nan"), 1, 0), (2, 1, 1)])
        self.assert_rejected([(float("inf"), 1, 0), (2, 1, 1)])
        self.assert_rejected([(1, float("inf"), 0), (2, 1, 1)])
        self.assert_rejected([(1, float("nan"), 0), (2, 1, 1)])

    def test_illegal_group_id(self):
        self.assert_rejected([(1, 1, 2), (2, 1, 1)])
        self.assert_rejected([(1, 1, -1), (2, 1, 0)])
        self.assert_rejected([(1, 1, 0.5), (2, 1, 0)])

    def test_missing_positive_weight(self):
        self.assert_rejected([(1, 0, 0), (2, 1, 1)])
        self.assert_rejected([(1, 1, 0), (2, 0, 1)])

    def test_incomplete_rows_and_booleans(self):
        with self.assertRaises(ValueError):
            audit([1.0, 1.0])
        with self.assertRaises(ValueError):
            audit([])
        with self.assertRaises(ValueError):
            audit([True, 1.0, 0.0, 2.0, 1.0, 1.0])
        with self.assertRaises(ValueError):
            audit([1.0, 1.0, 0.0, 2.0, 1.0, 1.0], shard_rows=0)
        with self.assertRaises(ValueError):
            audit([1.0, 1.0, 0.0, 2.0, 1.0, 1.0], shard_rows=True)

    def test_corrupt_file(self):
        with temp_dir() as directory:
            path = Path(directory) / "bad.bin"
            path.write_bytes(b"short")
            with self.assertRaises(ValueError):
                audit_file(path)
            good = [(1, 1, 0), (2, 1, 1)]
            write_bin(path, good)
            raw = bytearray(path.read_bytes())
            raw[-1] ^= 0xFF  # 破坏样本编号
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                audit_file(path)


class RandomCrossCheck(unittest.TestCase):
    def test_matches_reference(self):
        rng = random.Random(2026)
        for trial in range(40):
            rows = []
            for g in (0, 1):
                for _ in range(rng.randint(1, 12)):
                    rows.append((rng.uniform(-50, 50),
                                 rng.choice([0.0, 0.25, 1.0, 2.5, 4.0]), g))
            # 保证两组都有正权
            rows.append((rng.uniform(-5, 5), 1.0, 0))
            rows.append((rng.uniform(-5, 5), 1.0, 1))
            report = audit([v for row in rows for v in row],
                           shard_rows=rng.choice([1, 3, 64]))
            w1, w2, ks = reference(rows)
            self.assertTrue(close(report["w1"], w1, 1e-9),
                            (trial, report["w1"], w1))
            self.assertTrue(close(report["w2"], w2, 1e-9),
                            (trial, report["w2"], w2))
            self.assertTrue(close(report["ks"], ks, 1e-9),
                            (trial, report["ks"], ks))
            if report["shift_ratio"] is not None:
                self.assertTrue(
                    close(report["shift_ratio"], report["w1"] / report["w2"]))
                self.assertGreaterEqual(report["shift_ratio"], 0.0)
                self.assertLessEqual(report["shift_ratio"], 1.0 + 1e-12)


if __name__ == "__main__":
    unittest.main()
