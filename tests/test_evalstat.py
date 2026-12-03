"""Unit tests for the zero-dependency evalstat scoring engine."""
import json
import math
import unittest
from fractions import Fraction
from pathlib import Path

from evalstat import (
    EvalStatError,
    compute_pass_at_k,
    evaluate_calibration,
    evaluate_case,
    evaluate_cohens_kappa,
    evaluate_multilabel_f1,
    evaluate_pass_at_k,
    evaluate_text_match,
    normalize_answer,
)

ROOT = Path(__file__).resolve().parent.parent


def _invalid(case):
    report = evaluate_case(case)
    assert not report["valid"]
    assert report["results"] == []
    assert isinstance(report["error"], str) and report["error"]
    return report["error"]


class FixtureSmokeTest(unittest.TestCase):
    def test_basic_text_match(self):
        case = json.loads((ROOT / "fixtures/basic_eval.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        tm = report["results"][0]
        self.assertEqual(tm["exact_match"], 0.5)
        self.assertEqual(tm["normalized_match"], 1.0)

    def test_basic_pass_at_1(self):
        case = json.loads((ROOT / "fixtures/basic_eval.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        pk = report["results"][1]
        self.assertEqual(pk["pass_at_k"]["1"], 0.5)

    def test_strict_fixture_is_valid(self):
        case = json.loads((ROOT / "fixtures/strict_eval.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report["error"])
        self.assertEqual(len(report["results"]), 6)

    def test_strict_fixture_metric_values(self):
        case = json.loads((ROOT / "fixtures/strict_eval.json").read_text(encoding="utf-8"))
        results = evaluate_case(case)["results"]

        tm = results[0]
        self.assertEqual((tm["exact_match_count"], tm["normalized_match_count"]), (1, 3))
        self.assertEqual((tm["exact_match"], tm["normalized_match"]), (0.25, 0.75))

        pk = results[1]
        self.assertEqual(pk["pass_at_k"], {"1": 0.2675, "5": 0.337379, "500": 0.587697})
        self.assertEqual(pk["per_problem"][1]["scores"]["500"], 1.0)
        self.assertEqual(pk["per_problem"][2]["scores"]["1"], 0.0)

        f1 = results[2]
        self.assertEqual(f1["labels"], ["billing", "network", "security", "unused"])
        self.assertEqual(f1["micro_f1"], 0.75)
        self.assertEqual(f1["macro_f1"], 0.5)
        self.assertEqual(f1["weighted_f1"], 0.75)
        self.assertEqual(f1["per_label"]["security"],
                         {"tp": 0, "fp": 1, "fn": 1, "support": 1,
                          "precision": 0.0, "recall": 0.0, "f1": 0.0})

        kappa = results[3]
        self.assertEqual(kappa["observed_agreement"], 0.666667)
        self.assertEqual(kappa["expected_agreement"], 0.361111)
        self.assertEqual(kappa["kappa"], 0.478261)

        self.assertEqual(results[4]["kappa"], 1.0)

        cal = results[5]
        self.assertEqual(cal["ece"], 0.23)
        self.assertEqual(cal["mce"], 0.375)
        empty_bin = cal["bins"][2]
        self.assertEqual(empty_bin["count"], 0)
        self.assertIsNone(empty_bin["avg_confidence"])
        self.assertIsNone(empty_bin["accuracy"])
        self.assertIsNone(empty_bin["gap"])


class NormalizeAnswerTest(unittest.TestCase):
    def test_order_and_whitespace(self):
        self.assertEqual(normalize_answer("  The   Eiffel   Tower!  "), "eiffel tower")
        self.assertEqual(normalize_answer("An apple & a theater."), "apple theater")

    def test_articles_standalone_only(self):
        self.assertEqual(normalize_answer("the orange"), "orange")
        self.assertEqual(normalize_answer("a banana"), "banana")
        self.assertEqual(normalize_answer("an apple"), "apple")
        # Words merely containing article spellings are preserved.
        self.assertEqual(normalize_answer("theater banana apple another"),
                         "theater banana apple another")

    def test_ascii_punctuation_removed(self):
        self.assertEqual(normalize_answer("Hello, World!!!"), "hello world")
        # Punctuation is deleted (not replaced by space), then articles apply.
        self.assertEqual(normalize_answer("a/b (c) [d]"), "ab c d")

    def test_non_string_rejected(self):
        with self.assertRaises(EvalStatError):
            normalize_answer(123)


class TextMatchTest(unittest.TestCase):
    def _run(self, samples):
        return evaluate_text_match({"op": "text_match", "samples": samples})

    def test_multi_reference_any_hit(self):
        out = self._run([
            {"id": "a", "prediction": "The Eiffel Tower!",
             "references": ["Louvre", "eiffel   tower"]},
            {"id": "b", "prediction": "banana", "references": ["banana"]},
        ])
        self.assertEqual(out["exact_match_count"], 1)
        self.assertEqual(out["normalized_match_count"], 2)
        self.assertEqual(out["exact_match"], 0.5)
        self.assertEqual(out["normalized_match"], 1.0)
        self.assertEqual(out["per_sample"][0]["normalized_prediction"], "eiffel tower")

    def test_default_ids_and_verbatim_exact(self):
        out = self._run([{"prediction": "Tokyo", "references": ["Tokyo", "Kyoto"]}])
        self.assertEqual(out["per_sample"][0]["id"], "s0")
        self.assertTrue(out["per_sample"][0]["exact_match"])

    def test_validation_errors(self):
        with self.assertRaises(EvalStatError):
            evaluate_text_match({"op": "text_match", "samples": []})
        with self.assertRaises(EvalStatError):
            evaluate_text_match({"op": "text_match", "samples": [
                {"prediction": "x", "references": []}]})
        with self.assertRaises(EvalStatError):
            evaluate_text_match({"op": "text_match", "samples": [
                {"prediction": 1, "references": ["1"]}]})
        with self.assertRaises(EvalStatError):
            evaluate_text_match({"op": "text_match", "samples": [
                {"id": "dup", "prediction": "a", "references": ["a"]},
                {"id": "dup", "prediction": "b", "references": ["b"]}]})


class ComputePassAtKTest(unittest.TestCase):
    def test_known_exact_value(self):
        # 1 - C(6,1)/C(10,1) = 1 - 6/10 = 0.4
        self.assertEqual(compute_pass_at_k(10, 4, 1), 0.4)
        # 1 - C(6,2)/C(10,2) = 1 - 15/45 = 2/3
        self.assertAlmostEqual(compute_pass_at_k(10, 4, 2), 2 / 3, places=12)

    def test_guaranteed_when_fewer_failures_than_k(self):
        self.assertEqual(compute_pass_at_k(5, 4, 2), 1.0)  # n - c = 1 < 2
        self.assertEqual(compute_pass_at_k(5, 5, 5), 1.0)  # no failures at all

    def test_zero_correct_is_zero(self):
        self.assertEqual(compute_pass_at_k(10, 0, 3), 0.0)

    def test_large_sample_no_overflow(self):
        # comb(2000, 500) ~ 1e419 > float max; Fraction keeps it exact.
        value = compute_pass_at_k(2000, 5, 500)
        self.assertTrue(math.isfinite(value))
        self.assertAlmostEqual(value, 1.0 - float(
            Fraction(math.comb(1995, 500), math.comb(2000, 500))), places=12)

    def test_strict_integer_and_domain_checks(self):
        for args in [
            (True, 1, 1), (5, 1.0, 1), (5, 1, True),
        ]:
            with self.assertRaises(EvalStatError):
                compute_pass_at_k(*args)
        with self.assertRaises(EvalStatError):
            compute_pass_at_k(0, 0, 1)
        with self.assertRaises(EvalStatError):
            compute_pass_at_k(5, -1, 1)
        with self.assertRaises(EvalStatError):
            compute_pass_at_k(5, 6, 1)
        with self.assertRaises(EvalStatError):
            compute_pass_at_k(5, 1, 0)
        with self.assertRaises(EvalStatError):
            compute_pass_at_k(5, 1, 6)


class PassAtKEvaluationTest(unittest.TestCase):
    def test_means_and_sorted_keys(self):
        out = evaluate_pass_at_k({
            "op": "pass_at_k",
            "k_values": [5, 1, 500],
            "problems": [
                {"id": "a", "n": 2000, "c": 5},
                {"id": "b", "n": 2000, "c": 1600},
                {"id": "id", "n": 2000, "c": 0},
            ],
        })
        self.assertEqual(list(out["pass_at_k"].keys()), ["1", "5", "500"])
        self.assertEqual(out["pass_at_k"]["1"], 0.2675)
        self.assertEqual(out["per_problem"][1]["scores"]["500"], 1.0)
        # Mean is computed from unrounded per-problem values.
        self.assertEqual(out["per_problem"][0]["scores"]["1"], 0.0025)

    def test_k_beyond_n_rejected(self):
        with self.assertRaises(EvalStatError):
            evaluate_pass_at_k({
                "op": "pass_at_k", "k_values": [6],
                "problems": [{"n": 5, "c": 2}],
            })

    def test_duplicate_and_non_positive_k_rejected(self):
        with self.assertRaises(EvalStatError):
            evaluate_pass_at_k({
                "op": "pass_at_k", "k_values": [1, 1],
                "problems": [{"n": 5, "c": 2}],
            })
        with self.assertRaises(EvalStatError):
            evaluate_pass_at_k({
                "op": "pass_at_k", "k_values": [0],
                "problems": [{"n": 5, "c": 2}],
            })
        with self.assertRaises(EvalStatError):
            evaluate_pass_at_k({
                "op": "pass_at_k", "k_values": [True],
                "problems": [{"n": 5, "c": 2}],
            })

    def test_default_problem_ids_unique(self):
        out = evaluate_pass_at_k({
            "op": "pass_at_k", "k_values": [1],
            "problems": [{"n": 3, "c": 1}, {"n": 3, "c": 2}],
        })
        self.assertEqual([p["id"] for p in out["per_problem"]], ["p0", "p1"])


class MultilabelF1Test(unittest.TestCase):
    def test_declared_labels_with_zero_division_label(self):
        out = evaluate_multilabel_f1({
            "op": "multilabel_f1",
            "labels": ["billing", "network", "security", "unused"],
            "samples": [
                {"y_true": ["billing", "security"], "y_pred": ["billing", "billing"]},
                {"y_true": ["network"], "y_pred": ["network", "security"]},
                {"y_true": [], "y_pred": []},
                {"y_true": ["billing"], "y_pred": ["billing"]},
            ],
        })
        self.assertEqual(out["labels"], ["billing", "network", "security", "unused"])
        self.assertEqual(out["micro_precision"], 0.75)
        self.assertEqual(out["micro_recall"], 0.75)
        self.assertEqual(out["micro_f1"], 0.75)
        self.assertEqual(out["macro_f1"], 0.5)
        self.assertEqual(out["weighted_f1"], 0.75)
        unused = out["per_label"]["unused"]
        self.assertEqual((unused["precision"], unused["recall"], unused["f1"]),
                         (0.0, 0.0, 0.0))
        self.assertEqual(unused["support"], 0)

    def test_implicit_union_label_set_sorted(self):
        out = evaluate_multilabel_f1({
            "op": "multilabel_f1",
            "samples": [
                {"y_true": ["z"], "y_pred": ["a"]},
                {"y_true": ["a"], "y_pred": ["a", "m"]},
            ],
        })
        self.assertEqual(out["labels"], ["a", "m", "z"])

    def test_unknown_label_rejected(self):
        with self.assertRaises(EvalStatError):
            evaluate_multilabel_f1({
                "op": "multilabel_f1", "labels": ["a"],
                "samples": [{"y_true": ["b"], "y_pred": []}],
            })

    def test_duplicate_declared_labels_rejected(self):
        with self.assertRaises(EvalStatError):
            evaluate_multilabel_f1({
                "op": "multilabel_f1", "labels": ["a", "a"],
                "samples": [{"y_true": [], "y_pred": []}],
            })

    def test_empty_label_set_metrics(self):
        out = evaluate_multilabel_f1({
            "op": "multilabel_f1",
            "samples": [{"y_true": [], "y_pred": []}],
        })
        self.assertEqual(out["labels"], [])
        self.assertEqual(out["per_label"], {})
        self.assertEqual((out["micro_f1"], out["macro_f1"], out["weighted_f1"]),
                         (0.0, 0.0, 0.0))

    def test_weighted_uses_support_weights(self):
        out = evaluate_multilabel_f1({
            "op": "multilabel_f1",
            "samples": [
                {"y_true": ["x", "x"], "y_pred": ["x"]},
                {"y_true": ["x"], "y_pred": ["x"]},
                {"y_true": ["y"], "y_pred": []},
            ],
        })
        # x: f1=1.0 support=2; y: f1=0.0 support=1 -> weighted = 2/3.
        self.assertEqual(out["per_label"]["x"]["f1"], 1.0)
        self.assertAlmostEqual(out["weighted_f1"], round(2 / 3, 6), places=6)
        self.assertEqual(out["macro_f1"], 0.5)


class CohensKappaTest(unittest.TestCase):
    def test_known_value(self):
        out = evaluate_cohens_kappa({
            "op": "cohens_kappa",
            "rater_a": ["pos", "neg", "pos", "neu", "pos", "neg"],
            "rater_b": ["pos", "neg", "neu", "neu", "pos", "pos"],
        })
        self.assertEqual(out["categories"], ["neg", "neu", "pos"])
        self.assertEqual(out["observed_agreement"], 0.666667)
        self.assertEqual(out["expected_agreement"], 0.361111)
        self.assertEqual(out["kappa"], 0.478261)

    def test_pe_one_degenerate_returns_one(self):
        out = evaluate_cohens_kappa({
            "op": "cohens_kappa",
            "rater_a": ["pass", "pass", "pass"],
            "rater_b": ["pass", "pass", "pass"],
        })
        self.assertEqual(out["expected_agreement"], 1.0)
        self.assertEqual(out["kappa"], 1.0)

    def test_different_constant_labels(self):
        # Both raters constant but different labels: p_e = 0, kappa = 0.
        out = evaluate_cohens_kappa({
            "op": "cohens_kappa",
            "rater_a": ["yes", "yes"],
            "rater_b": ["no", "no"],
        })
        self.assertEqual(out["observed_agreement"], 0.0)
        self.assertEqual(out["expected_agreement"], 0.0)
        self.assertEqual(out["kappa"], 0.0)

    def test_validation_errors(self):
        with self.assertRaises(EvalStatError):
            evaluate_cohens_kappa({"op": "cohens_kappa",
                                   "rater_a": ["a"], "rater_b": []})
        with self.assertRaises(EvalStatError):
            evaluate_cohens_kappa({"op": "cohens_kappa",
                                   "rater_a": ["a", "b"], "rater_b": ["a"]})
        with self.assertRaises(EvalStatError):
            evaluate_cohens_kappa({"op": "cohens_kappa",
                                   "rater_a": ["a", ""], "rater_b": ["a", "b"]})


class CalibrationTest(unittest.TestCase):
    def test_binning_boundaries_and_metrics(self):
        out = evaluate_calibration({
            "op": "calibration", "num_bins": 4,
            "predictions": [
                {"confidence": 0.0, "correct": False},
                {"confidence": 0.25, "correct": True},
                {"confidence": 0.3, "correct": False},
                {"confidence": 0.9, "correct": True},
                {"confidence": 1.0, "correct": True},
            ],
        })
        counts = [b["count"] for b in out["bins"]]
        self.assertEqual(counts, [2, 1, 0, 2])  # 0.25 closed into bin 1
        self.assertEqual(out["bins"][0]["avg_confidence"], 0.125)
        self.assertEqual(out["bins"][0]["accuracy"], 0.5)
        self.assertEqual(out["ece"], 0.23)
        self.assertEqual(out["mce"], 0.375)

    def test_first_bin_closed_at_boundary(self):
        out = evaluate_calibration({
            "op": "calibration", "num_bins": 2,
            "predictions": [
                {"confidence": 0.5, "correct": True},
                {"confidence": 0.5, "correct": False},
            ],
        })
        self.assertEqual(out["bins"][0]["count"], 2)
        self.assertEqual(out["bins"][1]["count"], 0)
        self.assertEqual(out["bins"][1]["gap"], None)

    def test_single_bin_covers_everything(self):
        out = evaluate_calibration({
            "op": "calibration", "num_bins": 1,
            "predictions": [
                {"confidence": 0.0, "correct": False},
                {"confidence": 1.0, "correct": True},
            ],
        })
        self.assertEqual(len(out["bins"]), 1)
        self.assertEqual(out["bins"][0]["count"], 2)
        self.assertEqual(out["ece"], 0.0)
        self.assertEqual(out["mce"], 0.0)

    def test_default_num_bins_is_ten(self):
        preds = [{"confidence": i / 10, "correct": True} for i in range(10)]
        out = evaluate_calibration({"op": "calibration", "predictions": preds})
        self.assertEqual(out["num_bins"], 10)
        self.assertEqual(len(out["bins"]), 10)

    def test_validation_errors(self):
        with self.assertRaises(EvalStatError):
            evaluate_calibration({"op": "calibration", "num_bins": True,
                                  "predictions": [
                                      {"confidence": 0.5, "correct": True}]})
        with self.assertRaises(EvalStatError):
            evaluate_calibration({"op": "calibration", "num_bins": 0,
                                  "predictions": [
                                      {"confidence": 0.5, "correct": True}]})
        with self.assertRaises(EvalStatError):
            evaluate_calibration({"op": "calibration", "predictions": [
                {"confidence": 1.1, "correct": True}]})
        with self.assertRaises(EvalStatError):
            evaluate_calibration({"op": "calibration", "predictions": [
                {"confidence": -0.1, "correct": True}]})
        with self.assertRaises(EvalStatError):
            evaluate_calibration({"op": "calibration", "predictions": [
                {"confidence": True, "correct": True}]})
        with self.assertRaises(EvalStatError):
            evaluate_calibration({"op": "calibration", "predictions": [
                {"confidence": 0.5, "correct": 1}]})
        with self.assertRaises(EvalStatError):
            evaluate_calibration({"op": "calibration", "predictions": [
                {"confidence": float("nan"), "correct": True}]})
        with self.assertRaises(EvalStatError):
            evaluate_calibration({"op": "calibration", "predictions": [
                {"confidence": float("inf"), "correct": False}]})
        with self.assertRaises(EvalStatError):
            evaluate_calibration({"op": "calibration", "predictions": []})


class CaseDispatchTest(unittest.TestCase):
    def test_default_name_and_unknown_op(self):
        report = evaluate_case({"operations": [{"op": "nope"}]}, default_name="x")
        self.assertFalse(report["valid"])
        self.assertEqual(report["name"], "x")
        self.assertIn("unknown op", report["error"])

    def test_bad_case_shapes(self):
        self.assertIn("object", _invalid(["not", "an", "object"]))
        _invalid({})
        _invalid({"operations": []})
        _invalid({"name": "", "operations": [
            {"op": "text_match", "samples": [
                {"prediction": "a", "references": ["a"]}]}]})

    def test_boolean_integer_fields_rejected_end_to_end(self):
        _invalid({"operations": [
            {"op": "pass_at_k", "k_values": [1],
             "problems": [{"n": True, "c": 0}]}]})
        _invalid({"operations": [
            {"op": "pass_at_k", "k_values": [1],
             "problems": [{"n": 5, "c": 1.5}]}]})

    def test_error_isolated_to_case_contract(self):
        report = evaluate_case({
            "name": "mix",
            "operations": [
                {"op": "text_match", "samples": [
                    {"prediction": "a", "references": ["a"]}]},
                {"op": "cohens_kappa",
                 "rater_a": ["a"], "rater_b": ["a", "b"]},
            ],
        })
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])


if __name__ == "__main__":
    unittest.main()
