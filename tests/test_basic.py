import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def execute(binary, trace):
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / "scenario.trace"
        path.write_text(trace, encoding="ascii")
        return subprocess.run([str(ROOT / binary), "run", str(path)], text=True,
                              capture_output=True, timeout=10)


CHAIN = """\
NEW_OBJ 5 O 18446744073709551615
NEW_OBJ 10 Y 0
NEW_OBJ 8 Y 17
NEW_OBJ 99 O 99
ROOT_ADD 5
SET_FIELD 5 s0 10
SET_FIELD 10 s1 8
SET_FIELD 99 s1 99
GC_FULL
SNAPSHOT live
ROOT_DEL 5
GC_FULL
SNAPSHOT empty
"""


class TraceTests(unittest.TestCase):
    def test_quiescent_chain(self):
        run = execute("tricolorgc", CHAIN)
        self.assertEqual(run.returncode, 0, run.stderr)
        live, empty = map(json.loads, run.stdout.splitlines())
        self.assertEqual(live["roots"], [1])
        self.assertEqual(live["scanned"], 3)
        self.assertEqual([(o["id"], o["addr"], o["payload"]) for o in live["objects"]],
                         [(5, 1, 2**64 - 1), (8, 3, 17), (10, 2, 0)])
        self.assertEqual(live["objects"][0]["strong"], [2, None])
        self.assertEqual(live["holes"], 1)
        self.assertEqual(empty["objects"], [])
        self.assertEqual(empty["mode"], "idle")

    def test_invalid_line_is_reported(self):
        run = execute("tricolorgc", "NEW_OBJ 1 Y 0\n# slots\nSET_FIELD 1 s2 null\n")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("line 3:", run.stderr)
        self.assertEqual(run.stdout, "")


if __name__ == "__main__":
    unittest.main()
