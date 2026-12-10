import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestAsan(unittest.TestCase):
    def test_asan_uniform_run(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "u.txt"
            cfg.write_text("preset uniform\nnx 64\nt_end 0.05\n", encoding="utf-8")
            r = subprocess.run([str(ROOT / "weno1d_asan"), "run", str(cfg)], capture_output=True, text=True, check=True)
            data = json.loads(r.stdout.strip())
            self.assertTrue(data["ok"])


if __name__ == "__main__":
    unittest.main()
