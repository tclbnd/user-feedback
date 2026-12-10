import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SanitizedSchedulerTests(unittest.TestCase):
    def invoke(self, *args):
        proc = subprocess.run([ROOT / "chaselev-asan", *args], text=True, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertEqual(proc.stderr, "")
        data = json.loads(proc.stdout)
        self.assertEqual((data["missing"], data["duplicate"]), (0, 0))
        return data

    def test_wrap_then_grow(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wide.txt"
            rows = ["THREADS 1", "TASK 0 0 0"]
            rows.extend(f"TASK {i} {i} 0 {i - 1}" for i in range(1, 19))
            rows.extend(f"TASK {i} {i} 1 18" for i in range(19, 200))
            path.write_text("\n".join(rows) + "\n", encoding="utf-8")
            result = self.invoke("run", path)
        self.assertEqual(result["executed"], 200)
        self.assertGreater(result["grows"], 0)

    def test_parallel_benchmark(self):
        result = self.invoke("bench")
        self.assertEqual((result["tasks"], result["mismatched"]), (300000, 0))
        self.assertEqual(result["executed"] + result["cancelled"], result["tasks"])
        self.assertEqual(result["digest"], result["repeat_digest"])
        self.assertTrue(result["stable"])
        self.assertGreater(result["steals"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
