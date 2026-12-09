import math
import random
import struct
import tempfile
import unittest
from pathlib import Path

import rankstat


def reference(triples):
    """Straightforward pure-Python weighted rank audit used as oracle."""
    pos = [(x + 0.0, y + 0.0, w + 0.0) for x, y, w in triples if w > 0]
    total = sum(p[2] for p in pos)
    cols = []
    for k in (0, 1):
        group_w = {}
        for p in pos:
            group_w[p[k]] = group_w.get(p[k], 0.0) + p[2]
        cum = 0.0
        rank_of = {}
        lo = hi = None
        for v in sorted(group_w):
            if cum <= total / 2:
                hi = v
            rank_of[v] = (cum + group_w[v] / 2) / total
            cum += group_w[v]
            if lo is None and cum >= total / 2:
                lo = v
        var = sum(group_w[v] / total * (rank_of[v] - 0.5) ** 2 for v in group_w)
        cols.append(dict(rank=rank_of, var=var, median=lo / 2 + hi / 2, groups=len(group_w)))
    cx, cy = cols
    cov = sum(p[2] / total * (cx["rank"][p[0]] - 0.5) * (cy["rank"][p[1]] - 0.5) for p in pos)
    has_rho = cx["groups"] >= 2 and cy["groups"] >= 2
    rho = None
    if has_rho:
        denom = cx["var"] * cy["var"]
        rho = cov / math.sqrt(denom) if denom > 0 else float("nan")  # nan: oracle underflow
    if cy["groups"] < 2:
        ratio = None
    elif cy["var"] == 0.0:
        ratio = float("nan")  # nan: oracle underflow
    else:
        ratio = cx["var"] / cy["var"]
        if not math.isfinite(ratio):
            ratio = None
    return {
        "n": len(triples),
        "positive": len(pos),
        "rank_mean_x": 0.5,
        "rank_mean_y": 0.5,
        "rank_variance_x": cx["var"],
        "rank_variance_y": cy["var"],
        "median_delta": cx["median"] - cy["median"],
        "rho_s": rho,
        "rank_variance_ratio": ratio,
    }


def triples_to_flat(triples):
    return [c for row in triples for c in row]


def close(a, b, tol=1e-12):
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(a, b, rel_tol=tol, abs_tol=1e-15)


