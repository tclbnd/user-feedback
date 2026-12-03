"""Basic unit tests for batchctl."""
import json
import unittest
from pathlib import Path

from batchctl import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicBatchCtlTest(unittest.TestCase):
    def test_basic_pack(self):
        case = json.loads((ROOT / "fixtures/basic_batch.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0, r1 = report["results"][0], report["results"][1]
        self.assertEqual(r0["status"], "ok")
        self.assertEqual(r0["summary"]["shard_count"], 1)
        self.assertEqual(r0["summary"]["packed_records"], 2)
        self.assertEqual(r1["summary"]["packed_records"], 2)

    def test_basic_reconcile(self):
        case = json.loads((ROOT / "fixtures/basic_batch.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r2 = report["results"][2]
        self.assertEqual([x["custom_id"] for x in r2["ordered_records"]], ["req-1", "req-2"])
        self.assertEqual(r2["summary"]["succeeded"], 2)
        self.assertEqual(r2["summary"]["usage"]["total_tokens"], 35)


if __name__ == "__main__":
    unittest.main()
