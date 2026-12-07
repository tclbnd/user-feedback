import json
import unittest
from pathlib import Path

from mvccsnap import Snapshot, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicMvccTest(unittest.TestCase):
    def test_basic_fixture(self):
        vis, sched, vac = load("basic_mvccsnap.json")["results"]
        self.assertEqual(vis["visible"], ["r1", "r5", "r6", "r7"])
        self.assertEqual([s["value"] for s in sched["steps"]], [100, 1, 101, "100", "committed", "80", 1, 1, "committed"])
        self.assertEqual(sched["final_rows"], {"acct:1": "80", "acct:3": "20"})
        self.assertEqual(vac["removable"], ["v1", "v3"])
        self.assertEqual(vac["in_progress"], ["v4", "v5"])

    def test_snapshot_ranges(self):
        snap = Snapshot(100, 104, [101])
        self.assertTrue(snap.in_progress(101))
        self.assertFalse(snap.in_progress(99))
        self.assertFalse(snap.in_progress(102))
        self.assertTrue(snap.in_progress(105))
        self.assertFalse(snap.in_progress(2))


if __name__ == "__main__":
    unittest.main()
