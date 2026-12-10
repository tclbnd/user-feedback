import json
import unittest

from test_basic import invoke


class SanitizedRouting(unittest.TestCase):
    def test_edits_and_empty_graph(self):
        result = invoke("mincostflow_asan", """NODES 3
MAX 0 2
ADD 50 0 2 0 3 7
MAX 0 2
COST 50 1
MAX 0 2
DEL 50
TARGET 2 0 0
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual([json.loads(line)["cost"] for line in result.stdout.splitlines()],
                         [0, 21, 3, 0])

    def test_invalid_operation(self):
        result = invoke("mincostflow_asan", "NODES 3\nADD 4 1 3 0 5 2\n")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr, "line 2: vertex out of range\n")
