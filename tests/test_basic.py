import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_case(text, binary="artree"):
    with tempfile.TemporaryDirectory() as directory:
        case = Path(directory) / "index.case"
        case.write_text(text, encoding="ascii")
        return subprocess.run(
            [str(ROOT / binary), "run", str(case)],
            capture_output=True, text=True, timeout=20,
        )


class IndexCases(unittest.TestCase):
    def test_point_operations(self):
        result = run_case("PUT 61 7\nPUT 62 8\nGET 61\nDEL 62\nGET 62\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["OK", "OK", "VALUE 7", "DELETED", "MISSING"])

    def test_sorted_interval(self):
        result = run_case("PUT 7a 9\nPUT 42 -3\nPUT 61 0\nSCAN 42 7a\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "ROWS 42=-3 61=0")
