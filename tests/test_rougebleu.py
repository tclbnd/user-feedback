"""Unit tests for the rougebleu BLEU / ROUGE engine and CLI contract.

Run from the repository root with::

    python3 -B -m unittest discover -s tests -v

The suite pins the standard semantics:

* Corpus BLEU: per-reference maximum-count clipping (never summed across
  references), closest-effective reference length with shorter-wins ties,
  Papineni brevity penalty, and Chen & Cherry 2014 ``floor``/``add1``/
  ``exp`` smoothing.
* ROUGE-1/2 count overlap, whole-sequence ROUGE-L LCS, newline-split
  ROUGE-Lsum joint per-sentence LCS, per-metric best-F1 reference selection
  (recall tie-break) and macro averaging across samples.
* The ``rougebleu_check.py`` CLI exit/status contract and the two shipped
  fixtures.
"""

import contextlib
import io
import json
import math
import os
import sys
import tempfile
import unittest

# Make the repository root importable no matter how the runner is invoked
# (``python3 -m unittest``, ``pytest`` from the root, or an IDE).
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from rougebleu import compute_bleu, compute_rouge, run_operations  # noqa: E402
import rougebleu_check  # noqa: E402

FIXTURES = os.path.join(ROOT, "fixtures")


def bleu(samples, **kwargs):
    return compute_bleu(samples, **kwargs)


def rouge(samples, metrics, **kwargs):
    return compute_rouge(samples, metrics, **kwargs)


def load_fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return json.load(fh)


class TestRougeBleuBasic(unittest.TestCase):
    """The original smoke tests, preserved."""

    def test_exact_match_bleu_one(self):
        res = compute_bleu([{"candidate": "a b c d", "references": ["a b c d"]}])
        self.assertEqual(res["score"], 1.0)
        self.assertEqual(res["bp"], 1.0)

    def test_exact_match_rouge1_one(self):
        res = compute_rouge(
            [{"candidate": "hello world", "references": ["hello world"]}],
            ["rouge1"],
        )
        self.assertEqual(res["scores"]["rouge1"]["f1"], 1.0)


