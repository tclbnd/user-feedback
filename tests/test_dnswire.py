"""Basic unit tests for dnswire."""
import json
import unittest
from pathlib import Path

from dnswire import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicDnsWireTest(unittest.TestCase):
    def test_basic_a_response_parse(self):
        case = json.loads((ROOT / "fixtures/basic_dns.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["header"]["id"], 0x1234)
        self.assertEqual(r0["answers"][0]["rdata"]["address"], "93.184.216.34")

    def test_basic_rrset_canonical_sort(self):
        case = json.loads((ROOT / "fixtures/basic_dns.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(
            [x["canonical_rdata_hex"] for x in r1["rrsets"][0]["records"]],
            ["01020304", "0a000001"],
        )


if __name__ == "__main__":
    unittest.main()
