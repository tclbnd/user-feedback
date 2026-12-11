import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "lbm2d_asan"


class InstrumentedSolverTests(unittest.TestCase):
    def test_small_periodic_cases(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "case.txt"
            for scenario, model in (("rest", "bgk"), ("rest", "trt"), ("channel", "trt")):
                with self.subTest(scenario=scenario, model=model):
                    path.write_text(
                        f"scenario {scenario}\ncollision {model}\nnx 4\nny 5\n"
                        "force 0\nsteps 17\nfield 1\n",
                        encoding="ascii",
                    )
                    result = subprocess.run([str(BIN), "run", str(path)], capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(result.stderr, result.stderr)
                    self.assertEqual(len(json.loads(result.stdout)["cells"]), 20)


if __name__ == "__main__":
    unittest.main()
