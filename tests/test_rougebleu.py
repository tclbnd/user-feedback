import math
import unittest

from rougebleu import compute_bleu, compute_rouge
from rougebleu.metrics import (
    _effective_ref_len,
    _lcs_len,
    _lcs_table,
    _ngrams,
    _tok,
    _union_lcs,
)


def bleu(samples, **kwargs):
    return compute_bleu(samples, **kwargs)


def rouge(samples, metrics, **kwargs):
    return compute_rouge(samples, metrics, **kwargs)["scores"]


class TestBleuClipping(unittest.TestCase):
    def test_exact_match_bleu_one(self):
        res = bleu([{"candidate": "a b c d", "references": ["a b c d"]}])
        self.assertEqual(res["score"], 1.0)
        self.assertEqual(res["bp"], 1.0)
        self.assertEqual(res["precisions"], [1.0, 1.0, 1.0, 1.0])

    def test_multi_ref_clips_to_max_single_reference_count(self):
        # Bug regression: counts must be clipped against the largest count in
        # any *single* reference, never the sum across references.
        res = bleu([
            {"candidate": "the the the", "references": ["a the", "the b"]}
        ], max_n=1)
        # Each reference contains "the" once -> clipped match = 1 out of 3.
        self.assertAlmostEqual(res["precisions"][0], 1 / 3, places=6)
        self.assertAlmostEqual(res["score"], 1 / 3, places=6)

    def test_strict_fixture_the_the_the_the_clipping(self):
        # The headline bug from fixtures/strict_rougebleu.json: unigram
        # precision must be 0.5, not the inflated summed value.
        res = bleu([
            {
                "candidate": "the the the the",
                "references": ["the cat is on the mat", "a b"],
            }
        ], smoothing="exp")
        self.assertEqual(res["precisions"][0], 0.5)
        self.assertEqual(res["precisions"], [0.5, round(1 / 6, 6), 0.125, 0.125])
        self.assertEqual(res["score"], 0.189959)

    def test_repeated_candidate_token_clipped_against_one_reference(self):
        res = bleu([
            {"candidate": "a a a a", "references": ["a a b c"]}
        ], max_n=1)
        self.assertEqual(res["precisions"], [0.5])

    def test_ngram_clipping_uses_largest_per_reference_count(self):
        # reference holds "x y" twice; candidate three times -> clipped to 2.
        res = bleu([
            {"candidate": "x y x y x y", "references": ["x y x y z"]}
        ], max_n=2)
        # 5 candidate bigrams: three are "x y" but only two may be counted.
        self.assertEqual(res["precisions"][1], 0.6)


class TestBleuReferenceLength(unittest.TestCase):
    def test_effective_ref_len_picks_closest(self):
        self.assertEqual(_effective_ref_len(4, [3, 6]), 3)
        self.assertEqual(_effective_ref_len(4, [2, 6]), 2)

    def test_effective_ref_len_equidistant_picks_shorter(self):
        self.assertEqual(_effective_ref_len(4, [2, 6]), 2)
        self.assertEqual(_effective_ref_len(5, [3, 7]), 3)

    def test_bp_uses_closest_not_first_reference(self):
        # Candidate length 4; first ref length 6, second 2 -> closest is 2,
        # so no brevity penalty even though the first reference is longer.
        res = bleu([
            {"candidate": "a b c d", "references": ["x y z w v u", "p q"]}
        ], max_n=1)
        self.assertEqual(res["cand_len"], 4)
        self.assertEqual(res["ref_len"], 2)
        self.assertEqual(res["bp"], 1.0)

    def test_bp_equidistant_tie_uses_shorter_reference(self):
        res = bleu([
            {"candidate": "a b c d", "references": ["x y", "a b c d e f"]}
        ], max_n=1)
        self.assertEqual(res["ref_len"], 2)
        self.assertEqual(res["bp"], 1.0)

    def test_bp_when_candidate_shorter(self):
        res = bleu([{"candidate": "a b", "references": ["a b c d e"]}])
        expected_bp = math.exp(1 - 5 / 2)
        self.assertAlmostEqual(res["bp"], round(expected_bp, 6), places=6)
        self.assertLess(res["bp"], 1.0)

    def test_ref_len_accumulates_per_sample(self):
        res = bleu([
            {"candidate": "a b", "references": ["a b"]},
            {"candidate": "x y z", "references": ["p q", "x y z w"]},
        ], max_n=1)
        # Closest lengths: 2 (exact) and 4 vs 2 -> distances 1,1 -> shorter 2.
        self.assertEqual(res["ref_len"], 4)
        self.assertEqual(res["cand_len"], 5)


