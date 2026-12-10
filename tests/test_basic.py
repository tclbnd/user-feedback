import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def solve(path):
    proc = subprocess.run(
        [str(ROOT / "admmqp"), "run", str(path)], check=True,
        capture_output=True, text=True, timeout=5,
    )
    return json.loads(proc.stdout)


class BasicTests(unittest.TestCase):
    def test_box_constraints(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "holdings.qp"
            path.write_text("2 2 2 2\n0 0 2\n1 1 4\n0 0 1\n1 1 1\n-6 4\n0 0\n2 3\n")
            result = solve(path)
        self.assertEqual(result["status"], "SOLVED")
        for actual, expected in zip(result["x"], [2.0, 0.0]):
            self.assertAlmostEqual(actual, expected, places=6)
        self.assertLessEqual(result["primal_residual"], 1e-7)
        self.assertLessEqual(result["dual_residual"], 1e-7)

    def test_budget_equality_with_cross_terms(self):
        result = solve(ROOT / "examples/allocation.qp")
        self.assertEqual(result["status"], "SOLVED")
        for actual, expected in zip(result["x"], [11 / 14, 1 / 7, 1 / 14]):
            self.assertAlmostEqual(actual, expected, places=6)
        self.assertAlmostEqual(sum(result["x"]), 1.0, places=6)
        self.assertEqual(result["complementarity"], 0.0)


if __name__ == "__main__":
    unittest.main()
