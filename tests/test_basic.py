import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestBasic(unittest.TestCase):
    def test_uniform_idle_and_small_pulse(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "uniform.txt"
            cfg.write_text("preset uniform\nnx 64\nt_end 0.05\n", encoding="utf-8")
            r = subprocess.run([str(ROOT / "weno1d"), "run", str(cfg)], capture_output=True, text=True, check=True)
            data = json.loads(r.stdout.strip())
            self.assertTrue(data["ok"])
            self.assertGreater(data["min_rho"], 1.0)
            self.assertGreater(data["min_p"], 1.0)
            self.assertLess(abs(data["mass_final"] - data["mass_init"]), 1e-6)


if __name__ == "__main__":
    unittest.main()
