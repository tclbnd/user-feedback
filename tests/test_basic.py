import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CLI(unittest.TestCase):
    def run_case(self, text):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            case = Path(folder) / "case.txt"
            case.write_text(text, encoding="utf-8")
            return subprocess.run([ROOT / "swe2d", "run", case], capture_output=True, text=True, timeout=10)

    def test_flat_water_at_rest(self):
        text = "scenario custom\ngrid 4 3\nsteps 60\nmax_dt 0.003\nfield 1\ncells\n"
        result = self.run_case(text + "0 1.375 0 0\n" * 12)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["field"], [[0, 1.375, 0, 0]] * 12)
        self.assertEqual(data["mass_error"], 0)
        self.assertEqual(data["eta_error"], 0)

    def test_snapshot(self):
        result = self.run_case(
            "scenario custom\ngrid 2 1\nsteps 0\nfield 1\ntrace 1\ncells\n"
            "-0.5 1.25 2 -1\n0.25 0 3 4\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["field"], [[-0.5, 1.25, 2.5, -1.25], [0.25, 0, 0, 0]])
        self.assertEqual(data["trace"], [])
        self.assertRegex(data["digest"], r"^[a-f0-9]{16}$")

    def test_rejects_incomplete_grid(self):
        result = self.run_case("scenario custom\ngrid 2 1\ncells\n0 1 0 0\n")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