class TestBleuClippingAndReferenceLength(unittest.TestCase):
    def test_exact_match_full_report(self):
        res = bleu([{"candidate": "the cat sat on the mat",
                     "references": ["the cat sat on the mat"]}])
        self.assertEqual(res["op"], "bleu")
        self.assertEqual(res["score"], 1.0)
        self.assertEqual(res["bp"], 1.0)
        self.assertEqual(res["precisions"], [1.0, 1.0, 1.0, 1.0])
        self.assertEqual(res["cand_len"], 6)
        self.assertEqual(res["ref_len"], 6)

    def test_partial_overlap_hand_computed(self):
        # cand a b c vs ref a b d, max_n=2:
        # p1 = 2/3 (a,b), p2 = 1/2 (only "a b"); lengths equal -> BP 1.
        res = bleu([{"candidate": "a b c", "references": ["a b d"]}], max_n=2)
        self.assertEqual(res["precisions"], [round(2 / 3, 6), 0.5])
        self.assertAlmostEqual(res["score"], (2 / 3 * 1 / 2) ** 0.5, places=6)
        self.assertEqual(res["ref_len"], 3)

    def test_multi_reference_uses_max_count_not_sum(self):
        # Four "the" in the candidate; each reference has only two "the".
        # Correct max-clipping keeps 2 matched unigrams (p1 = 2/4 = 0.5).
        # The old sum-across-refs bug would add 2+2 = 4 and report p1 = 1.
        samples = [{
            "candidate": "the the the the",
            "references": ["the the cat", "the the dog"],
        }]
        res = bleu(samples, max_n=4, smoothing="none")
        self.assertEqual(res["precisions"][0], 0.5)
        # Bigram ("the","the") occurs once in each reference: max clip = 1
        # out of 3 candidate bigrams (the summed bug would clip 2).
        self.assertEqual(res["precisions"][1], round(1 / 3, 6))
        self.assertEqual(res["ref_len"], 3)  # both refs length 3

    def test_effective_ref_length_closest_with_tie_shorter(self):
        # Candidate length 4; ref lengths 6 and 2 are equidistant (2 each)
        # -> the shorter reference (length 2) is the effective one.
        res = bleu([{
            "candidate": "the the the the",
            "references": ["the cat is on the mat", "a b"],
        }], smoothing="exp")
        self.assertEqual(res["cand_len"], 4)
        self.assertEqual(res["ref_len"], 2)
        # Candidate is longer than the effective reference -> no penalty.
        self.assertEqual(res["bp"], 1.0)

    def test_effective_ref_length_picks_closest_regardless_of_order(self):
        # First reference is the far one (len 3); second is closest (len 6).
        res = bleu([{
            "candidate": "a b c d e",
            "references": ["a b c", "a b c d e f"],
        }], max_n=1)
        self.assertEqual(res["ref_len"], 6)
        self.assertAlmostEqual(res["bp"], math.exp(-0.2), places=6)
        self.assertEqual(res["bp"], round(math.exp(-0.2), 6))

    def test_brevity_penalty_formula(self):
        # Candidate length 2, single reference length 4 -> BP = e^(1-4/2)=e^-1.
        res = bleu([{"candidate": "a b", "references": ["a b c d"]}], max_n=1)
        self.assertEqual(res["precisions"], [1.0])
        self.assertEqual(res["bp"], round(math.exp(-1.0), 6))
        self.assertEqual(res["score"], round(math.exp(-1.0), 6))

    def test_brevity_penalty_one_when_candidate_not_shorter(self):
        # Equal lengths -> BP 1 even with imperfect precision.
        res = bleu([{"candidate": "a b c", "references": ["a b d"]}], max_n=1)
        self.assertEqual(res["bp"], 1.0)

    def test_corpus_counts_accumulate_across_samples(self):
        # Sample 1 exact (4/4 unigrams, 3/3 bigrams); sample 2 no overlap
        # (0/2 unigrams, 0/1 bigram). Corpus precisions are pooled counts,
        # NOT averages of per-sentence precisions.
        samples = [
            {"candidate": "a b c d", "references": ["a b c d"]},
            {"candidate": "x y", "references": ["p q"]},
        ]
        res = bleu(samples, max_n=2, smoothing="exp")
        self.assertEqual(res["cand_len"], 6)
        self.assertEqual(res["ref_len"], 6)
        self.assertEqual(res["precisions"], [round(4 / 6, 6), round(3 / 4, 6)])
        # Both corpus precisions are positive, so exp changes nothing here.
        self.assertAlmostEqual(res["score"], (2 / 3 * 3 / 4) ** 0.5, places=6)
        self.assertEqual(res["score"], 0.707107)

    def test_lowercase_flag(self):
        samples = [{"candidate": "THE CAT", "references": ["the cat"]}]
        on = bleu(samples, max_n=2, lowercase=True)
        off = bleu(samples, max_n=2, lowercase=False)
        self.assertEqual(on["score"], 1.0)
        self.assertEqual(on["precisions"], [1.0, 1.0])
        self.assertEqual(off["score"], 0.0)
        self.assertEqual(off["precisions"], [0.0, 0.0])

    def test_max_n_one_uses_only_unigrams(self):
        # Candidate "a a b": a-count 2 clipped by ref a-count 1; b matches 1.
        res = bleu([{"candidate": "a a b", "references": ["a b c"]}], max_n=1)
        self.assertEqual(len(res["precisions"]), 1)
        self.assertEqual(res["precisions"][0], round(2 / 3, 6))
        self.assertEqual(res["score"], round(2 / 3, 6))

    def test_empty_candidate_does_not_raise_and_scores_zero(self):
        res = bleu([{"candidate": "", "references": ["a b"]}])
        self.assertEqual(res["cand_len"], 0)
        self.assertEqual(res["ref_len"], 2)
        self.assertEqual(res["bp"], 0.0)
        self.assertEqual(res["score"], 0.0)
        self.assertEqual(res["precisions"], [0.0, 0.0, 0.0, 0.0])

    def test_empty_reference_string_is_tolerated(self):
        # Schema allows reference strings that are empty; the effective length
        # pick still works and the metric must not raise.
        res = bleu([{"candidate": "a b", "references": ["", "a b"]}], max_n=2)
        self.assertEqual(res["ref_len"], 2)
        self.assertEqual(res["score"], 1.0)


