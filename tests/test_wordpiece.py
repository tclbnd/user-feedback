"""Basic unit tests for wordpiecelib."""
import json
import unittest
from pathlib import Path

from wordpiecelib import evaluate_case

ROOT = Path(__file__).resolve().parent.parent


class BasicWordPieceTest(unittest.TestCase):
    def test_basic_english_tokenize_and_decode(self):
        case = json.loads((ROOT / "fixtures/basic_english.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["results"][0]["tokens"], ["hello", "world"])
        self.assertEqual(report["results"][1]["ids"], [4, 6])
        self.assertEqual(report["results"][3]["text"], "hello world")

    def test_basic_english_single_sequence_encode(self):
        case = json.loads((ROOT / "fixtures/basic_english.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        enc = report["results"][2]
        self.assertEqual(enc["tokens"], ["[CLS]", "hello", "world", "[SEP]"])
        self.assertEqual(enc["token_type_ids"], [0, 0, 0, 0])
        self.assertEqual(enc["attention_mask"], [1, 1, 1, 1])


if __name__ == "__main__":
    unittest.main()
