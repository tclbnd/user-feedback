"""Basic unit tests for semverx."""
import json
import unittest
from pathlib import Path

from semverx import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicSemverXTest(unittest.TestCase):
    def test_basic_parse_compare_match(self):
        case = json.loads((ROOT / "fixtures/basic_semver.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertTrue(r[0]["ok"])
        self.assertEqual(r[0]["parsed"]["canonical"], "1.2.3-alpha.1+b45")
        self.assertEqual(r[1]["result"], -1)
        self.assertEqual(r[2]["matched"], ["1.2.3", "1.9.0"])

    def test_basic_resolve(self):
        case = json.loads((ROOT / "fixtures/basic_semver.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r3 = report["results"][3]
        self.assertEqual(r3["status"], "ok")
        self.assertEqual(r3["resolved"], {"app": "1.0.0", "core": "1.0.0"})


if __name__ == "__main__":
    unittest.main()
