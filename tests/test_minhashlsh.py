import unittest

from minhashlsh import run_scenario
from minhashlsh.dedup import _shingles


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

    def test_empty_document_similarity_is_zero(self):
        docs = [{"doc_id": "e1", "text": ""}, {"doc_id": "e2", "text": "  \n\t "}]
        res = run_scenario(docs, [{"op": "pair_similarity", "doc_a": "e1", "doc_b": "e2", "shingle_mode": "word", "shingle_k": 3, "num_perm": 16, "seed": 1}])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["exact_jaccard"], 0.0)
        self.assertEqual(res["est_jaccard"], 0.0)
        self.assertEqual(res["shingle_counts"], [0, 0])

    def test_char_mode_whitespace_normalisation(self):
        # Mixed whitespace collapses before lower-casing/shingling.
        a = _shingles("Hello   World\n\tAgain", "char", 3)
        b = _shingles("hello world again", "char", 3)
        self.assertEqual(a, b)

    def test_short_document_fallback_single_shingle(self):
        # Fewer than k tokens/chars -> the whole document is one shingle.
        # word-mode shingles are single-space joined tokens.
        self.assertEqual(_shingles("大模", "word", 3), {"大 模"})
        self.assertEqual(_shingles("大模", "char", 3), {"大模"})
        self.assertEqual(_shingles("   ", "char", 3), set())

    def test_cjk_word_mode_tokenisation(self):
        # CJK characters are individual word tokens; consecutive k tokens are
        # joined with a single space.
        tokens = _shingles("人工智能正在改变世界", "word", 3)
        self.assertEqual(len(tokens), 8)
        self.assertEqual(
            _shingles("人工智能 正在改变", "word", 2),
            {"人 工", "工 智", "智 能", "能 正", "正 在", "在 改", "改 变"},
        )


class UnionFindClusteringTests(unittest.TestCase):
    def test_transitive_chain_merges_into_one_cluster(self):
        # A~B (0.857) and B~C (0.875) pass the 0.8 threshold, A~C (0.75) does
        # not; union-find still puts all three in one connected component.
        docs = [
            {"doc_id": "A", "text": "abcdef"},
            {"doc_id": "B", "text": "abcdefg"},
            {"doc_id": "C", "text": "abcdefgh"},
        ]
        res = run_scenario(docs, [{"op": "deduplicate", "shingle_mode": "char", "shingle_k": 1, "num_perm": 32, "seed": 7, "bands": 8, "rows": 4, "threshold": 0.8, "verify_mode": "exact"}])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["clusters"], [{"representative": "A", "members": ["A", "B", "C"]}])
        self.assertEqual(res["kept_ids"], ["A"])
        self.assertEqual(res["dropped_ids"], ["B", "C"])
        # Only the two confirmed edges are reported, not the transitive A~C pair.
        self.assertEqual([(p["a"], p["b"]) for p in res["verified_pairs"]], [("A", "B"), ("B", "C")])

    def test_longest_keep_policy(self):
        docs = [
            {"doc_id": "A", "text": "abcdefghijklmnop"},
            {"doc_id": "B", "text": "abcdefghijklmnop abcdefghijklmnop"},
        ]
        res = run_scenario(docs, [{"op": "deduplicate", "shingle_mode": "char", "shingle_k": 3, "num_perm": 64, "seed": 7, "bands": 16, "rows": 4, "threshold": 0.8, "verify_mode": "exact", "keep_policy": "longest"}])[0]
        self.assertEqual(res["clusters"], [{"representative": "B", "members": ["A", "B"]}])
        self.assertEqual(res["kept_ids"], ["B"])
        self.assertEqual(res["dropped_ids"], ["A"])

    def test_longest_tie_breaks_on_doc_id(self):
        # Same text length and identical shingles -> one cluster; the tie is
        # broken by the lexicographically smallest doc_id.
        docs = [
            {"doc_id": "z", "text": "中国"},
            {"doc_id": "a", "text": "中国"},
        ]
        res = run_scenario(docs, [{"op": "deduplicate", "shingle_mode": "char", "shingle_k": 3, "num_perm": 64, "seed": 7, "bands": 16, "rows": 4, "threshold": 0.8, "verify_mode": "exact", "keep_policy": "longest"}])[0]
        self.assertEqual(res["clusters"], [{"representative": "a", "members": ["a", "z"]}])
        self.assertEqual(res["kept_ids"], ["a"])
        self.assertEqual(res["dropped_ids"], ["z"])

    def test_threshold_filters_weak_pairs(self):
        # A~B exact Jaccard is well below the 0.8 threshold, so they are not
        # candidates and stay in separate singleton clusters.
        docs = [
            {"doc_id": "A", "text": "abcdefghij"},
            {"doc_id": "B", "text": "abcdeXXXXX"},
        ]
        res = run_scenario(docs, [{"op": "deduplicate", "shingle_mode": "char", "shingle_k": 3, "num_perm": 64, "seed": 7, "bands": 16, "rows": 4, "threshold": 0.8, "verify_mode": "exact"}])[0]
        self.assertEqual(res["candidate_pair_count"], 0)
        self.assertEqual(res["verified_pairs"], [])
        self.assertEqual(len(res["clusters"]), 2)
        self.assertEqual(res["kept_ids"], ["A", "B"])
        self.assertEqual(res["dropped_ids"], [])

    def test_invalid_lsh_config(self):
        docs = [{"doc_id": "d1", "text": "hello world"}]
        res = run_scenario(docs, [{"op": "deduplicate", "shingle_mode": "word", "shingle_k": 2, "num_perm": 16, "seed": 7, "bands": 5, "rows": 4, "threshold": 0.5, "verify_mode": "exact"}])[0]
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "INVALID_LSH_CONFIG")
        self.assertIsNone(res["kept_ids"])
        self.assertIsNone(res["clusters"])