class TestBleuSmoothing(unittest.TestCase):
    NO_OVERLAP = [{"candidate": "a b", "references": ["c d e f g"]}]

    def test_none_smoothing_zeroes_score_on_missing_ngram(self):
        res = bleu(self.NO_OVERLAP, smoothing="none")
        self.assertEqual(res["precisions"], [0.0, 0.0, 0.0, 0.0])
        self.assertEqual(res["score"], 0.0)

    def test_floor_smoothing_method1_epsilon(self):
        res = bleu(self.NO_OVERLAP, smoothing="floor")
        self.assertEqual(res["precisions"], [0.1, 0.1, 0.1, 0.1])
        # bp * epsilon, geometric mean of a constant equals the constant.
        expected = math.exp(1 - 5 / 2) * 0.1
        self.assertAlmostEqual(res["score"], round(expected, 6), places=6)

    def test_floor_smoothing_respects_custom_epsilon(self):
        res = bleu(self.NO_OVERLAP, smoothing="floor", epsilon=0.01)
        self.assertEqual(res["precisions"], [0.01, 0.01, 0.01, 0.01])
        self.assertAlmostEqual(res["score"], 0.002231, places=6)

    def test_floor_only_replaces_zero_precisions(self):
        res = bleu([
            {"candidate": "a b c", "references": ["a b x y z"]}
        ], smoothing="floor")
        # unigram and bigram match; trigram and 4-gram are floored.
        self.assertAlmostEqual(res["precisions"][0], 2 / 3, places=6)
        self.assertEqual(res["precisions"][1], 0.5)
        self.assertEqual(res["precisions"][2], 0.1)
        self.assertEqual(res["precisions"][3], 0.1)

    def test_add1_smoothing_method2(self):
        res = bleu(self.NO_OVERLAP, smoothing="add1")
        totals = [2, 1, 0, 0]
        expected_precs = [
            (0 + 1) / (totals[0] + 1),  # 1/3
            (0 + 1) / (totals[1] + 1),  # 1/2
            1.0,                        # (0+1)/(0+1)
            1.0,
        ]
        for got, want in zip(res["precisions"], expected_precs):
            self.assertAlmostEqual(got, round(want, 6), places=6)
        self.assertAlmostEqual(res["score"], 0.142567, places=6)

    def test_exp_smoothing_method3(self):
        res = bleu(self.NO_OVERLAP, smoothing="exp")
        # Missing ngram gets an effective count of 1/2**i over its total:
        # unigram (i=0): (1/1)/2 = 0.5; bigram (i=1): (1/2)/1 = 0.5;
        # the trigram and 4-gram totals are zero so their precision stays 0.
        self.assertEqual(res["precisions"][0], 0.5)
        self.assertEqual(res["precisions"][1], 0.5)
        self.assertEqual(res["precisions"][2], 0.0)
        self.assertEqual(res["precisions"][3], 0.0)
        self.assertEqual(res["score"], 0.0)

    def test_exp_smoothing_strict_fixture_value(self):
        res = bleu([
            {
                "candidate": "the the the the",
                "references": ["the cat is on the mat", "a b"],
            }
        ], smoothing="exp")
        # p1 = 2/4 = 0.5; missing bigram: (1/2)/3; missing 3/4-grams: (1/4)/2.
        self.assertEqual(
            res["precisions"],
            [0.5, round(1 / 6, 6), 0.125, 0.125],
        )
        self.assertEqual(res["bp"], 1.0)
        self.assertEqual(res["score"], 0.189959)

