"""Unit tests for the rougebleu BLEU/ROUGE engine and the CLI contract.

The numeric constants below are hand-computed from the Papineni /
Chen & Cherry / Lin 2004 definitions (and cross-checked with the
fixture-driven CLI run).
"""

import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from rougebleu import compute_bleu, compute_rouge

ROOT = Path(__file__).resolve().parent.parent
CHECKER = ROOT / "rougebleu_check.py"
FIXTURES = ROOT / "fixtures"


def bleu(samples, **kwargs):
    return compute_bleu(samples, **kwargs)


def rouge(samples, metrics, **kwargs):
    return compute_rouge(samples, metrics, **kwargs)


class TestRougeBleuBasic(unittest.TestCase):
    def test_exact_match_bleu_one(self):
        res = compute_bleu([{"candidate": "a b c d", "references": ["a b c d"]}])
        self.assertEqual(res["score"], 1.0)
        self.assertEqual(res["bp"], 1.0)

    def test_exact_match_rouge1_one(self):
        res = compute_rouge([{"candidate": "hello world", "references": ["hello world"]}], ["rouge1"])
        self.assertEqual(res["scores"]["rouge1"]["f1"], 1.0)


class TestCorpusBLEUClippingAndBP(unittest.TestCase):
    def test_exact_match_full_vectors(self):
        res = bleu([{"candidate": "the cat sat on the mat",
                     "references": ["the cat sat on the mat"]}], max_n=4)
        self.assertEqual(res["score"], 1.0)
        self.assertEqual(res["bp"], 1.0)
        self.assertEqual(res["precisions"], [1.0, 1.0, 1.0, 1.0])
        self.assertEqual((res["cand_len"], res["ref_len"]), (6, 6))

    def test_multi_reference_clipping_uses_max_single_ref_count(self):
        # Candidate has four "a"; refs contain two and three copies.
        # Correct clip = min(4, max(2, 3)) = 3 -> precision 3/4 = 0.75.
        # Summing reference counts would give min(4, 5) = 4 -> 1.0 (bug).
        res = bleu(
            [{"candidate": "a a a a", "references": ["a a", "a a a"]}],
            max_n=1,
        )
        self.assertEqual(res["precisions"], [0.75])
        self.assertEqual(res["score"], 0.75)
        # Closest reference length to 4 is 3 (distance 1 vs 2).
        self.assertEqual(res["ref_len"], 3)
        self.assertEqual(res["bp"], 1.0)

    def test_strict_fixture_multi_ref_and_tie_break(self):
        sample = {
            "candidate": "the the the the",
            "references": ["the cat is on the mat", "a b"],
        }
        res = bleu([sample], max_n=4, smoothing="exp")
        # Raw clipped precisions: only unigram "the" matches, clipped at
        # the single best reference count (2 in the long reference).
        self.assertEqual(res["precisions"], [0.5, 0.0, 0.0, 0.0])
        self.assertEqual(res["cand_len"], 4)
        # Refs of length 6 and 2 are equidistant from candidate length 4;
        # the tie resolves to the shorter reference (length 2) -> BP = 1.
        self.assertEqual(res["ref_len"], 2)
        self.assertEqual(res["bp"], 1.0)
        # exp smoothing with epsilon=0.1 rescues the zero orders.
        self.assertEqual(res["score"], 0.003021)

    def test_closest_reference_length_non_tie(self):
        # Candidate length 3; ref lengths 5 (distance 2) and 2 (distance 1).
        res = bleu(
            [{"candidate": "a b c", "references": ["a b c d e", "a b"]}],
            max_n=1,
        )
        self.assertEqual(res["ref_len"], 2)

    def test_brevity_penalty_formula(self):
        # Candidate 2 tokens, single reference 4 tokens, perfect unigrams.
        res = bleu(
            [{"candidate": "a b", "references": ["a b c d"]}],
            max_n=1,
            smoothing="none",
        )
        self.assertAlmostEqual(res["bp"], math.exp(-1.0), places=6)
        self.assertEqual(res["bp"], 0.367879)
        self.assertEqual(res["score"], 0.367879)

    def test_none_smoothing_zero_order_scores_zero(self):
        sample = [{"candidate": "a b c d", "references": ["a b x y"]}]
        res = bleu(sample, max_n=4, smoothing="none")
        self.assertEqual(res["precisions"], [0.5, 0.333333, 0.0, 0.0])
        self.assertEqual(res["score"], 0.0)
        self.assertEqual(res["bp"], 1.0)  # lengths equal (4 vs 4)

    def test_corpus_pooling_across_samples(self):
        samples = [
            {"candidate": "a b", "references": ["a b"]},
            {"candidate": "c d e", "references": ["c d e"]},
        ]
        res = bleu(samples, max_n=2)
        self.assertEqual((res["cand_len"], res["ref_len"]), (5, 5))
        self.assertEqual(res["precisions"], [1.0, 1.0])
        self.assertEqual(res["score"], 1.0)

    def test_lowercase_flag(self):
        sample = [{"candidate": "THE CAT", "references": ["the cat"]}]
        self.assertEqual(bleu(sample, max_n=1, lowercase=True)["score"], 1.0)
        self.assertEqual(bleu(sample, max_n=1, lowercase=False)["score"], 0.0)

    def test_empty_candidate_is_safe(self):
        res = bleu([{"candidate": "", "references": ["a b"]}])
        self.assertEqual(res["cand_len"], 0)
        self.assertEqual(res["ref_len"], 2)
        self.assertEqual(res["bp"], 0.0)
        self.assertEqual(res["score"], 0.0)
        self.assertEqual(res["precisions"], [0.0, 0.0, 0.0, 0.0])

    def test_invalid_arguments_raise(self):
        sample = [{"candidate": "a", "references": ["a"]}]
        with self.assertRaises(ValueError):
            bleu(sample, max_n=5)
        with self.assertRaises(ValueError):
            bleu(sample, smoothing="bogus")
        with self.assertRaises(ValueError):
            bleu(sample, epsilon=0)
        with self.assertRaises(ValueError):
            bleu(sample, epsilon=float("nan"))


