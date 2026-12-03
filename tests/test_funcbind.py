"""Basic unit tests for funcbind."""
import json
import unittest
from pathlib import Path

from funcbind import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicFuncBindTest(unittest.TestCase):
    def test_basic_bind_and_redaction(self):
        case = json.loads((ROOT / "fixtures/basic_bind.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["bound_args"]["limit"], 10)
        self.assertEqual(r0["bound_args"]["tenant_id"], "t-01")
        self.assertEqual(r0["audit_args"]["api_key"], "***")
        self.assertEqual(r0["bound_args"]["api_key"], "k-alpha-999")

    def test_basic_batch_bind(self):
        case = json.loads((ROOT / "fixtures/basic_bind.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertEqual(r1["summary"]["total"], 1)
        self.assertEqual(r1["summary"]["accepted"], 1)


if __name__ == "__main__":
    unittest.main()
