import json
import unittest

from test_basic import ROOT, invoke


PROGRAM = ROOT / "saislcp-asan"


class MemoryChecks(unittest.TestCase):
    def test_empty_and_short_records(self):
        operations = b"DOC -\nDOC 6161\nDOC 616161\nCOUNT 6161\nLOCATE 6161 9\nLCS_K 2\n"
        result = invoke(PROGRAM, operations)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(
            [json.loads(line) for line in result.stdout.splitlines()],
            [{"op": "COUNT", "occurrences": 3, "documents": 2},
             {"op": "LOCATE", "positions": [[1, 0], [2, 0], [2, 1]]},
             {"op": "LCS_K", "length": 2, "sample": "6161"}],
        )

    def test_invalid_input_has_no_rows(self):
        result = invoke(PROGRAM, b"DOC 6161\nCOUNT 61\nLOCATE 61 18446744073709551616\n")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "saislcp: invalid unsigned integer\n")


if __name__ == "__main__":
    unittest.main()