class TestBleuBoundaries(unittest.TestCase):
    def test_empty_candidate(self):
        for smoothing in ("none", "floor", "add1", "exp"):
            res = bleu([{"candidate": "", "references": ["a b c"]}],
                       smoothing=smoothing)
            self.assertEqual(res["cand_len"], 0)
            self.assertEqual(res["ref_len"], 3)
            self.assertEqual(res["bp"], 0.0)
            self.assertEqual(res["score"], 0.0)

    def test_max_n_one_returns_single_precision(self):
        res = bleu([{"candidate": "a b c", "references": ["a b c"]}], max_n=1)
        self.assertEqual(len(res["precisions"]), 1)
        self.assertEqual(res["score"], 1.0)

    def test_corpus_counts_accumulate_across_samples(self):
        res = bleu([
            {"candidate": "a b", "references": ["a b"]},
            {"candidate": "a b c", "references": ["x y z"]},
        ], smoothing="add1")
        # unigram: match 2 over total 5 -> (2+1)/(5+1) = 0.5
        # bigram:  match 1 over total 3 -> (1+1)/(3+1) = 0.5
        # trigram: match 0 over total 1 -> (0+1)/(1+1) = 0.5
        # 4-gram:  empty totals -> 1.0
        self.assertEqual(res["precisions"], [0.5, 0.5, 0.5, 1.0])
        self.assertAlmostEqual(res["score"], 0.594604, places=6)

    def test_lowercase_option(self):
        upper = bleu([{"candidate": "A B", "references": ["a b"]}], max_n=1)
        lower = bleu([{"candidate": "A B", "references": ["a b"]}],
                     max_n=1, lowercase=True)
        self.assertEqual(upper["score"], 0.0)
        self.assertEqual(lower["score"], 1.0)

    def test_output_contract_fields_and_rounding(self):
        res = bleu([{"candidate": "a b c d", "references": ["a b c d"]}])
        self.assertEqual(set(res), {"op", "score", "bp", "precisions",
                                    "cand_len", "ref_len"})
        self.assertEqual(res["op"], "bleu")
        self.assertIsInstance(res["cand_len"], int)
        self.assertIsInstance(res["ref_len"], int)


class TestRougeNgram(unittest.TestCase):
    def test_exact_match_rouge1_one(self):
        scores = rouge([{"candidate": "hello world", "references": ["hello world"]}],
                       ["rouge1"])
        self.assertEqual(scores["rouge1"]["f1"], 1.0)

    def test_rouge2_exact_match(self):
        scores = rouge([{"candidate": "a b c", "references": ["a b c"]}], ["rouge2"])
        self.assertEqual(scores["rouge2"], {"precision": 1.0, "recall": 1.0, "f1": 1.0})

    def test_rouge1_clips_repeated_tokens(self):
        scores = rouge([{"candidate": "a a a", "references": ["a b"]}], ["rouge1"])
        self.assertEqual(scores["rouge1"]["precision"], round(1 / 3, 6))
        self.assertEqual(scores["rouge1"]["recall"], 0.5)
        self.assertAlmostEqual(scores["rouge1"]["f1"], 0.4, places=6)

    def test_rouge2_zero_when_order_breaks(self):
        scores = rouge([{"candidate": "a b c d", "references": ["d c b a"]}],
                       ["rouge1", "rouge2"])
        self.assertEqual(scores["rouge1"]["f1"], 1.0)
        self.assertEqual(scores["rouge2"]["f1"], 0.0)

    def test_lowercase_option(self):
        on = rouge([{"candidate": "THE Cat", "references": ["the cat"]}],
                   ["rouge1"], lowercase=True)
        off = rouge([{"candidate": "THE Cat", "references": ["the cat"]}],
                    ["rouge1"], lowercase=False)
        self.assertEqual(on["rouge1"]["f1"], 1.0)
        self.assertEqual(off["rouge1"]["f1"], 0.0)


