import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class NativeChecks(unittest.TestCase):
    def check_grid(self, nx, ny, rows):
        text = f"scenario custom\ngrid {nx} {ny}\nsteps 8\nmax_dt 0.0002\nfield 1\ncells\n"
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            case = Path(folder) / "native.txt"
            case.write_text(text + rows, encoding="utf-8")
            p = subprocess.run([ROOT / "swe2d_asan", "run", case], capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stderr, "")
        self.assertEqual(len(json.loads(p.stdout)["field"]), nx * ny)

    def test_single_cell(self):
        self.check_grid(1, 1, "0 0 0 0\n")

    def test_row_and_column(self):
        rows = "0.5 1 0.1 -0.2\n0 1e-10 0 0\n0 0 0 0\n"
        for nx, ny in ((3, 1), (1, 3)):
            with self.subTest(nx=nx, ny=ny):
                self.check_grid(nx, ny, rows)


if __name__ == "__main__":
    unittest.main()