class RankReference(unittest.TestCase):
    def assertAuditClose(self, got, want, tol=1e-12):
        self.assertEqual(got["n"], want["n"])
        self.assertEqual(got["positive"], want["positive"])
        for key in ("rank_mean_x", "rank_mean_y", "rank_variance_x", "rank_variance_y",
                    "median_delta", "rho_s", "rank_variance_ratio"):
            self.assertTrue(close(got[key], want[key], tol),
                            "%s: got %r want %r" % (key, got[key], want[key]))

    def sample(self, seed, rows=300):
        rng = random.Random(seed)
        triples = []
        for _ in range(rows):
            x = rng.choice((-2.0, -1.0, 0.0, 0.0, 1.5, 3.25, 7.0))
            y = rng.choice((10.0, 10.0, 20.0, -5.5, 0.25))
            w = rng.choice((0.0, 0.001, 1.0, 2.0, 5.0, 250.0))
            triples.append((x, y, w))
        if all(w == 0 for _, _, w in triples):
            triples[0] = (triples[0][0], triples[0][1], 1.0)
        return triples

    def test_matches_reference(self):
        for seed in range(8):
            triples = self.sample(seed)
            got = rankstat.audit(triples_to_flat(triples))
            self.assertAuditClose(got, reference(triples))

    def test_shard_size_and_order_irrelevant(self):
        triples = self.sample(11)
        base = rankstat.audit(triples_to_flat(triples))
        for shard in (1, 2, 7, 4096):
            got = rankstat.audit(triples_to_flat(triples), shard_rows=shard)
            self.assertAuditClose(got, base)
        rng = random.Random(99)
        shuffled = triples[:]
        rng.shuffle(shuffled)
        self.assertAuditClose(rankstat.audit(triples_to_flat(shuffled)), base)

    def test_weight_scale_irrelevant(self):
        triples = self.sample(12)
        base = rankstat.audit(triples_to_flat(triples))
        for factor in (1e-6, 3.0, 1e6):
            scaled = [(x, y, w * factor) for x, y, w in triples]
            self.assertAuditClose(rankstat.audit(triples_to_flat(scaled)), base)

    def test_affine_invariance_and_median_transform(self):
        triples = self.sample(13)
        base = rankstat.audit(triples_to_flat(triples))
        moved = [(3.0 * x + 100.0, y, w) for x, y, w in triples]
        got = rankstat.audit(triples_to_flat(moved))
        self.assertTrue(close(got["rho_s"], base["rho_s"]))
        self.assertTrue(close(got["rank_variance_x"], base["rank_variance_x"]))
        self.assertTrue(close(got["rank_variance_y"], base["rank_variance_y"]))
        self.assertAuditClose(got, reference(moved))

    def test_reversal_flips_sign_only(self):
        triples = self.sample(14)
        base = rankstat.audit(triples_to_flat(triples))
        flipped = rankstat.audit(triples_to_flat([(-x, y, w) for x, y, w in triples]))
        self.assertTrue(close(flipped["rho_s"], -base["rho_s"]))
        self.assertTrue(close(flipped["rank_variance_x"], base["rank_variance_x"]))
        self.assertTrue(close(flipped["rank_variance_y"], base["rank_variance_y"]))
        self.assertTrue(close(flipped["rank_variance_ratio"], base["rank_variance_ratio"]))

    def test_column_swap(self):
        triples = self.sample(15)
        base = rankstat.audit(triples_to_flat(triples))
        swapped = rankstat.audit(triples_to_flat([(y, x, w) for x, y, w in triples]))
        self.assertTrue(close(swapped["rho_s"], base["rho_s"]))
        self.assertTrue(close(swapped["rank_variance_x"], base["rank_variance_y"]))
        self.assertTrue(close(swapped["rank_variance_y"], base["rank_variance_x"]))
        self.assertTrue(close(swapped["median_delta"], -base["median_delta"]))
        if base["rank_variance_ratio"] not in (None, 0.0):
            self.assertTrue(close(swapped["rank_variance_ratio"], 1.0 / base["rank_variance_ratio"]))

    def test_zero_weight_rows_do_not_matter(self):
        triples = self.sample(16)
        base = rankstat.audit(triples_to_flat(triples))
        spiked = triples + [(1e300, -1e300, 0.0), (-1e300, 1e300, 0.0)]
        got = rankstat.audit(triples_to_flat(spiked))
        self.assertEqual(got["n"], base["n"] + 2)
        self.assertEqual(got["positive"], base["positive"])
        self.assertAuditClose(got, {**base, "n": base["n"] + 2})


class RankDegenerate(unittest.TestCase):
    def test_constant_column(self):
        got = rankstat.audit([5, 1, 1, 5, 2, 1, 5, 3, 1])
        self.assertIsNone(got["rho_s"])
        self.assertEqual(got["rank_variance_x"], 0.0)
        self.assertEqual(got["rank_variance_ratio"], 0.0)

    def test_constant_y_hides_ratio(self):
        got = rankstat.audit([1, 7, 1, 2, 7, 1, 3, 7, 1])
        self.assertIsNone(got["rho_s"])
        self.assertIsNone(got["rank_variance_ratio"])

    def test_single_positive_row(self):
        got = rankstat.audit([1, 2, 0, 3, 4, 1, 5, 6, 0])
        self.assertEqual(got["positive"], 1)
        self.assertIsNone(got["rho_s"])
        self.assertIsNone(got["rank_variance_ratio"])
        self.assertEqual(got["median_delta"], -1.0)

    def test_signed_zero_ties(self):
        triples = [(0.0, -0.0, 1), (-0.0, 0.0, 1), (1.0, 2.0, 1)]
        got = rankstat.audit(triples_to_flat(triples))
        self.assertEqual(got["median_delta"], 0.0)
        self.assertIsNotNone(got["rho_s"])
        RankReference().assertAuditClose(got, reference(triples))

    def test_extreme_weights(self):
        # Variance fields may round to zero; rho and the ratio must not.
        got = rankstat.audit([0, 0, 1e-300, 1, 1, 1e300, 2, 2, 1e-300])
        self.assertEqual(got["rank_variance_x"], 0.0)
        self.assertTrue(close(got["rho_s"], 1.0))
        self.assertTrue(close(got["rank_variance_ratio"], 1.0))
        # Weight sums overflowing a double must still be handled.
        got = rankstat.audit([0, 1, 1e308, 1, 2, 1e308, 2, 0, 1e308])
        self.assertTrue(close(got["rho_s"], -0.5))
        self.assertEqual(got["rank_mean_x"], 0.5)


