"""Basic unit tests for toolacl."""
import json
import unittest
from pathlib import Path

from toolacl import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicToolAclTest(unittest.TestCase):
    def test_basic_allow_and_chain(self):
        case = json.loads((ROOT / "fixtures/basic_acl.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["decision"], "allow")
        self.assertEqual(r[0]["deciding_rule"], "p_allow_read")
        self.assertEqual(r[0]["audit_seq"], 0)
        self.assertEqual(len(r[0]["entry_hash"]), 64)

    def test_basic_verify_chain(self):
        case = json.loads((ROOT / "fixtures/basic_acl.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["valid"])
        self.assertEqual(r1["checked"], 1)


if __name__ == "__main__":
    unittest.main()
