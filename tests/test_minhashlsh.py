import unittest
from minhashlsh import run_scenario

NEAR_DUP_DOCS = [
    {"doc_id": "n1", "text": "the quick brown fox jumps over the lazy dog again"},
    {"doc_id": "n2", "text": "the quick brown fox jumps over the lazy dog today"},
    {"doc_id": "n3", "text": "the quick brown fox jumps over the lazy dog"},
    {"doc_id": "n4", "text": "unrelated quantum physics lecture notes today"},
    {"doc_id": "n5", "text": "the quick brown fox jumps over the lazy dog again"},
]


def dedup_op(**overrides):
    op = {"op": "deduplicate", "shingle_mode": "word", "shingle_k": 2,
          "num_perm": 64, "seed": 42, "bands": 16, "rows": 4,
          "threshold": 0.7, "verify_mode": "exact"}
    op.update(overrides)
    return op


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


class PairSimilarityTests(unittest.TestCase):
    def test_near_duplicate_estimate_tracks_exact(self):
        res = run_scenario(NEAR_DUP_DOCS, [
            {"op": "pair_similarity", "doc_a": "n1", "doc_b": "n2",
             "shingle_mode": "word", "shingle_k": 2, "num_perm": 256, "seed": 42}])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["shingle_counts"], [9, 9])
        self.assertAlmostEqual(res["exact_jaccard"], 8 / 10, places=6)
        self.assertAlmostEqual(res["est_jaccard"], res["exact_jaccard"], delta=0.1)

    def test_unrelated_pair_has_low_similarity(self):
        res = run_scenario(NEAR_DUP_DOCS, [
            {"op": "pair_similarity", "doc_a": "n1", "doc_b": "n4",
             "shingle_mode": "word", "shingle_k": 2, "num_perm": 256, "seed": 42}])[0]
        self.assertTrue(res["ok"])
        self.assertLess(res["exact_jaccard"], 0.2)
        self.assertLess(res["est_jaccard"], 0.2)

    def test_char_shingle_mode(self):
        docs = [
            {"doc_id": "c1", "text": "abcdefgh"},
            {"doc_id": "c2", "text": "abcdefgi"},
        ]
        res = run_scenario(docs, [
            {"op": "pair_similarity", "doc_a": "c1", "doc_b": "c2",
             "shingle_mode": "char", "shingle_k": 3, "num_perm": 128, "seed": 1}])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["shingle_counts"], [6, 6])
        self.assertAlmostEqual(res["exact_jaccard"], 5 / 7, places=6)

    def test_empty_shingle_sets(self):
        docs = [
            {"doc_id": "e1", "text": "   "},
            {"doc_id": "e2", "text": ""},
            {"doc_id": "e3", "text": "hello world foo"},
        ]
        res = run_scenario(docs, [
            {"op": "pair_similarity", "doc_a": "e1", "doc_b": "e2",
             "shingle_mode": "word", "shingle_k": 3, "num_perm": 32, "seed": 7},
            {"op": "pair_similarity", "doc_a": "e1", "doc_b": "e3",
             "shingle_mode": "word", "shingle_k": 3, "num_perm": 32, "seed": 7}])
        self.assertEqual(res[0]["exact_jaccard"], 1.0)
        self.assertEqual(res[0]["est_jaccard"], 1.0)
        self.assertEqual(res[0]["shingle_counts"], [0, 0])
        self.assertEqual(res[1]["exact_jaccard"], 0.0)
        self.assertEqual(res[1]["est_jaccard"], 0.0)


