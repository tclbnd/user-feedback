import json
import unittest
from pathlib import Path

from ddlaudit import evaluate_case


class BasicDdlAuditTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_ddl.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        r = rep["results"][0]
        self.assertTrue(r["safe_for_zero_downtime"])
        self.assertEqual(r["statements"][0]["locks"], {"users": "SHARE UPDATE EXCLUSIVE"})


if __name__ == "__main__":
    unittest.main()