class TestBleuSmoothing(unittest.TestCase):
    # Shared case: p = [3/4, 2/3, 1/2, 0] with BP = 1 (equal lengths 4).
    CASE = [{"candidate": "a b c d", "references": ["a b c e"]}]

    def test_none_smoothing_zero_precision_gives_zero(self):
        res = bleu(self.CASE, max_n=4, smoothing="none")
        self.assertEqual(res["precisions"][3], 0.0)
        self.assertEqual(res["score"], 0.0)
        self.assertEqual(res["bp"], 1.0)

    def test_floor_method1_replaces_zero_with_epsilon(self):
        res = bleu(self.CASE, max_n=4, smoothing="floor")
        self.assertEqual(res["score"], round((0.75 * (2 / 3) * 0.5 * 0.1) ** 0.25, 6))
        self.assertEqual(res["score"], 0.397635)
        # Raw precisions are still reported (not the smoothed vector).
        self.assertEqual(res["precisions"], [0.75, 0.666667, 0.5, 0.0])

    def test_floor_respects_custom_epsilon(self):
        res = bleu(self.CASE, max_n=4, smoothing="floor", epsilon=0.01)
        self.assertEqual(res["score"], round((0.75 * (2 / 3) * 0.5 * 0.01) ** 0.25, 6))
        self.assertEqual(res["score"], 0.223607)

    def test_floor_does_not_touch_positive_precisions(self):
        # No zero precision at max_n=3 -> floor is a no-op.
        res = bleu(self.CASE, max_n=3, smoothing="floor", epsilon=0.9)
        raw_geo = (0.75 * (2 / 3) * 0.5) ** (1 / 3)
        self.assertEqual(res["score"], round(raw_geo, 6))

    def test_add1_method2_laplace_counts(self):
        # max_n=2 case p = [2/3, 1/2], counts m=[2,1], totals M=[3,2].
        res = bleu([{"candidate": "a b c", "references": ["a b d"]}],
                   max_n=2, smoothing="add1")
        # smoothed p1 = (2+1)/(3+1) = 0.75; p2 = (1+1)/(2+1) = 2/3.
        self.assertEqual(res["precisions"], [round(2 / 3, 6), 0.5])
        self.assertEqual(res["score"], round((0.75 * (2 / 3)) ** 0.5, 6))
        self.assertEqual(res["score"], 0.707107)

    def test_add1_keeps_perfect_match_at_one(self):
        res = bleu([{"candidate": "a b c", "references": ["a b c"]}],
                   max_n=3, smoothing="add1")
        self.assertEqual(res["score"], 1.0)

    def test_exp_method3_decay_for_all_zero_orders(self):
        # "a b" vs "x y": raw p1 = p2 = 0. Exp replaces order n with e^-n.
        res = bleu([{"candidate": "a b", "references": ["x y"]}],
                   max_n=2, smoothing="exp")
        expected = math.exp(-1.5)  # sqrt(e^-1 * e^-2)
        self.assertEqual(res["precisions"], [0.0, 0.0])
        self.assertEqual(res["score"], round(expected, 6))
        self.assertEqual(res["score"], 0.22313)

    def test_exp_strict_fixture_vector(self):
        # The strict fixture BLEU case: raw p = [0.5, 0, 0, 0], BP = 1.
        # Smoothed = [0.5, e^-2, e^-3, e^-4].
        samples = [{
            "candidate": "the the the the",
            "references": ["the cat is on the mat", "a b"],
        }]
        res = bleu(samples, max_n=4, smoothing="exp", epsilon=0.1)
        smoothed = [0.5, math.exp(-2), math.exp(-3), math.exp(-4)]
        expected = math.exp(sum(math.log(p) for p in smoothed) / 4)
        self.assertEqual(res["score"], round(expected, 6))
        self.assertEqual(res["score"], 0.08863)
        self.assertEqual(res["bp"], 1.0)
        self.assertEqual(res["ref_len"], 2)

    def test_unknown_smoothing_raises(self):
        with self.assertRaises(ValueError):
            bleu([{"candidate": "a", "references": ["a"]}],
                 smoothing="bogus")