class DeduplicateTests(unittest.TestCase):
    def test_near_duplicates_clustered(self):
        res = run_scenario(NEAR_DUP_DOCS, [dedup_op()])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["clusters"],
                         [{"representative": "n1", "members": ["n1", "n2", "n3", "n5"]}])
        self.assertEqual(res["dropped_ids"], ["n2", "n3", "n5"])
        self.assertEqual(res["kept_ids"], ["n1", "n4"])
        self.assertEqual(res["candidate_pair_count"], 6)
        pairs = [(p["a"], p["b"]) for p in res["verified_pairs"]]
        self.assertEqual(pairs, [("n1", "n2"), ("n1", "n3"), ("n1", "n5"),
                                 ("n2", "n3"), ("n2", "n5"), ("n3", "n5")])

    def test_dropped_record_traceable_to_representative(self):
        res = run_scenario(NEAR_DUP_DOCS, [dedup_op()])[0]
        member_to_cluster = {}
        for cluster in res["clusters"]:
            self.assertIn(cluster["representative"], res["kept_ids"])
            for member in cluster["members"]:
                member_to_cluster[member] = cluster
        for dropped in res["dropped_ids"]:
            self.assertIn(dropped, member_to_cluster)
            self.assertIn(member_to_cluster[dropped]["representative"],
                          member_to_cluster[dropped]["members"])

    def test_stricter_threshold_keeps_near_variants(self):
        res = run_scenario(NEAR_DUP_DOCS, [dedup_op(threshold=0.95)])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["clusters"],
                         [{"representative": "n1", "members": ["n1", "n5"]}])
        self.assertEqual(res["dropped_ids"], ["n5"])
        self.assertEqual(res["kept_ids"], ["n1", "n2", "n3", "n4"])

    def test_keep_policy_longest(self):
        res = run_scenario(NEAR_DUP_DOCS, [dedup_op(keep_policy="longest")])[0]
        self.assertTrue(res["ok"])
        cluster = res["clusters"][0]
        self.assertEqual(cluster["representative"], "n1")
        self.assertEqual(res["kept_ids"], ["n1", "n4"])

    def test_keep_policy_longest_picks_longest_text(self):
        docs = [
            {"doc_id": "a", "text": "alpha beta gamma delta epsilon"},
            {"doc_id": "b", "text": "alpha beta gamma delta epsilon zeta"},
            {"doc_id": "c", "text": "alpha beta gamma delta epsilon zeta eta"},
        ]
        res = run_scenario(docs, [dedup_op(shingle_k=3, threshold=0.55,
                                           keep_policy="longest")])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["clusters"],
                         [{"representative": "c", "members": ["a", "b", "c"]}])
        self.assertEqual(res["dropped_ids"], ["a", "b"])

    def test_verify_modes(self):
        for mode in ("exact", "minhash", "none"):
            res = run_scenario(NEAR_DUP_DOCS, [dedup_op(verify_mode=mode)])[0]
            self.assertTrue(res["ok"], mode)
            self.assertEqual(res["dropped_ids"], ["n2", "n3", "n5"], mode)

    def test_invalid_lsh_config(self):
        for overrides in ({"bands": 5, "rows": 4},          # 5*4 != 16? num_perm=64 -> mismatch
                          {"bands": 0, "rows": 4},
                          {"threshold": 1.5},
                          {"verify_mode": "bogus"}):
            res = run_scenario(NEAR_DUP_DOCS, [dedup_op(**overrides)])[0]
            self.assertFalse(res["ok"], overrides)
            self.assertEqual(res["error_code"], "INVALID_LSH_CONFIG")
            self.assertIsNone(res["kept_ids"])
            self.assertIsNone(res["dropped_ids"])
            self.assertIsNone(res["clusters"])
            self.assertIsNone(res["candidate_pair_count"])
            self.assertIsNone(res["verified_pairs"])

    def test_short_identical_docs_still_deduplicated(self):
        docs = [
            {"doc_id": "short1", "text": "大模"},
            {"doc_id": "short2", "text": "大模"},
            {"doc_id": "short3", "text": "大模型"},
            {"doc_id": "blank1", "text": "  "},
            {"doc_id": "blank2", "text": ""},
        ]
        res = run_scenario(docs, [dedup_op(shingle_k=3, threshold=0.5)])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["clusters"],
                         [{"representative": "short1", "members": ["short1", "short2"]}])
        self.assertEqual(res["dropped_ids"], ["short2"])
        self.assertEqual(res["kept_ids"], ["blank1", "blank2", "short1", "short3"])

    def test_no_duplicates(self):
        docs = [
            {"doc_id": "x", "text": "completely different content here"},
            {"doc_id": "y", "text": "nothing alike in this other document"},
        ]
        res = run_scenario(docs, [dedup_op()])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["kept_ids"], ["x", "y"])
        self.assertEqual(res["dropped_ids"], [])
        self.assertEqual(res["clusters"], [])
        self.assertEqual(res["candidate_pair_count"], 0)
        self.assertEqual(res["verified_pairs"], [])

    def test_deterministic_across_runs(self):
        first = run_scenario(NEAR_DUP_DOCS, [dedup_op()])[0]
        second = run_scenario(NEAR_DUP_DOCS, [dedup_op()])[0]
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
