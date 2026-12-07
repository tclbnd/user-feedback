import unittest
from minhashlsh import run_scenario


class BasicMinHashTests(unittest.TestCase):
    def test_identical_pair_similarity(self):
        docs = [
            {"doc_id": "d1", "text": "one two three four five"},
            {"doc_id": "d2", "text": "one two three four five"},
        ]
        res = run_scenario(docs, [{"op": "pair_similarity", "doc_a": "d1", "doc_b": "d2", "shingle_mode": "word", "shingle_k": 2, "num_perm": 16, "seed": 1}])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["exact_jaccard"], 1.0)
        self.assertEqual(res["est_jaccard"], 1.0)

    def test_unknown_doc(self):
        docs = [{"doc_id": "d1", "text": "hello world"}]
        res = run_scenario(docs, [{"op": "pair_similarity", "doc_a": "d1", "doc_b": "missing", "shingle_mode": "word", "shingle_k": 2, "num_perm": 8, "seed": 1}])[0]
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "UNKNOWN_DOC")


if __name__ == "__main__":
    unittest.main()
