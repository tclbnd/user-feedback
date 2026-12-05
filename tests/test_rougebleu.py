import unittest

from rougebleu import compute_bleu, compute_rouge


class TestRougeBleuBasic(unittest.TestCase):
    def test_exact_match_bleu_one(self):
        res = compute_bleu([{"candidate": "a b c d", "references": ["a b c d"]}])
        self.assertEqual(res["score"], 1.0)
        self.assertEqual(res["bp"], 1.0)

    def test_exact_match_rouge1_one(self):
        res = compute_rouge([{"candidate": "hello world", "references": ["hello world"]}], ["rouge1"])
        self.assertEqual(res["scores"]["rouge1"]["f1"], 1.0)


if __name__ == "__main__":
    unittest.main()
