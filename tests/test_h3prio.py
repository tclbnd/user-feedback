import json
import unittest
from pathlib import Path

from h3prio import PriorityError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicSchedulingTest(unittest.TestCase):
    def test_basic_timeline(self):
        rep = load("basic_h3prio.json")
        self.assertEqual(rep["timeline"], [4, 4, 0, 0, 0, 8, 8])
        self.assertEqual(rep["updates"], {"applied": 1, "buffered": 0, "ignored": 0})

    def test_basic_streams(self):
        rep = load("basic_h3prio.json")
        got = [(s["stream"], s["urgency"], s["incremental"], s["finished_at"]) for s in rep["streams"]]
        self.assertEqual(got, [(0, 0, False, 4), (4, 1, False, 1), (8, 3, False, 6)])

    def test_rejects_empty_events(self):
        with self.assertRaises(PriorityError):
            evaluate_case({"name": "t", "events": []})


class StrictFixtureReplayTest(unittest.TestCase):
    """End-to-end replay exercising every parser and scheduler rule together."""

    def setUp(self):
        self.rep = load("strict_h3prio.json")

    def test_fixture_stays_valid_under_rfc_parsing(self):
        self.assertTrue(self.rep["valid"])
        self.assertIsNone(self.rep["error"])

    def test_timeline_rotates_incremental_peers(self):
        self.assertEqual(
            self.rep["timeline"],
            [0, 0, 16, 16, 20, 24, 24, 4, 4, 4, 28, 28, 8, 12, 8, 12, 8],
        )

    def test_final_stream_priorities(self):
        got = {s["stream"]: (s["urgency"], s["incremental"]) for s in self.rep["streams"]}
        self.assertEqual(got, {
            0: (2, False),    # update u=1 arrives only after stream 0 finished
            4: (4, False),    # update u=4 replaces wholesale, dropping i
            8: (4, True),
            12: (4, True),    # "i;progressive" still sets incremental
            16: (3, False),   # "U=0" unknown member -> default urgency
            20: (0, False),   # buffered update overrode the u=6 request header
            24: (3, True),    # u=9 out of range ignored, default urgency kept
            28: (4, False),   # i=?0 explicitly non-incremental
        })

    def test_update_counters(self):
        self.assertEqual(
            self.rep["updates"], {"applied": 1, "buffered": 1, "ignored": 1}
        )

    def test_buffered_update_applied_at_open(self):
        stream20 = next(s for s in self.rep["streams"] if s["stream"] == 20)
        self.assertEqual(stream20["urgency"], 0)
        self.assertEqual(stream20["opened_at"], 4)
        self.assertEqual(stream20["finished_at"], 4)


if __name__ == "__main__":
    unittest.main()
