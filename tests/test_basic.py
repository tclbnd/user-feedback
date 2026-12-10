import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestBasic(unittest.TestCase):
    def test_single_cpu_equal_weight_two_tasks(self):
        sc = """CPUS 1
GROUP 0 0 0
TASK 1 0 1024 1000 0 RUN:4000
TASK 2 0 1024 1000 0 RUN:4000
"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "basic.txt"
            p.write_text(sc, encoding="utf-8")
            r = subprocess.run([str(ROOT / "eevdf"), "run", str(p)], capture_output=True, text=True, check=True)
            j = json.loads(r.stdout.strip())
            self.assertTrue(j["ok"])
            self.assertEqual(j["completed"], 2)
            self.assertEqual(j["now_us"], 8000)


if __name__ == "__main__":
    unittest.main()
