#!/usr/bin/env python3
"""Extended verification for the cholldl sparse LDL^T engine.

Pure-stdlib only. Case files are written inside the repository so the suite
also runs under sandboxes with a restricted system temp directory.
"""
import json
import math
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = Path(os.environ.get("CHOLLDL_BIN", str(ROOT / "cholldl")))
ASAN_BIN = ROOT / "cholldl_asan"
SKIP_BENCH = os.environ.get("CHOLLDL_SKIP_BENCH", "0") == "1"
WORK_TMP = Path(tempfile.mkdtemp(prefix="engtest_", dir=str(ROOT)))


def run_engine(text, binary=BIN, timeout=180):
    case = WORK_TMP / "case.txt"
    case.write_text(text, encoding="ascii")
    return subprocess.run([str(binary), "run", str(case)],
                          capture_output=True, text=True, timeout=timeout)


def parse_outputs(proc):
    return [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]


def dense_solve(trips, n, b):
    """Reference dense solve with partial pivoting (small n only)."""
    a = [[0.0] * n for _ in range(n)]
    for i, j, v in trips:
        a[i][j] += v
        if i != j:
            a[j][i] += v
    m = [a[i][:] + [b[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-14:
            raise ValueError("singular reference")
        m[col], m[piv] = m[piv], m[col]
        pv = m[col][col]
        for r in range(col + 1, n):
            f = m[r][col] / pv
            if f == 0.0:
                continue
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        s = m[i][n] - sum(m[i][j] * x[j] for j in range(i + 1, n))
        x[i] = s / m[i][i]
    return x


def residual_norm(trips, n, b, x):
    ax = [0.0] * n
    for i, j, v in trips:
        ax[i] += v * x[j]
        if i != j:
            ax[j] += v * x[i]
    rn = math.sqrt(sum((b[i] - ax[i]) ** 2 for i in range(n)))
    bn = max(1.0, math.sqrt(sum(v * v for v in b)))
    return rn / bn


def spd_dominant_matrix(n, rng, hub=False):
    """Symmetric strictly diagonally dominant SPD triplets (upper)."""
    trips = []
    off = {}
    if hub and n >= 8:
        h = 0
        leaves = list(range(1, n))
        rng.shuffle(leaves)
        k = rng.randint(max(4, n // 3), min(n - 1, n - 2))
        for t in range(k):
            j = leaves[t]
            w = rng.uniform(0.2, 2.0)
            off[(min(h, j), max(h, j))] = off.get((min(h, j), max(h, j)), 0.0) - w
    # random sparse off-diagonals on top
    for _ in range(n * 2):
        i = rng.randrange(n)
        j = rng.randrange(n)
        if i == j:
            continue
        key = (min(i, j), max(i, j))
        if rng.random() < 0.7:
            off[key] = off.get(key, 0.0) + rng.uniform(-1.5, 1.5)
    diag = [0.0] * n
    for (i, j), v in off.items():
        trips.append((i, j, v))
        diag[i] += abs(v)
        diag[j] += abs(v)
    for i in range(n):
        trips.append((i, i, diag[i] + rng.uniform(1.0, 3.0)))
    return trips


def case_with(trips, n, ops):
    lines = [f"MATRIX {n} {len(trips)}"]
    lines += [f"{i} {j} {repr(v)}" for i, j, v in trips]
    lines += ops
    return "\n".join(lines) + "\n"


class TestEngine(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(WORK_TMP, ignore_errors=True)

    def test_01_random_spd_matches_dense_reference_order_and_none(self):
        rng = random.Random(20261211)
        for n in (1, 2, 3, 7, 16, 33):
            for hub in (False, True):
                trips = spd_dominant_matrix(n, rng, hub=hub)
                b = [rng.uniform(-3, 3) for _ in range(n)]
                ref = dense_solve(trips, n, b)
                for mode in ("ORDER", "NONE"):
                    ops = [f"FACTOR {mode}", "SOLVE " + " ".join(repr(v) for v in b)]
                    proc = run_engine(case_with(trips, n, ops))
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    outs = parse_outputs(proc)
                    f, s = outs[0], outs[1]
                    self.assertTrue(f["ok"] and f["spd"] and f["pos"] == n, (n, mode, f))
                    self.assertEqual(f["zero"], 0)
                    self.assertEqual(f["neg"], 0)
                    self.assertTrue(s["ok"])
                    self.assertLess(s["rel_res"], 1e-11)
                    for xi, ri in zip(s["x"], ref):
                        self.assertAlmostEqual(xi, ri, places=8,
                                               msg=f"n={n} hub={hub} mode={mode}")
                    self.assertLess(residual_norm(trips, n, b, s["x"]), 1e-10)

    def test_02_basic_chain_exact(self):
        lines = ["MATRIX 5 9"]
        for i in range(5):
            lines.append(f"{i} {i} 4.0")
            if i + 1 < 5:
                lines.append(f"{i} {i+1} -1.0")
        lines += ["FACTOR ORDER", "SOLVE 3 2 2 2 3"]
        proc = run_engine("\n".join(lines) + "\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs = parse_outputs(proc)
        self.assertTrue(outs[0]["spd"])
        self.assertLess(outs[1]["rel_res"], 1e-12)
        for x in outs[1]["x"]:
            self.assertAlmostEqual(x, 1.0, places=10)

    def test_03_singular_rank_one_reports_zero_and_singular_solve(self):
        trips = [(0, 0, 1.0), (1, 1, 1.0), (0, 1, 1.0)]
        ops = ["FACTOR ORDER", "SOLVE 1.0 2.0", "SOLVE_SEED 7"]
        proc = run_engine(case_with(trips, 2, ops))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs = parse_outputs(proc)
        self.assertTrue(outs[0]["ok"])
        self.assertFalse(outs[0]["spd"])
        self.assertEqual(outs[0]["pos"] + outs[0]["zero"] + outs[0]["neg"], 2)
        self.assertGreaterEqual(outs[0]["zero"], 1)
        self.assertFalse(outs[1]["ok"])
        self.assertEqual(outs[1]["error"], "SINGULAR")
        self.assertFalse(outs[2]["ok"])
        self.assertEqual(outs[2]["error"], "SINGULAR")
        self.assertNotIn("nan", proc.stdout.lower())
        self.assertNotIn("inf", proc.stdout.lower())

    def test_04_singular_grid_laplacian_and_isolated_node(self):
        # 8x8 graph Laplacian without grounding: one exact null mode.
        w = 8
        h = 8
        n = w * h
        trips = []
        for r in range(h):
            for c in range(w):
                i = r * w + c
                deg = (c > 0) + (c + 1 < w) + (r > 0) + (r + 1 < h)
                trips.append((i, i, float(deg)))
                if c + 1 < w:
                    trips.append((i, i + 1, -1.0))
                if r + 1 < h:
                    trips.append((i, i + w, -1.0))
        proc = run_engine(case_with(trips, n, ["FACTOR ORDER", "SOLVE_SEED 123"]))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs = parse_outputs(proc)
        self.assertFalse(outs[0]["spd"])
        self.assertGreaterEqual(outs[0]["zero"], 1, outs[0])
        self.assertFalse(outs[1]["ok"])
        self.assertEqual(outs[1]["error"], "SINGULAR")
        self.assertNotIn("NaN", proc.stdout)
        self.assertNotIn("Inf", proc.stdout)

        # Isolated zero-diagonal node plus an SPD 2-chain.
        trips2 = [(0, 0, 2.0), (1, 1, 2.0), (0, 1, -1.0), (2, 2, 0.0)]
        proc2 = run_engine(case_with(trips2, 3, ["FACTOR ORDER", "SOLVE 1 1 1"]))
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        outs2 = parse_outputs(proc2)
        self.assertGreaterEqual(outs2[0]["zero"], 1)
        self.assertFalse(outs2[1]["ok"])

    def test_05_negative_pivot_still_solves(self):
        proc = run_engine(case_with([(0, 0, -3.0)], 1,
                                    ["FACTOR ORDER", "SOLVE 6.0"]))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs = parse_outputs(proc)
        self.assertEqual(outs[0]["pos"], 0)
        self.assertEqual(outs[0]["neg"], 1)
        self.assertEqual(outs[0]["zero"], 0)
        self.assertFalse(outs[0]["spd"])
        self.assertTrue(outs[1]["ok"])
        self.assertAlmostEqual(outs[1]["x"][0], -2.0, places=12)
        self.assertLess(outs[1]["rel_res"], 1e-12)

    def test_06_rank1_restore_and_downgrade_inertia(self):
        trips = [(0, 0, 1.0), (1, 1, 1.0), (0, 1, 1.0)]
        ops = [
            "FACTOR ORDER",
            "RANK1 1.0 1 0 1.0",          # A00 += 1 -> [[2,1],[1,1]] SPD
            "SOLVE 1.0 0.0",
            "RANK1 -3.0 1 0 1.0",         # A00 -= 3 -> [[-1,1],[1,1]] indefinite
            "SOLVE 1.0 0.0",
        ]
        proc = run_engine(case_with(trips, 2, ops))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs = parse_outputs(proc)
        f0, r1, s1, r2, s2 = outs
        self.assertFalse(f0["spd"])
        self.assertTrue(r1["spd"] and r1["pos"] == 2, r1)
        self.assertTrue(s1["ok"] and s1["rel_res"] < 1e-11)
        self.assertAlmostEqual(s1["x"][0], 1.0, places=10)   # [[2,1],[1,1]]^-1 [1,0]
        self.assertAlmostEqual(s1["x"][1], -1.0, places=10)
        self.assertFalse(r2["spd"])
        self.assertEqual(r2["neg"], 1)
        self.assertEqual(r2["pos"], 1)
        self.assertEqual(r2["zero"], 0)
        self.assertTrue(s2["ok"] and s2["rel_res"] < 1e-11)

    def test_07_chain_downgrade_flips_exactly_one_negative(self):
        n = 6
        trips = [(i, i, 5.0) for i in range(n)]
        for i in range(n - 1):
            trips.append((i, i + 1, -1.0))
        ops = ["FACTOR ORDER", "RANK1 -10.0 1 2 1.0",
               "SOLVE 1 1 1 1 1 1", "SOLVE_SEED 99"]
        proc = run_engine(case_with(trips, n, ops))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs = parse_outputs(proc)
        self.assertTrue(outs[0]["spd"])
        self.assertFalse(outs[1]["spd"])
        self.assertEqual(outs[1]["neg"], 1)
        self.assertEqual(outs[1]["zero"], 0)
        for s in (outs[2], outs[3]):
            self.assertTrue(s["ok"], s)
            self.assertLess(s["rel_res"], 1e-11)

    def test_08_rank1_new_edge_matches_full_refactor(self):
        n = 5
        trips = [(i, i, 4.0) for i in range(n)]
        for i in range(n - 1):
            trips.append((i, i + 1, -1.0))
        b = [2.0, -1.0, 3.0, -2.0, 1.0]
        # Rank-1 update with two components creates a new chord (0,3).
        rank_line = "RANK1 1.5 2 0 0.7 3 -0.4"
        ops_rank = ["FACTOR ORDER", rank_line,
                    "SOLVE " + " ".join(repr(v) for v in b)]
        proc_rank = run_engine(case_with(trips, n, ops_rank))
        self.assertEqual(proc_rank.returncode, 0, proc_rank.stderr)
        out_rank = parse_outputs(proc_rank)
        self.assertTrue(out_rank[1]["spd"], out_rank[1])
        x_rank = out_rank[2]["x"]

        # Independent full rebuild with the updated triplets.
        updated = list(trips)
        alpha, va, vb = 1.5, 0.7, -0.4
        # aggregated unique indices 0 and 3 -> one upper offdiag contribution
        updated.append((0, 3, alpha * va * vb))
        # diagonal contributions
        updated[0] = (0, 0, 4.0 + alpha * va * va)
        updated[3] = (3, 3, 4.0 + alpha * vb * vb)
        ops_fresh = ["FACTOR ORDER", "SOLVE " + " ".join(repr(v) for v in b)]
        proc_fresh = run_engine(case_with(updated, n, ops_fresh))
        self.assertEqual(proc_fresh.returncode, 0, proc_fresh.stderr)
        out_fresh = parse_outputs(proc_fresh)
        self.assertTrue(out_fresh[0]["spd"])
        x_fresh = out_fresh[1]["x"]
        for a, c in zip(x_rank, x_fresh):
            self.assertAlmostEqual(a, c, places=10)
        self.assertLess(out_rank[2]["rel_res"], 1e-11)

        # REFACTOR protocol on the same topology/values must agree too.
        ref_lines = [f"MATRIX {n} {len(updated)}"]
        ref_lines += [f"{i} {j} {repr(v)}" for i, j, v in updated]
        ref_lines += ["FACTOR ORDER", f"REFACTOR {len(updated)}"]
        ref_lines += [f"{i} {j} {repr(v)}" for i, j, v in updated]
        ref_lines += ["SOLVE " + " ".join(repr(v) for v in b)]
        proc_ref = run_engine("\n".join(ref_lines) + "\n")
        self.assertEqual(proc_ref.returncode, 0, proc_ref.stderr)
        out_ref = parse_outputs(proc_ref)
        self.assertEqual(out_ref[1]["op"], "refactor")
        self.assertTrue(out_ref[1]["spd"])
        self.assertTrue(out_ref[2]["ok"])
        for a, c in zip(out_ref[2]["x"], x_fresh):
            self.assertAlmostEqual(a, c, places=10)

    def test_09_refactor_value_change_and_singularity(self):
        trips = [(0, 0, 4.0), (1, 1, 4.0), (0, 1, -1.0)]
        new_sing = [(0, 0, 1.0), (1, 1, 1.0), (0, 1, 1.0)]
        lines = [f"MATRIX 2 {len(trips)}"]
        lines += [f"{i} {j} {v}" for i, j, v in trips]
        lines += ["FACTOR ORDER", f"REFACTOR {len(new_sing)}"]
        lines += [f"{i} {j} {v}" for i, j, v in new_sing]
        lines += ["SOLVE 1 2"]
        proc = run_engine("\n".join(lines) + "\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs = parse_outputs(proc)
        self.assertTrue(outs[0]["spd"])
        self.assertFalse(outs[1]["spd"])
        self.assertGreaterEqual(outs[1]["zero"], 1)
        self.assertFalse(outs[2]["ok"])
        self.assertEqual(outs[2]["error"], "SINGULAR")

    def test_10_solve_seed_determinism(self):
        trips = [(i, i, 4.0) for i in range(10)]
        for i in range(9):
            trips.append((i, i + 1, -1.0))
        text = case_with(trips, 10, ["FACTOR ORDER",
                                     "SOLVE_SEED 42", "SOLVE_SEED 42",
                                     "SOLVE_SEED 43"])
        proc = run_engine(text)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs = parse_outputs(proc)
        d1, d2, d3 = outs[1], outs[2], outs[3]
        self.assertEqual(d1["digest"], d2["digest"])
        self.assertNotEqual(d1["digest"], d3["digest"])
        for d in (d1, d2, d3):
            self.assertTrue(d["ok"] and d["rel_res"] < 1e-11)
            self.assertRegex(d["digest"], r"^[0-9a-f]{16}$")
            self.assertGreater(d["x_norm"], 0.0)

    def test_11_order_suppresses_hub_fill(self):
        rng = random.Random(7)
        n = 90
        trips = [(i, i, 1.0) for i in range(n)]
        hub = 0
        # hub star to 60 leaves
        for j in range(1, 61):
            w = rng.uniform(0.5, 2.0)
            trips.append((hub, j, -w))
            trips[j] = (j, j, trips[j][2] + w)
        trips[hub] = (hub, hub, trips[hub][2] + 60.0)
        # leaf chain among 1..60 for extra topology
        for j in range(1, 60):
            trips.append((j, j + 1, -0.3))
            trips[j] = (j, j, trips[j][2] + 0.3)
            trips[j + 1] = (j + 1, j + 1, trips[j + 1][2] + 0.3)
        b = [rng.uniform(-2, 2) for _ in range(n)]
        results = {}
        for mode in ("ORDER", "NONE"):
            proc = run_engine(case_with(trips, n, [f"FACTOR {mode}",
                                                   "SOLVE " + " ".join(repr(v) for v in b)]))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            outs = parse_outputs(proc)
            results[mode] = outs
            self.assertTrue(outs[0]["spd"], outs[0])
            self.assertLess(outs[1]["rel_res"], 1e-11)
        self.assertLessEqual(results["ORDER"][0]["nnz_l"],
                             results["NONE"][0]["nnz_l"])
        ref = dense_solve(trips, n, b)
        for mode in ("ORDER", "NONE"):
            for xi, ri in zip(results[mode][1]["x"], ref):
                self.assertAlmostEqual(xi, ri, places=8)

    def test_12_invalid_protocol_and_cli(self):
        invalid_cases = [
            "MATRIX 0 0\n",
            "MATRIX 2 5\n0 0 1\n",                       # missing triplet lines
            "MATRIX 2 1\n0 2 1.0\n",                     # index out of range
            "MATRIX 2 1\n1 0 1.0\n",                     # i > j
            "MATRIX 2 1\n0 0 nan\n",                     # non-finite
            "MATRIX 2 1\n0 0 inf\n",                     # non-finite
            "MATRIX 2 1\n0 0 1.0\nFACTOR WAT\n",         # bad mode
            "MATRIX 2 2\n0 0 1\n1 1 1\nFACTOR ORDER\nSOLVE 1\n",  # wrong b count
            "MATRIX 2 2\n0 0 1\n1 1 1\nFACTOR ORDER\nRANK1 1 1 9 1.0\n",  # bad idx
            "MATRIX 2 2\n0 0 1\n1 1 1\nFACTOR ORDER\nRANK1 1 1 0 1.0 extra\n",
            "FROBNICATE\n",
        ]
        for text in invalid_cases:
            proc = run_engine(text)
            self.assertEqual(proc.returncode, 1, f"expected rc1 for {text!r}\n{proc.stdout}\n{proc.stderr}")
            last = proc.stdout.strip().splitlines()[-1]
            self.assertEqual(json.loads(last), {"error": "INVALID"}, text)

        p = subprocess.run([str(BIN)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        p2 = subprocess.run([str(BIN), "frobnicate"], capture_output=True, text=True)
        self.assertEqual(p2.returncode, 2)
        p3 = subprocess.run([str(BIN), "run"], capture_output=True, text=True)
        self.assertEqual(p3.returncode, 2)

    def test_14_medium_hub_scale_seed_solve(self):
        rng = random.Random(31337)
        n = 1200
        hub = 0
        trips = [(i, i, 1.0) for i in range(n)]
        star = 900
        for j in range(1, star + 1):
            w = rng.uniform(0.3, 1.5)
            trips.append((hub, j, -w))
            trips[hub] = (hub, hub, trips[hub][2] + w)
            trips[j] = (j, j, trips[j][2] + w)
        # local chain among leaves for extra structure
        for j in range(1, star):
            trips.append((j, j + 1, -0.5))
            trips[j] = (j, j, trips[j][2] + 0.5)
            trips[j + 1] = (j + 1, j + 1, trips[j + 1][2] + 0.5)
        proc = run_engine(case_with(trips, n, ["FACTOR ORDER", "SOLVE_SEED 2024"]))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs = parse_outputs(proc)
        self.assertTrue(outs[0]["spd"], outs[0])
        self.assertEqual(outs[0]["pos"], n)
        self.assertTrue(outs[1]["ok"] and outs[1]["rel_res"] < 1e-11, outs[1])
        self.assertRegex(outs[1]["digest"], r"^[0-9a-f]{16}$")
        self.assertLess(outs[0]["nnz_l"], n * (n - 1) // 2)

    def test_15_refactor_pattern_change_and_large_rank1_clique(self):
        n = 400
        trips = [(i, i, 4.0) for i in range(n)]
        for i in range(n - 1):
            trips.append((i, i + 1, -1.0))
        b = [math.sin(i * 0.7) for i in range(n)]

        # REFACTOR introduces a brand-new long edge (0, 399): the engine must
        # rebuild the symbolic pattern with the stored ordering and stay exact.
        new_trips = list(trips) + [(0, n - 1, -0.75)]
        lines = [f"MATRIX {n} {len(trips)}"]
        lines += [f"{i} {j} {v}" for i, j, v in trips]
        lines += ["FACTOR ORDER", f"REFACTOR {len(new_trips)}"]
        lines += [f"{i} {j} {repr(v)}" for i, j, v in new_trips]
        lines += ["SOLVE " + " ".join(repr(v) for v in b)]
        proc = run_engine("\n".join(lines) + "\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        outs = parse_outputs(proc)
        self.assertTrue(outs[1]["spd"], outs[1])
        self.assertTrue(outs[2]["ok"] and outs[2]["rel_res"] < 1e-11)
        ref = dense_solve(new_trips, n, b) if n <= 60 else None
        if ref is not None:
            for xi, ri in zip(outs[2]["x"], ref):
                self.assertAlmostEqual(xi, ri, places=8)

        # Fresh factor of the same changed matrix for cross-comparison.
        proc_f = run_engine(case_with(new_trips, n,
                                       ["FACTOR ORDER", "SOLVE " + " ".join(repr(v) for v in b)]))
        outs_f = parse_outputs(proc_f)
        self.assertTrue(outs_f[0]["spd"])
        for a, c in zip(outs[2]["x"], outs_f[1]["x"]):
            self.assertAlmostEqual(a, c, places=10)

        # Large-k rank-1 clique update (300 components) on an SPD chain.
        rng = random.Random(99)
        k = 300
        idx = [rng.randrange(n) for _ in range(k)]
        vals = [rng.uniform(-0.05, 0.05) for _ in range(k)]
        rank = "RANK1 0.01 " + str(k) + " " + " ".join(
            f"{i} {v!r}" for i, v in zip(idx, vals))
        proc_r = run_engine(case_with(trips, n,
                                      ["FACTOR ORDER", rank, "SOLVE_SEED 555"]))
        self.assertEqual(proc_r.returncode, 0, proc_r.stderr)
        outs_r = parse_outputs(proc_r)
        self.assertTrue(outs_r[1]["ok"], outs_r[1])  # RANK1 stats
        self.assertTrue(outs_r[2]["ok"], outs_r[2])  # SOLVE_SEED
        self.assertLess(outs_r[2]["rel_res"], 1e-11)
        self.assertNotIn("nan", proc_r.stdout.lower())

    @unittest.skipIf(SKIP_BENCH, "bench gate only for optimized binary")
    def test_13_bench_gate(self):
        proc = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        d = json.loads(proc.stdout.strip().splitlines()[-1])
        print("\nBENCH:", json.dumps(d, sort_keys=True))
        self.assertTrue(d["ok"], d)
        self.assertGreaterEqual(d["n"], 25000)
        self.assertTrue(d["spd"])
        self.assertEqual(d["pos"], d["n"])
        self.assertEqual(d["zero"], 0)
        self.assertEqual(d["neg"], 0)
        self.assertLessEqual(d["max_rel_res"], 1e-11)
        self.assertLessEqual(d["seconds"], 0.70, d)
        self.assertLessEqual(d["peak_rss_mib"], 80.0, d)
        self.assertGreater(d["nnz_l"], 0)
        self.assertLess(d["nnz_l"], d["n"] * (d["n"] - 1) / 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

