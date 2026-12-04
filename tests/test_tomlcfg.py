"""Basic unit tests for tomlcfg."""
import json
import unittest
from pathlib import Path

from tomlcfg import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicTomlCfgTest(unittest.TestCase):
    def test_basic_parse_fixture(self):
        case = json.loads((ROOT / "fixtures/basic_toml.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["data"]["title"], {"type": "string", "value": "gateway"})
        self.assertEqual(r0["data"]["server"]["port"], {"type": "integer", "value": "8080"})
        self.assertEqual(r0["data"]["server"]["tls"], {"type": "bool", "value": "true"})

    def test_basic_get_fixture(self):
        case = json.loads((ROOT / "fixtures/basic_toml.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"] and r1["found"])
        self.assertEqual(r1["value"], {"type": "string", "value": "widget"})


if __name__ == "__main__":
    unittest.main()
