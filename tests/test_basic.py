import json
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "saislcp"


def invoke(program, operations):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "logs.ops"
        path.write_bytes(operations)
        return subprocess.run(
            [str(program), "run", str(path)], capture_output=True, text=True, timeout=8
        )


class LogSearch(unittest.TestCase):
    def rows(self, operations):
        result = invoke(PROGRAM, operations)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_multiple_logs(self):
        self.assertEqual(
            self.rows(b"DOC 62616e616e61\nDOC 616e616e6173\nCOUNT 616e61\n"
                      b"LOCATE 616e61 3\nLCS_K 2\nLCS_K 3\n"),
            [
                {"op": "COUNT", "occurrences": 4, "documents": 2},
                {"op": "LOCATE", "positions": [[0, 1], [0, 3], [1, 0]]},
                {"op": "LCS_K", "length": 5, "sample": "616e616e61"},
                {"op": "LCS_K", "length": 0, "sample": ""},
            ],
        )

    def test_single_log(self):
        self.assertEqual(
            self.rows(b" # one log\r\nDOC 616261\r\n\r\nUNIQUE_SUBSTRINGS\r\nLCS_K 1"),
            [{"op": "UNIQUE_SUBSTRINGS", "count": 5},
             {"op": "LCS_K", "length": 3, "sample": "616261"}],
        )

    def test_overlap_and_zero_limit(self):
        self.assertEqual(
            self.rows(b"DOC 61616161\nCOUNT 6161\nLOCATE 6161 0\nCOUNT -\n"),
            [{"op": "COUNT", "occurrences": 3, "documents": 1},
             {"op": "LOCATE", "positions": []},
             {"op": "COUNT", "occurrences": 0, "documents": 0}],
        )


if __name__ == "__main__":
    unittest.main()
