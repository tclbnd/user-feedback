"""Basic unit tests for cdcsync."""
import json
import unittest
from pathlib import Path

from cdcsync import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicCDCSyncTest(unittest.TestCase):
    def test_basic_chunk_and_snapshot(self):
        case = json.loads((ROOT / "fixtures/basic_sync.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        ch = report["results"][0]
        self.assertEqual(ch["chunk_count"], 1)
        snap = report["results"][1]
        self.assertEqual(snap["document_count"], 2)

    def test_basic_sync_plan(self):
        case = json.loads((ROOT / "fixtures/basic_sync.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        sync = report["results"][2]
        self.assertEqual(sync["written_doc_ids"], ["doc2"])
        self.assertEqual(len(sync["chunks_to_embed"]), 1)
        self.assertEqual(sync["chunks_to_delete"], [])


if __name__ == "__main__":
    unittest.main()
