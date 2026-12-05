import json
import math
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sinkhornot import balanced_ot, generalized_kl, run_scenario, unbalanced_ot
from sinkhornot.solver import _logsum_exp


def _row_sums(plan):
    return [sum(row) for row in plan]


def _col_sums(plan):
    return [sum(row[j] for row in plan) for j in range(len(plan[0]))]


class TestCliFixtures(unittest.TestCase):
    def _run_cli(self, *fixtures):
        proc = subprocess.run(
            [sys.executable, "-B", "sinkhornot_check.py", *fixtures],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_basic_fixture(self):
        rep = self._run_cli("fixtures/basic_sinkhornot.json")[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ok"])
        # Symmetric problem -> symmetric plan.
        self.assertAlmostEqual(r0["plan"][0][0], r0["plan"][1][1], places=4)
        self.assertAlmostEqual(r0["plan"][0][1], r0["plan"][1][0], places=4)
        self.assertTrue(r0["converged"])

    def test_strict_fixture_small_eps_zero_support(self):
        rep = self._run_cli("fixtures/strict_sinkhornot.json")[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ok"])
        # No underflow collapse: total transported mass equals source mass.
        self.assertAlmostEqual(sum(map(sum, r0["plan"])), 1.0, places=6)
        # Zero-mass support row 1 is isolated and stays exactly zero.
        self.assertEqual(r0["plan"][1], [0.0, 0.0])
        # Marginals recovered to machine tolerance.
        self.assertLessEqual(r0["marginal_err"], 1e-6)
        self.assertTrue(r0["converged"])
        # Plan tends toward the deterministic exact-OT assignment.
        self.assertAlmostEqual(r0["plan"][0][0], 0.2, places=4)
        self.assertAlmostEqual(r0["plan"][0][1], 0.4, places=4)
        self.assertAlmostEqual(r0["plan"][2][1], 0.4, places=4)

    def test_strict_fixture_unnormalized_rejected(self):
        rep = self._run_cli("fixtures/strict_sinkhornot.json")[0]
        r1 = rep["results"][1]
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["error_code"], "UNNORMALIZED_MARGINAL")
        self.assertEqual(r1["plan"], [])

    def test_strict_fixture_unbalanced(self):
        rep = self._run_cli("fixtures/strict_sinkhornot.json")[0]
        r2 = rep["results"][2]
        self.assertTrue(r2["ok"])
        self.assertIsNone(r2["error_code"])
        self.assertTrue(r2["converged"])
        self.assertGreater(r2["total_mass"], 0.0)
        # Plan mass lies between the two marginal totals (KL relaxation).
        self.assertTrue(1.5 < r2["total_mass"] < 2.0)
        self.assertGreaterEqual(r2["kl_row"], 0.0)
        self.assertGreaterEqual(r2["kl_col"], 0.0)

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "sinkhornot_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


class TestBalancedValidation(unittest.TestCase):
    def test_shape_mismatch(self):
        r = balanced_ot([0.5, 0.5], [0.3, 0.3, 0.4], [[0.0, 1.0], [1.0, 0.0]], 0.1)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "SHAPE_MISMATCH")

    def test_ragged_cost_rows(self):
        r = balanced_ot([0.5, 0.5], [0.5, 0.5], [[0.0, 1.0], [1.0]], 0.1)
        self.assertEqual(r["error_code"], "SHAPE_MISMATCH")

    def test_negative_marginal(self):
        r = balanced_ot([1.2, -0.2], [0.5, 0.5], [[0.0, 1.0], [1.0, 0.0]], 0.1)
        self.assertEqual(r["error_code"], "INVALID_MARGINAL")

    def test_zero_total_mass(self):
        r = balanced_ot([0.0, 0.0], [0.5, 0.5], [[0.0, 1.0], [1.0, 0.0]], 0.1)
        self.assertEqual(r["error_code"], "INVALID_MARGINAL")

    def test_unnormalized_marginal(self):
        r = balanced_ot([2.0, 2.0], [1.0, 3.0], [[0.0, 1.0], [1.0, 0.0]], 0.1)
        self.assertEqual(r["error_code"], "UNNORMALIZED_MARGINAL")

    def test_normalize_marginals_accepts_unnormalized(self):
        r = balanced_ot([2.0, 2.0], [1.0, 3.0], [[0.0, 1.0], [1.0, 0.0]],
                        0.1, normalize_marginals=True)
        self.assertTrue(r["ok"], r["error_code"])
        self.assertTrue(r["converged"])
        for i, mass in enumerate(_row_sums(r["plan"])):
            self.assertAlmostEqual(mass, 0.5, places=5)
        for j, mass in enumerate(_col_sums(r["plan"])):
            self.assertAlmostEqual(mass, [0.25, 0.75][j], places=5)


class TestBalancedNumerics(unittest.TestCase):
    def test_extreme_small_eps_no_underflow(self):
        # C/eps ~ 2000: exp(-C/eps) underflows to 0.0 everywhere in the linear
        # domain, yet the log-domain solver still recovers exact marginals.
        cost = [[100.0, 101.0], [101.0, 100.0]]
        self.assertEqual(math.exp(-101.0 / 0.05), 0.0)  # baseline kernel would die
        r = balanced_ot([0.6, 0.4], [0.3, 0.7], cost, 0.05, max_iter=2000)
        self.assertTrue(r["ok"], r["error_code"])
        self.assertTrue(r["converged"])
        self.assertAlmostEqual(sum(map(sum, r["plan"])), 1.0, places=6)
        self.assertLessEqual(r["marginal_err"], 1e-6)

    def test_zero_support_column(self):
        r = balanced_ot([0.5, 0.5], [0.0, 1.0],
                        [[0.0, 1.0], [1.0, 0.0]], 0.1)
        self.assertTrue(r["ok"])
        self.assertEqual(_col_sums(r["plan"])[0], 0.0)
        self.assertAlmostEqual(_col_sums(r["plan"])[1], 1.0, places=6)
        for row in r["plan"]:
            self.assertEqual(row[0], 0.0)

    def test_single_by_single(self):
        r = balanced_ot([1.0], [1.0], [[0.7]], 0.2)
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(r["plan"][0][0], 1.0, places=6)
        self.assertAlmostEqual(r["transport_cost"], 0.7, places=6)
        # H of a unit-mass singleton plan is 0.
        self.assertAlmostEqual(r["entropy"], 0.0, places=6)

    def test_entropy_and_regularized_objective(self):
        r = balanced_ot([0.5, 0.5], [0.5, 0.5],
                        [[0.0, 1.0], [1.0, 0.0]], 0.5)
        self.assertTrue(r["ok"])
        self.assertGreater(r["entropy"], 0.0)
        self.assertAlmostEqual(
            r["regularized_cost"],
            r["transport_cost"] - 0.5 * r["entropy"], places=5)
        self.assertLess(r["regularized_cost"], r["transport_cost"])

    def test_marginals_match_inputs(self):
        a = [0.3, 0.5, 0.2]
        b = [0.4, 0.6]
        r = balanced_ot(a, b, [[0.0, 1.0], [1.0, 0.0], [0.5, 0.5]], 0.2)
        self.assertTrue(r["ok"])
        for got, want in zip(_row_sums(r["plan"]), a):
            self.assertAlmostEqual(got, want, places=5)
        for got, want in zip(_col_sums(r["plan"]), b):
            self.assertAlmostEqual(got, want, places=5)

    def test_iteration_cap_respected(self):
        # Asymmetric marginals + tight eps cannot converge in one sweep, so the
        # cap of 3 iterations must be honored and reported as not converged.
        r = balanced_ot([0.7, 0.3], [0.4, 0.6],
                        [[0.0, 10.0], [10.0, 0.0]], 1e-3,
                        max_iter=3, tol=1e-12)
        self.assertTrue(r["ok"])
        self.assertEqual(r["iterations"], 3)
        self.assertFalse(r["converged"])
        self.assertGreater(r["marginal_err"], 1e-12)


class TestUnbalanced(unittest.TestCase):
    def test_unequal_mass_accepted_and_converges(self):
        r = unbalanced_ot([1.0, 0.5], [0.8, 1.2],
                          [[0.0, 2.0], [2.0, 0.5]], 0.2, 1.0)
        self.assertTrue(r["ok"], r["error_code"])
        self.assertTrue(r["converged"])
        self.assertGreater(r["total_mass"], 0.0)
        self.assertGreater(r["transport_cost"], 0.0)

    def test_plan_is_nonnegative(self):
        r = unbalanced_ot([1.0, 0.5], [0.8, 1.2],
                          [[0.0, 2.0], [2.0, 0.5]], 0.2, 1.0)
        for row in r["plan"]:
            for v in row:
                self.assertGreaterEqual(v, 0.0)

    def test_zero_support_row(self):
        r = unbalanced_ot([0.0, 1.0], [0.5, 0.5],
                          [[0.0, 1.0], [1.0, 0.0]], 0.2, 1.0)
        self.assertTrue(r["ok"])
        self.assertEqual(r["plan"][0], [0.0, 0.0])
        # All transported mass originates from the single positive source.
        self.assertAlmostEqual(sum(r["plan"][1]), r["total_mass"], places=6)

    def test_shape_mismatch(self):
        r = unbalanced_ot([1.0, 0.5], [0.8, 1.2, 0.1],
                          [[0.0, 2.0], [2.0, 0.5]], 0.2, 1.0)
        self.assertEqual(r["error_code"], "SHAPE_MISMATCH")

    def test_large_reg_m_approaches_balanced_marginals(self):
        # With very strong marginal penalty the transported marginals should
        # track the inputs closely even though their totals differ slightly.
        r = unbalanced_ot([1.0, 1.0], [0.9, 1.1],
                          [[0.0, 1.0], [1.0, 0.0]], 0.05, reg_m=50.0,
                          max_iter=2000, tol=1e-10)
        self.assertTrue(r["ok"])
        for got, want in zip(_row_sums(r["plan"]), [1.0, 1.0]):
            self.assertAlmostEqual(got, want, delta=0.05)
        for got, want in zip(_col_sums(r["plan"]), [0.9, 1.1]):
            self.assertAlmostEqual(got, want, delta=0.05)

    def test_kl_terms_match_plan_marginals(self):
        r = unbalanced_ot([1.0, 0.5], [0.8, 1.2],
                          [[0.0, 2.0], [2.0, 0.5]], 0.2, 1.0)
        rows = _row_sums(r["plan"])
        cols = _col_sums(r["plan"])
        self.assertAlmostEqual(r["kl_row"], generalized_kl([1.0, 0.5], rows), places=5)
        self.assertAlmostEqual(r["kl_col"], generalized_kl([0.8, 1.2], cols), places=5)


class TestGeneralizedKL(unittest.TestCase):
    def test_zero_when_equal(self):
        self.assertAlmostEqual(generalized_kl([0.3, 0.7], [0.3, 0.7]), 0.0, places=12)

    def test_zero_p_convention(self):
        # 0 log 0 = 0; only -p + q contributes on the empty coordinate.
        self.assertAlmostEqual(generalized_kl([0.0, 1.0], [0.4, 1.0]), 0.4, places=12)

    def test_infinite_when_q_zero_p_positive(self):
        self.assertEqual(generalized_kl([1.0, 0.0], [0.0, 0.0]), float("inf"))

    def test_nonnegative(self):
        self.assertGreaterEqual(generalized_kl([1.0, 2.0], [1.5, 1.5]), 0.0)


class TestLogSumExp(unittest.TestCase):
    def test_basic(self):
        self.assertAlmostEqual(_logsum_exp([0.0, 0.0]), math.log(2.0), places=12)

    def test_empty_and_neginf(self):
        self.assertEqual(_logsum_exp([]), float("-inf"))
        self.assertEqual(_logsum_exp([float("-inf"), float("-inf")]), float("-inf"))

    def test_wide_dynamic_range_exact_path(self):
        # Spans far more than the ~709 exp range; must not raise or collapse.
        vals = [-10000.0, -5000.0, 0.0]
        self.assertAlmostEqual(_logsum_exp(vals), 0.0, places=9)
        vals2 = [-12000.0, -12001.0]
        self.assertAlmostEqual(_logsum_exp(vals2),
                               -12000.0 + math.log1p(math.exp(-1.0)), places=9)


class TestRunScenario(unittest.TestCase):
    def test_dispatch_both_ops(self):
        ops = [
            {"op": "balanced_ot", "a": [0.5, 0.5], "b": [0.5, 0.5],
             "cost": [[0.0, 1.0], [1.0, 0.0]], "eps": 0.5},
            {"op": "unbalanced_ot", "a": [1.0, 0.5], "b": [0.8, 1.2],
             "cost": [[0.0, 2.0], [2.0, 0.5]], "eps": 0.2, "reg_m": 1.0},
        ]
        out = run_scenario(ops)
        self.assertEqual([r["op"] for r in out], ["balanced_ot", "unbalanced_ot"])
        self.assertTrue(all(r["ok"] for r in out))


if __name__ == "__main__":
    unittest.main()