class TestBLESmoothing(unittest.TestCase):
    """Chen & Cherry 2014 methods on m=[2,1,0,0], t=[4,3,2,1], eps=0.1."""

    SAMPLE = [{"candidate": "a b c d", "references": ["a b x y"]}]

    def test_floor_method1_constant(self):
        res = bleu(self.SAMPLE, max_n=4, smoothing="floor", epsilon=0.1)
        # smoothed precisions: [0.5, 1/3, 0.1/2=0.05, 0.1/1=0.1]
        self.assertEqual(res["score"], 0.169904)
        # Reported precisions stay the raw clipped precisions.
        self.assertEqual(res["precisions"], [0.5, 0.333333, 0.0, 0.0])

    def test_add1_method2_constant(self):
        res = bleu(self.SAMPLE, max_n=4, smoothing="add1")
        # [(3/5), (2/4), (1/3), (2/2)] = [0.6, 0.5, 1/3, 0.5]
        self.assertEqual(res["score"], 0.472871)

    def test_exp_method3_constant(self):
        res = bleu(self.SAMPLE, max_n=4, smoothing="exp", epsilon=0.1)
        # [0.5, 1/3, 0.1^3/2=0.0005, 0.1^4/1=0.0001]
        self.assertEqual(res["score"], 0.009554)

    def test_floor_epsilon_is_configurable(self):
        res = bleu(self.SAMPLE, max_n=4, smoothing="floor", epsilon=1.0)
        # zero orders become 1/2=0.5 and 1/1=1; smoothed vector is
        # [0.5, 1/3, 0.5, 1.0] -> geometric mean (1/12) ** 0.25.
        expected_gm = (0.5 * (1.0 / 3.0) * 0.5 * 1.0) ** 0.25
        self.assertAlmostEqual(res["score"], expected_gm, places=6)
        self.assertEqual(res["score"], round(expected_gm, 6))
        self.assertGreater(res["score"], 0.169904)

    def test_smoothing_never_matches_exact_override(self):
        exact = [{"candidate": "a b c", "references": ["a b c"]}]
        for mode in ("none", "floor", "add1", "exp"):
            self.assertEqual(bleu(exact, max_n=3, smoothing=mode)["score"], 1.0, mode)


