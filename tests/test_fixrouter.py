import json
import unittest
from pathlib import Path

from fixrouter import inspect_session

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


class BasicFixRouterTest(unittest.TestCase):
    def test_basic_order_flow_fixture(self):
        spec = json.loads((FIXTURES / "basic_order_flow.json").read_text(encoding="utf-8"))
        out = inspect_session(spec)
        self.assertTrue(out["valid"])
        self.assertEqual(out["final_expected_seq"], 3)
        self.assertEqual([r["msg_type"] for r in out["results"]], ["A", "D"])
        self.assertEqual(out["results"][1]["fields"]["55"], "AAPL")

    def test_rejects_empty_payload(self):
        out = inspect_session({"name": "empty", "messages": [{"id": "m1", "raw_hex": ""}]})
        self.assertFalse(out["valid"])
        self.assertEqual(out["results"][0]["action"], "reject")


if __name__ == "__main__":
    unittest.main()
