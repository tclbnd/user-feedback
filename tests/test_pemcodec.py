"""Basic unit tests for pemcodec."""
import json
import unittest
from pathlib import Path

from pemcodec import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicPemCodecTest(unittest.TestCase):
    def test_basic_encode_and_decode(self):
        case = json.loads((ROOT / "fixtures/basic_codec.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["encoded"], "666F6F")
        self.assertEqual(r[1]["encoded"], "MZXW6===")
        self.assertEqual(r[2]["data_hex"], "666f6f")

    def test_basic_pem_roundtrip(self):
        case = json.loads((ROOT / "fixtures/basic_codec.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[3]["block_count"], 1)
        self.assertEqual(r[3]["blocks"][0]["label"], "CERTIFICATE")
        self.assertEqual(r[4]["pem"], "-----BEGIN CERTIFICATE-----\nZm9v\n-----END CERTIFICATE-----\n")


if __name__ == "__main__":
    unittest.main()
