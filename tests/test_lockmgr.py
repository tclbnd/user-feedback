import json
import unittest
from pathlib import Path

from lockmgr import LockError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicReplayTest(unittest.TestCase):
    def test_codes(self):
        rep = load("basic_lockmgr.json")
        codes = [r["code"] for r in rep["results"]]
        self.assertEqual(codes[:7], ["GRANTED"] * 6 + ["WAITING"])
        self.assertEqual(codes[-3:], ["DEADLOCK_VICTIM", "COMMITTED", "TX_ENDED"])

    def test_commit_wakes_reader(self):
        rep = load("basic_lockmgr.json")
        self.assertEqual(rep["results"][7]["granted"], [{"tx": 2, "res": "shop/orders/1", "mode": "S"}])

    def test_final_state(self):
        rep = load("basic_lockmgr.json")
        self.assertEqual(rep["locks"], [])
        self.assertEqual([t["state"] for t in rep["txs"]], ["committed"] * 4 + ["aborted"])
        self.assertEqual(rep["deadlocks"], [{"event": 15, "cycle": [4, 5], "victim": 5}])

    def test_empty_events_rejected(self):
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "events": []})


if __name__ == "__main__":
    unittest.main()