class TestRougeNgram(unittest.TestCase):
    def test_exact_match_rouge1_and_rouge2(self):
        res = rouge([{"candidate": "the cat sat on the mat",
                      "references": ["the cat sat on the mat"]}],
                     ["rouge1", "rouge2"])
        for metric in ("rouge1", "rouge2"):
            self.assertEqual(res["scores"][metric],
                             {"precision": 1.0, "recall": 1.0, "f1": 1.0})

    def test_rouge1_hand_computed(self):
        # Overlap = {the, cat} = 2; both sides have 3 tokens.
        res = rouge([{"candidate": "the cat sat", "references": ["the cat ran"]}],
                     ["rouge1"])
        self.assertEqual(res["scores"]["rouge1"],
                         {"precision": round(2 / 3, 6),
                          "recall": round(2 / 3, 6),
                          "f1": round(2 / 3, 6)})

    def test_rouge2_hand_computed(self):
        # Only bigram "the cat" overlaps; 3 candidate / 3 reference bigrams...
        # candidate bigrams: (the,cat),(cat,sat); reference: (the,cat),(cat,ran)
        res = rouge([{"candidate": "the cat sat", "references": ["the cat ran"]}],
                     ["rouge2"])
        self.assertEqual(res["scores"]["rouge2"],
                         {"precision": 0.5, "recall": 0.5, "f1": 0.5})

    def test_rouge1_counts_repeated_tokens_with_multiset_clip(self):
        # Candidate has four "the"; reference has two "the": clipped overlap 2.
        res = rouge([{"candidate": "the the the the",
                      "references": ["the the cat"]}], ["rouge1"])
        # overlap = min(4,2) = 2; P = 2/4 = 0.5; R = 2/3.
        score = res["scores"]["rouge1"]
        self.assertEqual(score["precision"], 0.5)
        self.assertEqual(score["recall"], round(2 / 3, 6))
        self.assertEqual(score["f1"], round(2 * 0.5 * (2 / 3) / (0.5 + 2 / 3), 6))

    def test_no_overlap_returns_zeros(self):
        res = rouge([{"candidate": "a b", "references": ["c d"]}],
                     ["rouge1", "rouge2"])
        for metric in ("rouge1", "rouge2"):
            self.assertEqual(res["scores"][metric],
                             {"precision": 0.0, "recall": 0.0, "f1": 0.0})

    def test_empty_candidate_returns_zeros(self):
        res = rouge([{"candidate": "", "references": ["a b c"]}], ["rouge1"])
        self.assertEqual(res["scores"]["rouge1"],
                         {"precision": 0.0, "recall": 0.0, "f1": 0.0})


class TestRougeL(unittest.TestCase):
    def test_exact_match_is_one(self):
        res = rouge([{"candidate": "a b c d", "references": ["a b c d"]}],
                     ["rougeL"])
        self.assertEqual(res["scores"]["rougeL"]["f1"], 1.0)

    def test_lcs_hand_computed(self):
        # C = a b c d, R = a c d -> LCS = 3 (a c d).
        res = rouge([{"candidate": "a b c d", "references": ["a c d"]}],
                     ["rougeL"])
        self.assertEqual(res["scores"]["rougeL"],
                         {"precision": 0.75, "recall": 1.0,
                          "f1": round(6 / 7, 6)})

    def test_lcs_requires_order_not_just_overlap(self):
        # Same token multiset but reversed order: LCS = 1 (any single token).
        res = rouge([{"candidate": "a b c d", "references": ["d c b a"]}],
                     ["rougeL"])
        score = res["scores"]["rougeL"]
        self.assertEqual(score["precision"], 0.25)
        self.assertEqual(score["recall"], 0.25)
        self.assertEqual(score["f1"], round(1 / 4, 6))

    def test_lcs_repeated_tokens_counted_by_subsequence(self):
        # Four "the" vs one "the": LCS length is 1, not the word overlap 1
        # here coincidentally; with ref ["the","cat"] LCS = 1.
        res = rouge([{"candidate": "the the the the",
                      "references": ["the cat"]}], ["rougeL"])
        self.assertEqual(res["scores"]["rougeL"],
                         {"precision": 0.25, "recall": 0.5,
                          "f1": round(1 / 3, 6)})

    def test_lcs_empty_side(self):
        res = rouge([{"candidate": "a b", "references": [""]}], ["rougeL"])
        self.assertEqual(res["scores"]["rougeL"]["f1"], 0.0)


