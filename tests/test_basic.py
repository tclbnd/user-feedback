import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_stream(binary, operations):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "ops.txt"
        path.write_text(operations, encoding="ascii")
        return subprocess.run(
            [str(ROOT / binary), "run", str(path)],
            capture_output=True, text=True, timeout=20,
        )


class BasicQueries(unittest.TestCase):
    def query(self, operations):
        process = run_stream("rstartree", operations)
        self.assertEqual(process.returncode, 0, process.stderr)
        return [json.loads(line) for line in process.stdout.splitlines()]

    def test_window_order_and_touch(self):
        (result,) = self.query(
            "INSERT 18 0 0 2 2\nINSERT -7 2 1 3 4\nINSERT 6 -3 -3 -2 -2\nWINDOW 2 2 2 2\n"
        )
        self.assertEqual(result["ids"], [-7, 18])
        self.assertLessEqual(result["nodes_visited"], result["nodes_total"])

    def test_nearest_after_loading(self):
        (result,) = self.query(
            "BULK_LOAD 3\n8 8 8 9 10\n11 -1 -2 0 3\n7 3 4 8 5\nKNN 0 0 9\n"
        )
        self.assertEqual(result["neighbors"], [
            {"id": 11, "dist2": 0}, {"id": 7, "dist2": 25}, {"id": 8, "dist2": 128},
        ])

    def test_empty_and_zero_count(self):
        empty, zero = self.query("WINDOW 0 0 0 0\nINSERT 9 0 0 0 0\nKNN 0 0 0\n")
        self.assertEqual((empty["ids"], empty["nodes_visited"], empty["nodes_total"]), ([], 0, 0))
        self.assertEqual((zero["neighbors"], zero["nodes_visited"]), ([], 0))


if __name__ == "__main__":
    unittest.main()