class TestROUGENgram(unittest.TestCase):
    def test_rouge1_overlap_constant(self):
        res = rouge(
            [{"candidate": "the cat sat", "references": ["the cat ran"]}],
            ["rouge1"],
        )["scores"]["rouge1"]
        self.assertEqual(res, {"precision": 0.666667, "recall": 0.666667, "f1": 0.666667})

    def test_rouge2_overlap_constant(self):
        res = rouge(
            [{"candidate": "a b c d", "references": ["a b x d"]}],
            ["rouge2"],
        )["scores"]["rouge2"]
        # Only bigram "a b" overlaps; 1 of 3 candidate and 1 of 3 ref.
        self.assertEqual(res, {"precision": 0.333333, "recall": 0.333333, "f1": 0.333333})

    def test_exact_match_every_metric_is_one(self):
        sample = [{"candidate": "alpha beta gamma", "references": ["alpha beta gamma"]}]
        out = rouge(sample, ["rouge1", "rouge2", "rougeL", "rougeLsum"])["scores"]
        for metric, score in out.items():
            self.assertEqual(score, {"precision": 1.0, "recall": 1.0, "f1": 1.0}, metric)

    def test_metric_order_follows_request(self):
        out = rouge(
            [{"candidate": "a b", "references": ["a b"]}],
            ["rougeLsum", "rouge1", "rouge2", "rougeL"],
        )["scores"]
        self.assertEqual(list(out.keys()), ["rougeLsum", "rouge1", "rouge2", "rougeL"])

    def test_lowercase_flag(self):
        sample = [{"candidate": "THE Cat", "references": ["the cat"]}]
        self.assertEqual(rouge(sample, ["rouge1"], lowercase=True)["scores"]["rouge1"]["f1"], 1.0)
        self.assertEqual(rouge(sample, ["rouge1"], lowercase=False)["scores"]["rouge1"]["f1"], 0.0)

    def test_macro_average_over_samples(self):
        samples = [
            {"candidate": "a b", "references": ["a b"]},          # F1 = 1
            {"candidate": "x y", "references": ["a b"]},         # no overlap -> 0
        ]
        score = rouge(samples, ["rouge1"])["scores"]["rouge1"]
        self.assertEqual(score, {"precision": 0.5, "recall": 0.5, "f1": 0.5})

    def test_empty_inputs_are_zero_not_crash(self):
        out = rouge(
            [{"candidate": "", "references": [""]}],
            ["rouge1", "rouge2", "rougeL", "rougeLsum"],
        )["scores"]
        for metric, score in out.items():
            self.assertEqual(score["f1"], 0.0, metric)

    def test_invalid_metric_raises(self):
        with self.assertRaises(ValueError):
            rouge([{"candidate": "a", "references": ["a"]}], ["rouge3"])


class TestROUGELCS(unittest.TestCase):
    def test_rougeL_uses_lcs_not_frequency_overlap(self):
        # Reversed permutation: unigram Counter overlap is 3/3 (ROUGE-1=1),
        # but the LCS length is only 1 -> ROUGE-L F1 = 1/3.
        sample = [{"candidate": "a b c", "references": ["c b a"]}]
        r1 = rouge(sample, ["rouge1"])["scores"]["rouge1"]
        rl = rouge(sample, ["rougeL"])["scores"]["rougeL"]
        self.assertEqual(r1["f1"], 1.0)
        self.assertEqual(rl, {"precision": 0.333333, "recall": 0.333333, "f1": 0.333333})

    def test_rougeL_subsequence_precision_recall(self):
        # LCS(a b c, a x b y c) = [a, b, c] length 3.
        rl = rouge(
            [{"candidate": "a b c", "references": ["a x b y c"]}],
            ["rougeL"],
        )["scores"]["rougeL"]
        self.assertEqual(rl["precision"], 1.0)   # 3 / 3 candidate tokens
        self.assertEqual(rl["recall"], 0.6)       # 3 / 5 reference tokens
        self.assertEqual(rl["f1"], 0.75)

    def test_rougeL_strict_fixture_value(self):
        sample = [{"candidate": "alpha beta\nbeta gamma", "references": ["Alpha beta gamma"]}]
        rl = rouge(sample, ["rougeL"], lowercase=True)["scores"]["rougeL"]
        # Whole-segment LCS = [alpha, beta, gamma] length 3.
        self.assertEqual(rl, {"precision": 0.75, "recall": 1.0, "f1": 0.857143})

    def test_rougeLsum_joint_union_dedup_strict_fixture(self):
        sample = [{"candidate": "alpha beta\nbeta gamma", "references": ["Alpha beta gamma"]}]
        out = rouge(sample, ["rougeL", "rougeLsum"], lowercase=True)["scores"]
        # Two candidate sentences each LCS-match [alpha beta] and
        # [beta gamma]; the repeated reference "beta" is covered once in
        # the de-duplicated union, while every candidate token matches.
        self.assertEqual(out["rougeL"]["f1"], 0.857143)
        self.assertEqual(out["rougeLsum"], {"precision": 1.0, "recall": 1.0, "f1": 1.0})

    def test_rougeLsum_partial_union_constant(self):
        # C sentences [a x] (LCS [a]) and [y z] (no match); reference a b c.
        rls = rouge(
            [{"candidate": "a x\ny z", "references": ["a b c"]}],
            ["rougeLsum"],
        )["scores"]["rougeLsum"]
        self.assertEqual(rls["precision"], 0.25)       # 1 matched candidate / 4
        self.assertEqual(rls["recall"], 0.333333)     # 1 unique covered ref / 3
        self.assertEqual(rls["f1"], 0.285714)         # 2/7

    def test_rougeLsum_empty_sentences(self):
        rls = rouge(
            [{"candidate": "a\n\nb", "references": ["a b"]}],
            ["rougeLsum"],
        )["scores"]["rougeLsum"]
        # Empty middle sentence contributes nothing; [a] and [b] both
        # align against the single reference sentence.
        self.assertEqual(rls["f1"], 1.0)


