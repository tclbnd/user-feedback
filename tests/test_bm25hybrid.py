"""Unit tests for bm25hybrid."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from bm25hybrid import rank_case

ROOT = Path(__file__).resolve().parents[1]


class TestBm25Hybrid(unittest.TestCase):
    def test_simple_bm25_order(self):
        payload = json.loads((ROOT / "fixtures" / "simple_bm25.json").read_text(encoding="utf-8"))
        res = rank_case(payload)
        self.assertTrue(res["valid"])
        self.assertEqual(res["avgdl"], 5.0)
        ids = [item["doc_id"] for item in res["bm25_ranking"]]
        self.assertEqual(ids, ["d1", "d2"])
        self.assertEqual([item["doc_id"] for item in res["final_ranking"]], ["d1", "d2"])

    def test_cli_outputs_json_array(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "rag_rank.py"), "fixtures/simple_bm25.json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 1)
        self.assertTrue(data[0]["valid"])
        self.assertEqual(data[0]["name"], "simple_bm25")


if __name__ == "__main__":
    unittest.main()
