import json
import unittest

from test_basic import replay


class SanitizedReplay(unittest.TestCase):
    def test_edits_and_wide_totals(self):
        run = replay("rcspgraph_asan", """GRAPH 4
ADD_EDGE 4294967296 0 1 4294967295 4294967295 0
ADD_EDGE 1 1 2 0 0 0
ADD_EDGE 2 2 2 0 0 0
ADD_EDGE 3 2 3 4294967295 0 4294967295
DEL_EDGE 2
ADD_EDGE 2 3 3 0 0 0
UPDATE_EDGE 1 0 2 1
QUERY_RCSP 0 3 4294967297 4294967296
QUERY_FRONTIER 0 3 4294967296 4294967296
""")
        self.assertEqual(run.stderr, "")
        self.assertEqual([json.loads(line) for line in run.stdout.splitlines()], [
            {"op": "rcsp", "found": True, "cost": 8589934590, "res1": 4294967297,
             "res2": 4294967296, "path": [0, 1, 2, 3]},
            {"op": "frontier", "frontier": []},
        ])
