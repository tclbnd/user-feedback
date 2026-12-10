import json
import subprocess
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


def replay(script, executable="crdtsync"):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "edits.ops"
        path.write_text(script, encoding="ascii")
        result = subprocess.run([str(PROJECT / executable), "run", str(path)],
                                capture_output=True, text=True, timeout=20)
    if result.returncode or result.stderr:
        raise AssertionError(f"exit={result.returncode}: {result.stderr}")
    return [json.loads(line) for line in result.stdout.splitlines()]


class BasicTest(unittest.TestCase):
    def test_local_edits(self):
        rows = replay("""REPLICAS 1
ADD 1 label
REMOVE 1 label
ADD 1 label
PUT 1 color blue
PUT 1 color green
INSERT 1 ROOT 41
INSERT 1 1:6 42
DELETE 1 1:6
STATE 1
""")
        self.assertEqual([row["id"] for row in rows[:-1]], [f"1:{i}" for i in range(1, 9)])
        self.assertEqual(rows[-1]["set"], ["label"])
        self.assertEqual(rows[-1]["map"], {"color": "green"})
        self.assertEqual(rows[-1]["text_hex"], "42")

    def test_ordered_delivery(self):
        rows = replay("""REPLICAS 2
ADD 1 label
BROADCAST 1 1:1
DELIVER 2 1:1
DELIVER 2 1:1
PUT 2 language zh
INSERT 2 ROOT 23
SYNC_ANTI_ENTROPY 2 1
STATE 1
STATE 2
""")
        self.assertEqual([row["new"] for row in rows if row["op"] == "deliver"], [True, False])
        a, b = rows[-2:]
        self.assertEqual(a["digest"], b["digest"])
        self.assertEqual(a["set"], ["label"])
        self.assertEqual(a["map"], {"language": "zh"})
        self.assertEqual(a["text_hex"], "23")
