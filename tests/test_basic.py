import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "lbm2d"


class SolverTests(unittest.TestCase):
    def run_case(self, case):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "case.txt"
            path.write_text(case, encoding="ascii")
            return subprocess.run([str(BIN), "run", str(path)], capture_output=True, text=True, timeout=10)

    def test_rest_on_periodic_grid(self):
        result = self.run_case("scenario rest\nnx 19\nny 11\nsteps 180\nfield 1\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["wall_links"], 0)
        self.assertEqual(report["fluid"], 209)
        self.assertLessEqual(report["mass_error"], 1e-12)
        self.assertLessEqual(report["max_speed"], 1e-13)
        self.assertEqual(len(report["cells"]), 209)
        for rho, ux, uy in report["cells"]:
            self.assertAlmostEqual(rho, 1, places=13)
            self.assertAlmostEqual(ux, 0, places=13)
            self.assertAlmostEqual(uy, 0, places=13)

    def test_repeated_control_line_is_rejected(self):
        result = self.run_case("steps 2\nsteps 4 # second value\n")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(result.stdout)
        self.assertIn("line 2", result.stderr)


if __name__ == "__main__":
    unittest.main()