class TestRougeLcs(unittest.TestCase):
    def test_lcs_table_and_length_helpers(self):
        self.assertEqual(_lcs_len(["a", "b", "c"], ["a", "b", "c"]), 3)
        self.assertEqual(_lcs_len(["a", "b", "c"], ["x", "y"]), 0)
        self.assertEqual(_lcs_len([], ["a"]), 0)
        table = _lcs_table(["a", "b"], ["a"])
        self.assertEqual(table[-1][-1], 1)

    def test_rouge_l_uses_subsequence_not_token_overlap(self):
        # Reversed sequence: full token overlap but LCS of length 1.
        scores = rouge([{"candidate": "a b c d", "references": ["d c b a"]}],
                       ["rougeL"])
        self.assertEqual(scores["rougeL"]["precision"], 0.25)
        self.assertEqual(scores["rougeL"]["recall"], 0.25)
        self.assertEqual(scores["rougeL"]["f1"], 0.25)

    def test_rouge_l_partial_subsequence(self):
        scores = rouge([{"candidate": "a x b", "references": ["a b c"]}], ["rougeL"])
        # LCS = 2 ("a","b"); precision 2/3, recall 2/3.
        self.assertEqual(scores["rougeL"]["f1"], round(2 / 3, 6))

    def test_rouge_l_differs_from_rouge1(self):
        scores = rouge([{"candidate": "b\na", "references": ["a b"]}],
                       ["rouge1", "rougeL"])
        self.assertEqual(scores["rouge1"]["f1"], 1.0)
        self.assertEqual(scores["rougeL"]["f1"], 0.5)


class TestRougeLsum(unittest.TestCase):
    def test_sentence_split_union_covers_reference(self):
        # Whole-segment LCS length is 1 but per-sentence union LCS is 2.
        scores = rouge([{"candidate": "b\na", "references": ["a b"]}],
                       ["rougeL", "rougeLsum"])
        self.assertEqual(scores["rougeL"]["f1"], 0.5)
        self.assertEqual(scores["rougeLsum"], {"precision": 1.0, "recall": 1.0,
                                                "f1": 1.0})

    def test_three_token_split_coverage(self):
        scores = rouge([{"candidate": "c\na b", "references": ["a b c"]}],
                       ["rougeL", "rougeLsum"])
        self.assertAlmostEqual(scores["rougeL"]["f1"], 2 / 3, places=6)
        self.assertEqual(scores["rougeLsum"]["f1"], 1.0)

    def test_union_lcs_deduplicates_reference_positions(self):
        # Only one "b" and one "y" exist in the reference; union cannot
        # double-count them even though both candidate sentences contain them.
        union = _union_lcs([["b", "b", "the"], ["b", "b", "y"]], ["b", "y"])
        self.assertEqual(union, 2)
        scores = rouge([
            {"candidate": "b b the\nb b y", "references": ["b y"]}
        ], ["rougeLsum"])
        # numerator 2 over 6 candidate tokens -> precision 1/3; recall 2/2 = 1.
        self.assertAlmostEqual(scores["rougeLsum"]["precision"], 1 / 3, places=6)
        self.assertEqual(scores["rougeLsum"]["recall"], 1.0)

    def test_blank_lines_produce_no_sentences(self):
        scores = rouge([
            {"candidate": "a\n\n b", "references": ["a b\n c"]}
        ], ["rougeLsum"])
        # candidate sentences ["a"],["b"]; reference ["a b"],["c"]
        # union LCS = 2; precision 2/2 = 1.0; recall 2/3.
        self.assertEqual(scores["rougeLsum"]["precision"], 1.0)
        self.assertAlmostEqual(scores["rougeLsum"]["recall"], 2 / 3, places=6)
        self.assertAlmostEqual(scores["rougeLsum"]["f1"], 0.8, places=6)

    def test_multi_sentence_reference(self):
        scores = rouge([
            {"candidate": "a b c d", "references": ["a b\nc d"]}
        ], ["rougeLsum"])
        self.assertEqual(scores["rougeLsum"]["f1"], 1.0)