class TestRougeLsum(unittest.TestCase):
    def test_single_line_text_matches_rouge_l(self):
        sample = [{"candidate": "a b c d", "references": ["a c d"]}]
        l = rouge(sample, ["rougeL"])["scores"]["rougeL"]
        ls = rouge(sample, ["rougeLsum"])["scores"]["rougeLsum"]
        self.assertEqual(ls, l)

    def test_newline_candidate_joint_sentence_lcs(self):
        # The strict fixture shape (lower-cased): candidate has two sentences
        # alpha beta / beta gamma; the single reference is alpha beta gamma.
        #
        # Precision side: each candidate sentence vs the joint reference:
        #   LCS([alpha,beta], [alpha,beta,gamma]) = 2
        #   LCS([beta,gamma], [alpha,beta,gamma]) = 2  -> matches 4 / 4 tokens
        # Recall side: the one reference sentence vs joint candidate
        #   LCS([alpha,beta,gamma], [alpha,beta,beta,gamma]) = 3 -> 3 / 3
        sample = [{
            "candidate": "alpha beta\nbeta gamma",
            "references": ["Alpha beta gamma"],
        }]
        res = rouge(sample, ["rougeL", "rougeLsum"], lowercase=True)
        self.assertEqual(res["scores"]["rougeL"],
                         {"precision": 0.75, "recall": 1.0,
                          "f1": round(6 / 7, 6)})
        self.assertEqual(res["scores"]["rougeLsum"],
                         {"precision": 1.0, "recall": 1.0, "f1": 1.0})

    def test_newline_reference_is_symmetric(self):
        # Mirror image: newline split lives in the reference.
        sample = [{
            "candidate": "alpha beta gamma",
            "references": ["alpha beta\nbeta gamma"],
        }]
        res = rouge(sample, ["rougeL", "rougeLsum"])
        self.assertEqual(res["scores"]["rougeL"],
                         {"precision": 1.0, "recall": 0.75,
                          "f1": round(6 / 7, 6)})
        self.assertEqual(res["scores"]["rougeLsum"],
                         {"precision": 1.0, "recall": 1.0, "f1": 1.0})

    def test_exact_multiline_match_is_one(self):
        text = "the quick brown fox\njumps over the lazy dog"
        res = rouge([{"candidate": text, "references": [text]}], ["rougeLsum"])
        self.assertEqual(res["scores"]["rougeLsum"]["f1"], 1.0)

    def test_lsum_no_overlap_across_sentences(self):
        res = rouge([{"candidate": "a b\nc d", "references": ["x y\nz w"]}],
                     ["rougeLsum"])
        self.assertEqual(res["scores"]["rougeLsum"],
                         {"precision": 0.0, "recall": 0.0, "f1": 0.0})

    def test_lsum_lowercase_applies_per_sentence(self):
        res = rouge([{"candidate": "ALPHA BETA\nBETA GAMMA",
                      "references": ["Alpha Beta Gamma"]}],
                     ["rougeLsum"], lowercase=True)
        self.assertEqual(res["scores"]["rougeLsum"]["f1"], 1.0)

    def test_trailing_newline_is_tolerated(self):
        res = rouge([{"candidate": "a b\n", "references": ["a b"]}],
                     ["rougeLsum"])
        # The empty trailing sentence contributes no tokens/matches; the
        # substantive sentence is an exact subsequence of the reference.
        self.assertEqual(res["scores"]["rougeLsum"]["f1"], 1.0)