class TestROUGEMultiReference(unittest.TestCase):
    def test_picks_best_f1_reference_independent_of_order(self):
        sample = [{"candidate": "a b", "references": ["x y", "a b"]}]
        score = rouge(sample, ["rouge1"])["scores"]["rouge1"]
        self.assertEqual(score["f1"], 1.0)

    def test_tie_on_f1_prefers_higher_recall(self):
        # candidate "a b c" (len 3):
        #  ref "a x b y z" (len 5), LCS=2 -> P=2/3, R=2/5, F1=0.5
        #  ref "c"         (len 1), LCS=1 -> P=1/3, R=1,   F1=0.5
        # Equal F1 -> the recall-1 reference ("c") must win even though
        # it is listed second.
        sample = [{"candidate": "a b c", "references": ["a x b y z", "c"]}]
        score = rouge(sample, ["rougeL"])["scores"]["rougeL"]
        self.assertEqual(score["precision"], 0.333333)
        self.assertEqual(score["recall"], 1.0)
        self.assertEqual(score["f1"], 0.5)

    def test_lsum_also_selects_best_reference(self):
        sample = [{
            "candidate": "alpha beta\nbeta gamma",
            "references": ["totally unrelated words", "Alpha beta gamma"],
        }]
        score = rouge(sample, ["rougeLsum"], lowercase=True)["scores"]["rougeLsum"]
        self.assertEqual(score["f1"], 1.0)


class TestCLI(unittest.TestCase):
    def _run_checker(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(CHECKER), *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_fixtures_run_clean_and_match_expected(self):
        proc = self._run_checker(str(FIXTURES / "basic_rougebleu.json"),
                                 str(FIXTURES / "strict_rougebleu.json"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 2)

        basic, strict = reports
        self.assertEqual(basic["name"], "basic_rougebleu")
        self.assertTrue(basic["valid"], basic.get("error"))
        basic_bleu = basic["results"][0]
        self.assertEqual(basic_bleu["op"], "bleu")
        self.assertEqual(basic_bleu["score"], 1.0)
        basic_rouge = basic["results"][1]
        self.assertEqual(basic_rouge["scores"]["rouge1"]["f1"], 1.0)
        self.assertEqual(basic_rouge["scores"]["rouge2"]["f1"], 1.0)

        self.assertEqual(strict["name"], "strict_rougebleu")
        self.assertTrue(strict["valid"], strict.get("error"))
        strict_bleu = strict["results"][0]
        self.assertEqual(strict_bleu["score"], 0.003021)
        self.assertEqual(strict_bleu["bp"], 1.0)
        self.assertEqual(strict_bleu["ref_len"], 2)
        self.assertEqual(strict_bleu["precisions"], [0.5, 0.0, 0.0, 0.0])
        strict_rouge = strict["results"][1]["scores"]
        self.assertEqual(strict_rouge["rougeL"]["f1"], 0.857143)
        self.assertEqual(strict_rouge["rougeLsum"],
                         {"precision": 1.0, "recall": 1.0, "f1": 1.0})

    def test_no_arguments_exits_2(self):
        proc = self._run_checker()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage", proc.stderr.lower())

    def test_invalid_json_report_invalid_and_exit_1(self):
        with tempfile.TemporaryDirectory(dir=str(ROOT)) as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{this is not json", encoding="utf-8")
            proc = self._run_checker(str(bad))
        self.assertEqual(proc.returncode, 1)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertFalse(report["valid"])
        self.assertTrue(report["error"])
        self.assertEqual(report["results"], [])

    def test_schema_violation_report_invalid_and_exit_1(self):
        payload = {"name": "", "operations": []}
        with tempfile.TemporaryDirectory(dir=str(ROOT)) as tmp:
            bad = Path(tmp) / "schema.json"
            bad.write_text(json.dumps(payload), encoding="utf-8")
            proc = self._run_checker(str(bad))
        self.assertEqual(proc.returncode, 1)
        report = json.loads(proc.stdout)[0]
        self.assertFalse(report["valid"])
        self.assertIn("name", report["error"])
        self.assertEqual(report["results"], [])


if __name__ == "__main__":
    unittest.main()

