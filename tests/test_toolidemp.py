import json
import unittest
from pathlib import Path

from toolidemp import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    def test_replay_after_write(self):
        rows = {(r["id"], r["op"]): r for r in load("basic_toolidemp.json")["events"]}
        self.assertEqual(rows[("w1", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("w2", "begin")]["decision"], "REPLAY")
        self.assertEqual(rows[("w2", "begin")]["replay_of"], "w1")
        self.assertEqual(rows[("w3", "begin")]["decision"], "EXECUTE")
        self.assertEqual(rows[("ghost", "finish")]["error"], "UNKNOWN_CALL")

    def test_versions(self):
        self.assertEqual(load("basic_toolidemp.json")["versions"], {"order:100": 1, "order:200": 1})

    def test_empty_events_rejected(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "max_entries": 2, "tools": {"t": {"mode": "readonly", "ttl": 5}}, "events": []})


if __name__ == "__main__":
    unittest.main()
