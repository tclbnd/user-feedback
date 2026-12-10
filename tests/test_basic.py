import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SchedulerTests(unittest.TestCase):
    def run_graph(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "graph.txt"
            path.write_text(text, encoding="utf-8")
            output = subprocess.check_output([ROOT / "chaselev", "run", path], timeout=5)
        return json.loads(output)

    def test_serial_diamond(self):
        data = self.run_graph("THREADS 1\nTASK 1 3 1\nTASK 2 5 0 1\n"
                              "TASK 3 7 2 1\nTASK 4 11 0 2 3\n")
        self.assertEqual((data["executed"], data["cancelled"], data["duplicate"]), (4, 0, 0))
        self.assertEqual((data["workers"], data["steals"], data["missing"]), (1, 0, 0))

    def test_empty_batch(self):
        data = self.run_graph("# no submitted work\nTHREADS 1\n")
        self.assertEqual((data["tasks"], data["executed"], data["digest"]),
                         (0, 0, "0000000000000000"))

    def test_invalid_reference(self):
        result = subprocess.run([ROOT / "chaselev", "run", "/dev/stdin"], input="TASK 4 0 0 9\n",
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {"error": "invalid"})


if __name__ == "__main__":
    unittest.main()