class TestRougeReferenceSelectionAndAggregation(unittest.TestCase):
    def test_best_f1_reference_is_selected(self):
        # Ref "x y z" scores ROUGE-1 F1 = 4/5 = 0.8; ref "x y" is exact F1 1.
        res = rouge([{"candidate": "x y", "references": ["x y z", "x y"]}],
                     ["rouge1"])
        self.assertEqual(res["scores"]["rouge1"],
                         {"precision": 1.0, "recall": 1.0, "f1": 1.0})

    def test_f1_tie_breaks_to_higher_recall(self):
        # Candidate "a b c" (3 tokens).
        #  long ref  "a b c x y z": overlap 3 -> P=1, R=3/6=0.5, F1=2/3.
        #  short ref "a b x":       overlap 2 -> P=2/3, R=2/3, F1=2/3.
        # F1 ties at 2/3; the short ref has the higher recall and must win
        # even though it appears second in the reference list.
        res = rouge([{
            "candidate": "a b c",
            "references": ["a b c x y z", "a b x"],
        }], ["rouge1"])
        self.assertEqual(res["scores"]["rouge1"],
                         {"precision": round(2 / 3, 6),
                          "recall": round(2 / 3, 6),
                          "f1": round(2 / 3, 6)})

    def test_each_metric_selects_its_own_best_reference(self):
        # Candidate "a b c d e".
        #  Ref 1 "e d c b a": perfect ROUGE-1 (same unigrams) but zero
        #    ordered bigram overlap -> ROUGE-2 = 0.
        #  Ref 2 "a b": ROUGE-1 F1 = 4/7 ~= 0.5714; ROUGE-2 overlap 1 of
        #    4 candidate bigrams -> P=0.25, R=1, F1=0.4.
        # ROUGE-1 must pick ref 1 (F1 1.0); ROUGE-2 must pick ref 2 (F1 0.4
        # rather than ref 1's 0.0).
        res = rouge([{
            "candidate": "a b c d e",
            "references": ["e d c b a", "a b"],
        }], ["rouge1", "rouge2"])
        self.assertEqual(res["scores"]["rouge1"]["f1"], 1.0)
        self.assertEqual(res["scores"]["rouge2"],
                         {"precision": 0.25, "recall": 1.0, "f1": 0.4})

    def test_macro_average_across_samples(self):
        samples = [
            {"candidate": "a b", "references": ["a b"]},            # F1 1
            {"candidate": "x y", "references": ["p q"]},            # F1 0
        ]
        res = rouge(samples, ["rouge1"])
        self.assertEqual(res["scores"]["rouge1"],
                         {"precision": 0.5, "recall": 0.5, "f1": 0.5})

    def test_metric_order_is_preserved(self):
        res = rouge([{"candidate": "a b c", "references": ["a b c"]}],
                     ["rougeLsum", "rouge2", "rouge1", "rougeL"])
        self.assertEqual(list(res["scores"].keys()),
                         ["rougeLsum", "rouge2", "rouge1", "rougeL"])
        self.assertEqual(res["op"], "rouge")

    def test_all_four_metrics_exact_on_identical_text(self):
        res = rouge([{"candidate": "hello world", "references": ["hello world"]}],
                     ["rouge1", "rouge2", "rougeL", "rougeLsum"])
        for metric, score in res["scores"].items():
            self.assertEqual(score, {"precision": 1.0, "recall": 1.0, "f1": 1.0},
                             msg=metric)

    def test_multiple_references_for_lsum_picks_best(self):
        # One reference is a newline-split near-match; the other is exact.
        text = "a b\nc d"
        res = rouge([{
            "candidate": text,
            "references": ["a b c d", text],
        }], ["rougeLsum"])
        self.assertEqual(res["scores"]["rougeLsum"]["f1"], 1.0)


