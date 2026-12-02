"""Basic unit tests for sfvcodec."""
import json
import unittest
from pathlib import Path

from sfvcodec import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicSfvCodecTest(unittest.TestCase):
    def test_basic_headers_parse_and_canonical(self):
        case = json.loads((ROOT / "fixtures/basic_headers.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report)
        self.assertEqual(
            report["results"][0]["canonical"],
            'max-age=60, mode="strict", route=v1/api, stale=?0',
        )
        self.assertEqual(
            report["results"][1]["canonical"],
            'alpha, "edge-node", 42, :aGVsbG8=:',
        )

    def test_basic_item_serialize_and_roundtrip(self):
        case = json.loads((ROOT / "fixtures/basic_headers.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report)
        self.assertEqual(report["results"][2]["canonical"], "cache-hit;ttl=30")
        self.assertTrue(report["results"][3]["idempotent"])
        self.assertEqual(report["results"][3]["canonical"], '3.25;unit="sec"')


if __name__ == "__main__":
    unittest.main()
