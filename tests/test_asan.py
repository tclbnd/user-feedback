import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestAsan(unittest.TestCase):
    def test_asan_basic(self):
        sc = """CPUS 2
GROUP 0 0 0
TASK 1 0 1024 1000 0 RUN:2000
TASK 2 0 1024 1000 0 RUN:2000
"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "b.txt"
            p.write_text(sc, encoding="utf-8")
            r = subprocess.run([str(ROOT / "eevdf_asan"), "run", str(p)], capture_output=True, text=True, check=True)
            self.assertTrue(json.loads(r.stdout.strip())["ok"])


if __name__ == "__main__":
    unittest.main()