class MixedCorpusDedupTests(unittest.TestCase):
    """Mixed Chinese/English corpus: verify exactly what reaches downstream."""

    DOCS = [
        {"doc_id": "zh1", "text": "人工智能正在改变世界"},
        {"doc_id": "zh2", "text": "人工智能正在改变世界"},
        {"doc_id": "zh3", "text": "人工智能正在改变我们的生活"},
        {"doc_id": "en1", "text": "machine learning models are transforming the world"},
        {"doc_id": "en2", "text": "machine learning models are transforming the world today"},
        {"doc_id": "en3", "text": "quantum chromodynamics lecture notes on gauge theory"},
        {"doc_id": "empty", "text": "  \n\t "},
        {"doc_id": "short1", "text": "大模"},
        {"doc_id": "short2", "text": "大模"},
    ]

    def _dedup(self, **overrides):
        op = {
            "op": "deduplicate",
            "shingle_mode": "char",
            "shingle_k": 4,
            "num_perm": 64,
            "seed": 7,
            "bands": 16,
            "rows": 4,
            "threshold": 0.6,
            "verify_mode": "exact",
        }
        op.update(overrides)
        return run_scenario(self.DOCS, [op])[0]

    def _assert_partition(self, res):
        all_ids = [d["doc_id"] for d in self.DOCS]
        seen = []
        for cluster in res["clusters"]:
            self.assertIn(cluster["representative"], cluster["members"])
            seen.extend(cluster["members"])
        self.assertEqual(sorted(seen), sorted(all_ids), "clusters must partition the corpus exactly once")
        self.assertEqual(len(res["kept_ids"]), len(res["clusters"]))
        self.assertEqual(sorted(res["kept_ids"]), sorted(c["representative"] for c in res["clusters"]))
        dropped = [m for c in res["clusters"] for m in c["members"] if m != c["representative"]]
        self.assertEqual(sorted(res["dropped_ids"]), sorted(dropped))

    def test_char_mode_representatives(self):
        res = self._dedup()
        self.assertTrue(res["ok"])
        self._assert_partition(res)
        self.assertEqual(
            res["clusters"],
            [
                {"representative": "empty", "members": ["empty"]},
                {"representative": "en1", "members": ["en1", "en2"]},
                {"representative": "en3", "members": ["en3"]},
                {"representative": "short1", "members": ["short1", "short2"]},
                {"representative": "zh1", "members": ["zh1", "zh2"]},
                {"representative": "zh3", "members": ["zh3"]},
            ],
        )
        # Exactly these documents are fed downstream; near-duplicates and
        # empty docs are not sprayed into unrelated clusters.
        self.assertEqual(res["kept_ids"], ["empty", "en1", "en3", "short1", "zh1", "zh3"])
        self.assertEqual(res["dropped_ids"], ["en2", "short2", "zh2"])

    def test_word_mode_representatives_same_clusters(self):
        res = self._dedup(shingle_mode="word", shingle_k=3)
        self._assert_partition(res)
        self.assertEqual(res["kept_ids"], ["empty", "en1", "en3", "short1", "zh1", "zh3"])
        self.assertEqual(res["dropped_ids"], ["en2", "short2", "zh2"])

    def test_empty_documents_are_never_deduped_with_each_other(self):
        docs = [
            {"doc_id": "e1", "text": ""},
            {"doc_id": "e2", "text": "   "},
            {"doc_id": "e3", "text": "\n\t"},
        ]
        res = run_scenario(docs, [{"op": "deduplicate", "shingle_mode": "char", "shingle_k": 2, "num_perm": 16, "seed": 1, "bands": 4, "rows": 4, "threshold": 0.0, "verify_mode": "exact"}])[0]
        self.assertEqual(res["candidate_pair_count"], 0)
        self.assertEqual(len(res["clusters"]), 3)
        self.assertEqual(res["kept_ids"], ["e1", "e2", "e3"])
        self.assertEqual(res["dropped_ids"], [])

    def test_minhash_verify_mode_agrees_on_mixed_corpus(self):
        for verify_mode in ("minhash", "none"):
            res = self._dedup(verify_mode=verify_mode)
            self._assert_partition(res)
            self.assertEqual(res["kept_ids"], ["empty", "en1", "en3", "short1", "zh1", "zh3"])
            self.assertEqual(res["dropped_ids"], ["en2", "short2", "zh2"])

    def test_higher_threshold_keeps_near_duplicates(self):
        # en1/en2 exact Jaccard is ~0.885, so a 0.9 threshold must keep both.
        res = self._dedup(threshold=0.9, verify_mode="exact")
        self._assert_partition(res)
        self.assertEqual(res["kept_ids"], ["empty", "en1", "en2", "en3", "short1", "zh1", "zh3"])
        self.assertEqual(res["dropped_ids"], ["short2", "zh2"])

    def test_candidate_pairs_are_unordered_and_unique(self):
        res = self._dedup(verify_mode="none")
        pairs = [(p["a"], p["b"]) for p in res["verified_pairs"]]
        for a, b in pairs:
            self.assertLess(a, b)
        self.assertEqual(len(pairs), len(set(pairs)))
        self.assertEqual(res["candidate_pair_count"], len(pairs))


if __name__ == "__main__":
    unittest.main()
