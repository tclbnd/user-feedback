import json
import unittest
from pathlib import Path

from ixdtf import evaluate_case, parse

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


class BasicIxdtfTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = evaluate_case(json.loads((FIXTURES / "basic_ixdtf.json").read_text(encoding="utf-8")))
        res = rep["results"]
        self.assertEqual([r["utc"] for r in res[:3]], ["1996-12-20T00:39:57Z", "1996-12-20T00:39:57Z", "2022-07-07T23:14:07Z"])
        self.assertEqual(res[2]["calendar"], "gregory")
        self.assertEqual(res[3]["local_offset"], "+09:00")
        self.assertEqual(res[4]["error_code"], "OFFSET_MISMATCH")

    def test_plain_offset_without_zone(self):
        out = parse("2021-05-05T05:05:05.250+05:30")
        self.assertEqual(out["utc"], "2021-05-04T23:35:05.25Z")
        self.assertEqual(out["local_offset"], "+05:30")
        self.assertIsNone(out["time_zone"])