class TestFixturesAndOperations(unittest.TestCase):
    def test_basic_fixture_reports(self):
        payload = load_fixture("basic_rougebleu.json")
        results = run_operations(payload["operations"])
        self.assertEqual(len(results), 2)
        bleu_report, rouge_report = results
        self.assertEqual(bleu_report["op"], "bleu")
        self.assertEqual(bleu_report["score"], 1.0)
        self.assertEqual(bleu_report["bp"], 1.0)
        self.assertEqual(rouge_report["op"], "rouge")
        self.assertEqual(set(rouge_report["scores"]), {"rouge1", "rouge2"})
        for metric in ("rouge1", "rouge2"):
            self.assertEqual(rouge_report["scores"][metric]["f1"], 1.0)

    def test_strict_fixture_golden_values(self):
        payload = load_fixture("strict_rougebleu.json")
        results = run_operations(payload["operations"])
        bleu_report, rouge_report = results

        # BLEU: max-ref clipping + closest/tie-shorter ref (len 2) + exp.
        self.assertEqual(bleu_report["score"], 0.08863)
        self.assertEqual(bleu_report["bp"], 1.0)
        self.assertEqual(bleu_report["cand_len"], 4)
        self.assertEqual(bleu_report["ref_len"], 2)
        self.assertEqual(bleu_report["precisions"], [0.5, 0.0, 0.0, 0.0])

        # ROUGE-L is a real whole-sequence LCS (3 of 4 candidate tokens).
        self.assertEqual(rouge_report["scores"]["rougeL"],
                         {"precision": 0.75, "recall": 1.0,
                          "f1": 0.857143})
        # ROUGE-Lsum uses sentence-wise joint LCS over the newline split.
        self.assertEqual(rouge_report["scores"]["rougeLsum"],
                         {"precision": 1.0, "recall": 1.0, "f1": 1.0})

    def test_checker_cli_runs_fixtures_with_exit_zero(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = rougebleu_check.main([
                os.path.join(FIXTURES, "basic_rougebleu.json"),
                os.path.join(FIXTURES, "strict_rougebleu.json"),
            ])
        self.assertEqual(rc, 0)
        reports = json.loads(stdout.getvalue())
        self.assertEqual([r["name"] for r in reports],
                         ["basic_rougebleu", "strict_rougebleu"])
        self.assertTrue(all(r["valid"] and r["error"] is None for r in reports))
        self.assertEqual(len(reports[0]["results"]), 2)
        self.assertEqual(len(reports[1]["results"]), 2)

    def test_checker_cli_no_args_returns_2(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = rougebleu_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("usage", stderr.getvalue())

    def test_checker_cli_missing_file_is_invalid_and_exit_1(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = rougebleu_check.main([os.path.join(ROOT, "does_not_exist.json")])
        self.assertEqual(rc, 1)
        reports = json.loads(stdout.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertFalse(reports[0]["valid"])
        self.assertIsNotNone(reports[0]["error"])
        self.assertEqual(reports[0]["results"], [])

    def test_checker_cli_invalid_schema_is_invalid_and_exit_1(self):
        fd, path = tempfile.mkstemp(suffix=".json", dir=ROOT)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"name": "bad", "operations": [
                    {"op": "bleu", "max_n": 9,
                     "samples": [{"candidate": "a", "references": ["a"]}]}
                ]}, fh)
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = rougebleu_check.main([path])
            self.assertEqual(rc, 1)
            report = json.loads(stdout.getvalue())[0]
            self.assertFalse(report["valid"])
            self.assertIn("max_n", report["error"])
            self.assertEqual(report["results"], [])
        finally:
            os.remove(path)

    def test_checker_cli_malformed_json_is_invalid_and_exit_1(self):
        fd, path = tempfile.mkstemp(suffix=".json", dir=ROOT)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("{not valid json")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = rougebleu_check.main([path])
            self.assertEqual(rc, 1)
            report = json.loads(stdout.getvalue())[0]
            self.assertFalse(report["valid"])
            self.assertEqual(report["results"], [])
        finally:
            os.remove(path)


if __name__ == "__main__":
    unittest.main()