class RankInvalid(unittest.TestCase):
    def test_rejected_inputs(self):
        bad = [
            [1, 2, -1],                 # negative weight
            [1, 2, -0.5],
            [float("nan"), 2, 1],
            [1, float("inf"), 1],
            [1, 2, float("nan")],
            [1, 2, float("inf")],
            [1, 2, 0],                  # no positive weight at all
            [0, 0, 0, 0, 0, 0],
            [],                         # no records
        ]
        for flat in bad:
            with self.assertRaises(ValueError, msg=repr(flat)):
                rankstat.audit(flat)

    def test_median_delta_overflow(self):
        with self.assertRaises(ValueError):
            rankstat.audit([1.5e308, -1.5e308, 1, 1.5e308, -1.5e308, 1])

    def test_bad_shard_rows(self):
        for bad in (0, -1, 2.5, "3"):
            with self.assertRaises(ValueError):
                rankstat.audit([1, 2, 1], shard_rows=bad)

    def test_file_rejections(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            short = rankstat.HEADER.pack(rankstat.MAGIC, 2, 0) + struct.pack("<3d", 1.0, 2.0, 1.0)
            (folder / "truncated.bin").write_bytes(short)
            with self.assertRaises(ValueError):
                rankstat.audit_file(folder / "truncated.bin")
            extra = rankstat.HEADER.pack(rankstat.MAGIC, 1, 0) + struct.pack("<6d", 1, 2, 1, 3, 4, 1)
            (folder / "trailing.bin").write_bytes(extra)
            with self.assertRaises(ValueError):
                rankstat.audit_file(folder / "trailing.bin")
            (folder / "magic.bin").write_bytes(b"RANK02\0\0" + bytes(16) + struct.pack("<3d", 1, 2, 1))
            with self.assertRaises(ValueError):
                rankstat.audit_file(folder / "magic.bin")
            reserved = rankstat.HEADER.pack(rankstat.MAGIC, 1, 1) + struct.pack("<3d", 1, 2, 1)
            (folder / "reserved.bin").write_bytes(reserved)
            with self.assertRaises(ValueError):
                rankstat.audit_file(folder / "reserved.bin")
            with self.assertRaises(OSError):
                rankstat.audit_file(folder / "absent.bin")

    def test_file_matches_buffer_across_shards(self):
        rng = random.Random(21)
        triples = [(rng.choice((1.0, 2.0, 2.0, 5.0)), rng.choice((3.0, 4.0)), rng.choice((0.0, 1.0, 3.0)))
                   for _ in range(500)]
        flat = triples_to_flat(triples)
        want = rankstat.audit(flat)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "scores.bin"
            path.write_bytes(rankstat.HEADER.pack(rankstat.MAGIC, len(triples), 0)
                             + struct.pack("<%dd" % len(flat), *flat))
            for shard in (1, 3, 17, 4096):
                got = rankstat.audit_file(path, shard_rows=shard)
                self.assertEqual(got, want)


if __name__ == "__main__":
    unittest.main()
