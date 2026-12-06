import json
import unittest
from pathlib import Path

from modelroute import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    def test_selected_backends(self):
        rep = load("basic_modelroute.json")
        picks = {d["id"]: d["backend"] for d in rep["decisions"]}
        self.assertEqual(picks["r1"], "swift-small")
        self.assertEqual(picks["r2"], "atlas-large")
        self.assertEqual(picks["r4"], "atlas-large")

    def test_backend_summary(self):
        rep = load("basic_modelroute.json")
        self.assertEqual(rep["transitions"], [])
        rows = {b["id"]: (b["state"], b["calls"]) for b in rep["backends"]}
        self.assertEqual(rows["swift-small"], ("CLOSED", 2))
        self.assertEqual(rows["edge-mini"], ("CLOSED", 0))

    def test_missing_backends(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "backends": [], "routes": {}, "tenants": [], "events": []})


if __name__ == "__main__":
    unittest.main()