class TestRougeMultiReferenceAndAggregation(unittest.TestCase):
    def test_each_metric_independently_picks_best_reference(self):
        scores = rouge([
            {"candidate": "a b c", "references": ["a b x", "a b c d"]}
        ], ["rouge1", "rougeL"])
        # Second reference: p=3/3, r=3/4 -> f1 6/7 beats first ref's f1 4/5.
        self.assertEqual(scores["rouge1"]["precision"], 1.0)
        self.assertEqual(scores["rouge1"]["recall"], 0.75)
        self.assertAlmostEqual(scores["rouge1"]["f1"], 6 / 7, places=6)
        self.assertEqual(scores["rougeL"]["f1"], scores["rouge1"]["f1"])

    def test_f1_tie_broken_by_higher_recall(self):
        # Both references give f1 = 2/3; recalls are 1/2 vs 2/3.
        scores = rouge([
            {"candidate": "a b c d", "references": ["a b x y", "a b"]}
        ], ["rouge1", "rougeL"])
        self.assertEqual(scores["rouge1"]["precision"], 0.5)
        self.assertEqual(scores["rouge1"]["recall"], 1.0)
        self.assertAlmostEqual(scores["rouge1"]["f1"], 2 / 3, places=6)

    def test_lsum_multi_reference_selection(self):
        scores = rouge([
            {"candidate": "a b\nc", "references": ["z z\nz", "a b\nc"]}
        ], ["rougeLsum"])
        self.assertEqual(scores["rougeLsum"]["f1"], 1.0)

    def test_macro_average_over_samples(self):
        scores = rouge([
            {"candidate": "a b", "references": ["a b"]},
            {"candidate": "x y", "references": ["z z"]},
        ], ["rouge1"])
        # f1 values 1.0 and 0.0 -> mean 0.5.
        self.assertEqual(scores["rouge1"], {"precision": 0.5, "recall": 0.5,
                                            "f1": 0.5})

    def test_empty_candidate_scores_zero(self):
        scores = rouge([{"candidate": "", "references": ["a b"]}],
                       ["rouge1", "rougeL", "rougeLsum"])
        for m in ("rouge1", "rougeL", "rougeLsum"):
            self.assertEqual(scores[m], {"precision": 0.0, "recall": 0.0, "f1": 0.0})

    def test_strict_fixture_lcs_values(self):
        scores = rouge([
            {"candidate": "alpha beta\nbeta gamma",
             "references": ["Alpha beta gamma"]}
        ], ["rougeL", "rougeLsum"], lowercase=True)
        # LCS / union LCS = 3 of 4 candidate tokens, all 3 reference tokens.
        self.assertEqual(scores["rougeL"]["precision"], 0.75)
        self.assertEqual(scores["rougeL"]["recall"], 1.0)
        self.assertAlmostEqual(scores["rougeL"]["f1"], 6 / 7, places=6)
        self.assertEqual(scores["rougeLsum"]["f1"], scores["rougeL"]["f1"])


class TestTokenizationHelpers(unittest.TestCase):
    def test_tok_whitespace_and_lowercase(self):
        self.assertEqual(_tok("A  b\tc\n", False), ["A", "b", "c"])
        self.assertEqual(_tok("A  b\tc\n", True), ["a", "b", "c"])
        self.assertEqual(_tok("", True), [])

    def test_ngrams(self):
        self.assertEqual(_ngrams(["a", "b", "c"], 2), [("a", "b"), ("b", "c")])
        self.assertEqual(_ngrams(["a"], 2), [])
        self.assertEqual(_ngrams([], 1), [])


if __name__ == "__main__":
    unittest.main()

