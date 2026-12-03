"""Unit tests for evaljudge: position debiasing, agreement analytics and BT/Elo ranking."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from evaljudge import (
    EvalJudgeError,
    OperationError,
    aggregate_multi_judge,
    debias_pairwise_judgments,
    evaluate_case,
    fit_bradley_terry,
)

ROOT = Path(__file__).resolve().parent.parent


def round_record(prompt_id, judge_id, model_a, model_b, order, winner):
    return {
        "prompt_id": prompt_id,
        "judge_id": judge_id,
        "model_a": model_a,
        "model_b": model_b,
        "order": order,
        "winner": winner,
    }


def pair(prompt_id, judge_id, ma, mb, ab_winner, ba_winner):
    """Build a complete AB/BA pair in canonical orientation (ma < mb assumed)."""
    return [
        round_record(prompt_id, judge_id, ma, mb, "AB", ab_winner),
        round_record(prompt_id, judge_id, ma, mb, "BA", ba_winner),
    ]


class BasicEvalJudgeTest(unittest.TestCase):
    def test_basic_evaluate(self):
        case = json.loads((ROOT / "fixtures/basic_eval.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(len(r0["leaderboard"]), 2)
        self.assertEqual(r0["leaderboard"][0]["elo"], 1000.0)

    def test_basic_pair_audit(self):
        case = json.loads((ROOT / "fixtures/basic_eval.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["judge_stats"]["j1"]["consistency_rate"], 1.0)


class PositionDebiasTest(unittest.TestCase):
    def test_consistent_win_and_canonical_orientation(self):
        # Records arrive with reversed model order; the pair must be canonicalized and
        # merged without changing the displayed-slot semantics.
        judgments = [
            round_record("p1", "j1", "beta", "alpha", "AB", "second"),
            round_record("p1", "j1", "alpha", "beta", "AB", "first"),
        ]
        out = debias_pairwise_judgments(judgments)
        self.assertEqual(len(out["paired_results"]), 1)
        rec = out["paired_results"][0]
        self.assertEqual((rec["model_a"], rec["model_b"]), ("alpha", "beta"))
        self.assertEqual(rec["ab_winner"], "alpha")
        self.assertEqual(rec["ba_winner"], "alpha")
        self.assertEqual(rec["outcome"], "win")
        self.assertEqual(rec["winner"], "alpha")
        self.assertTrue(rec["consistent"])
        self.assertIsNone(rec["bias_type"])

    def test_first_position_bias_becomes_tie(self):
        # Both rounds pick the displayed first slot -> pure first-position bias.
        judgments = pair("p1", "j1", "alpha", "beta", "first", "first")
        out = debias_pairwise_judgments(judgments)
        rec = out["paired_results"][0]
        self.assertEqual(rec["outcome"], "position_inconsistent")
        self.assertEqual(rec["winner"], "tie")
        self.assertFalse(rec["consistent"])
        self.assertEqual(rec["bias_type"], "first")
        stats = out["judge_stats"]["j1"]
        self.assertEqual(stats["first_bias_count"], 1)
        self.assertEqual(stats["first_position_bias"], 1.0)
        self.assertEqual(stats["second_position_bias"], 0.0)
        self.assertEqual(stats["consistency_rate"], 0.0)

    def test_second_position_bias_becomes_tie(self):
        judgments = pair("p1", "j1", "alpha", "beta", "second", "second")
        out = debias_pairwise_judgments(judgments)
        rec = out["paired_results"][0]
        self.assertEqual(rec["outcome"], "position_inconsistent")
        self.assertEqual(rec["winner"], "tie")
        self.assertEqual(rec["bias_type"], "second")
        self.assertEqual(out["judge_stats"]["j1"]["second_bias_count"], 1)

    def test_partial_inconsistency_win_plus_tie(self):
        judgments = pair("p1", "j1", "alpha", "beta", "first", "tie")
        out = debias_pairwise_judgments(judgments)
        rec = out["paired_results"][0]
        self.assertEqual(rec["outcome"], "position_inconsistent")
        self.assertEqual(rec["bias_type"], "partial")
        self.assertEqual(out["judge_stats"]["j1"]["partial_inconsistent_count"], 1)

    def test_genuine_tie_pair(self):
        judgments = pair("p1", "j1", "alpha", "beta", "tie", "tie")
        out = debias_pairwise_judgments(judgments)
        rec = out["paired_results"][0]
        self.assertEqual(rec["outcome"], "tie")
        self.assertEqual(rec["winner"], "tie")
        self.assertTrue(rec["consistent"])
        self.assertEqual(out["judge_stats"]["j1"]["consistency_rate"], 1.0)

    def test_unpaired_half_round_rejected_then_quarantined(self):
        judgments = pair("p1", "j1", "alpha", "beta", "first", "second")
        judgments.append(round_record("p2", "j1", "alpha", "beta", "AB", "first"))
        with self.assertRaises(OperationError) as ctx:
            debias_pairwise_judgments(judgments, require_paired=True)
        self.assertEqual(ctx.exception.error_code, "UNPAIRED_JUDGMENT")

        out = debias_pairwise_judgments(judgments, require_paired=False)
        self.assertEqual(len(out["unpaired_records"]), 1)
        self.assertEqual(out["unpaired_records"][0]["prompt_id"], "p2")
        self.assertEqual(out["judge_stats"]["j1"]["unpaired_count"], 1)
        # The orphan half-round must not leak into any paired statistic.
        self.assertEqual(len(out["paired_results"]), 1)
        self.assertEqual(out["judge_stats"]["j1"]["paired_count"], 1)

    def test_duplicate_canonical_round_detection(self):
        judgments = pair("p1", "j1", "alpha", "beta", "first", "second")
        judgments.append(round_record("p1", "j1", "beta", "alpha", "BA", "second"))
        with self.assertRaises(OperationError) as ctx:
            debias_pairwise_judgments(judgments)
        self.assertEqual(ctx.exception.error_code, "DUPLICATE_JUDGMENT")

    def test_judge_stats_aggregation_rates(self):
        judgments = []
        judgments += pair("p1", "j1", "alpha", "beta", "first", "first")    # first bias
        judgments += pair("p2", "j1", "alpha", "beta", "second", "second")  # second bias
        judgments += pair("p3", "j1", "alpha", "beta", "first", "second")   # consistent
        judgments += pair("p4", "j1", "alpha", "beta", "tie", "first")      # partial
        out = debias_pairwise_judgments(judgments)
        stats = out["judge_stats"]["j1"]
        self.assertEqual(stats["paired_count"], 4)
        self.assertEqual(stats["consistent_count"], 1)
        self.assertEqual(stats["inconsistent_count"], 3)
        self.assertEqual(stats["first_bias_count"], 1)
        self.assertEqual(stats["second_bias_count"], 1)
        self.assertEqual(stats["partial_inconsistent_count"], 1)
        self.assertEqual(stats["consistency_rate"], 0.25)
        self.assertEqual(stats["first_position_bias"], 0.25)
        self.assertEqual(stats["second_position_bias"], 0.25)


class MultiJudgeAggregationTest(unittest.TestCase):
    def _debias(self, judgments):
        return debias_pairwise_judgments(judgments)["paired_results"]

    def test_plurality_vote_and_tie_plurality(self):
        # p1: 2 alpha vs 1 tie -> alpha wins; p2: 1 each -> tie plurality -> tie.
        judgments = []
        judgments += pair("p1", "j1", "alpha", "beta", "first", "second")
        judgments += pair("p1", "j2", "alpha", "beta", "first", "second")
        judgments += pair("p1", "j3", "alpha", "beta", "tie", "tie")
        judgments += pair("p2", "j1", "alpha", "beta", "first", "second")
        judgments += pair("p2", "j2", "alpha", "beta", "second", "first")
        agg, _, _ = aggregate_multi_judge(self._debias(judgments))
        by_prompt = {row["prompt_id"]: row for row in agg}
        self.assertEqual(by_prompt["p1"]["winner"], "alpha")
        self.assertEqual(by_prompt["p1"]["votes"], {"alpha": 2, "beta": 0, "tie": 1})
        self.assertEqual(by_prompt["p2"]["winner"], "tie")
        self.assertEqual(by_prompt["p2"]["votes"], {"alpha": 1, "beta": 1, "tie": 0})

    def test_position_inconsistent_votes_as_tie(self):
        judgments = pair("p1", "j1", "alpha", "beta", "first", "first")
        judgments += pair("p1", "j2", "alpha", "beta", "first", "second")
        paired = self._debias(judgments)
        agg, _, _ = aggregate_multi_judge(paired)
        self.assertEqual(agg[0]["winner"], "tie")
        self.assertEqual(agg[0]["votes"], {"alpha": 1, "beta": 0, "tie": 1})

    def test_pairwise_and_overall_agreement(self):
        judgments = []
        # j1 and j2 share p1 (agree) and p2 (disagree); j2 and j3 share p3 (agree).
        judgments += pair("p1", "j1", "alpha", "beta", "first", "second")
        judgments += pair("p1", "j2", "alpha", "beta", "first", "second")
        judgments += pair("p2", "j1", "alpha", "beta", "first", "second")
        judgments += pair("p2", "j2", "alpha", "beta", "second", "first")
        judgments += pair("p3", "j2", "gamma", "delta", "tie", "tie")
        judgments += pair("p3", "j3", "gamma", "delta", "tie", "tie")
        paired = self._debias(judgments)
        agg, agreement, overall = aggregate_multi_judge(paired)
        self.assertEqual(len(agg), 3)
        mapping = {(row["judge_a"], row["judge_b"]): row for row in agreement}
        self.assertEqual(mapping[("j1", "j2")]["shared_pairs"], 2)
        self.assertEqual(mapping[("j1", "j2")]["agreed_pairs"], 1)
        self.assertEqual(mapping[("j1", "j2")]["agreement_rate"], 0.5)
        self.assertEqual(mapping[("j2", "j3")]["shared_pairs"], 1)
        self.assertEqual(mapping[("j2", "j3")]["agreement_rate"], 1.0)
        # Pairs without shared canonical pairs must not appear.
        self.assertNotIn(("j1", "j3"), mapping)
        self.assertEqual(overall, round(2 / 3, 4))


class BradleyTerryTest(unittest.TestCase):
    def test_elo_centering_and_strength_geometric_mean(self):
        # With no data signal at all the prior keeps every model at strength 1.
        matches = [
            {"model_a": "alpha", "model_b": "beta", "winner": "tie"},
            {"model_a": "beta", "model_b": "gamma", "winner": "tie"},
            {"model_a": "alpha", "model_b": "gamma", "winner": "tie"},
        ]
        board, conv = fit_bradley_terry(matches)
        self.assertTrue(conv["converged"])
        for row in board:
            self.assertEqual(row["bt_strength"], 1.0)
            self.assertEqual(row["elo"], 1000.0)
        self.assertEqual([row["model"] for row in board], ["alpha", "beta", "gamma"])

    def test_extreme_undefeated_and_winless_converge_finitely(self):
        # alpha wins every match, delta loses every match: plain MLE would diverge.
        matches = [
            {"model_a": "alpha", "model_b": "beta", "winner": "alpha"},
            {"model_a": "alpha", "model_b": "gamma", "winner": "alpha"},
            {"model_a": "alpha", "model_b": "delta", "winner": "alpha"},
            {"model_a": "beta", "model_b": "gamma", "winner": "beta"},
            {"model_a": "beta", "model_b": "delta", "winner": "beta"},
            {"model_a": "gamma", "model_b": "delta", "winner": "gamma"},
        ]
        board, conv = fit_bradley_terry(matches)
        self.assertTrue(conv["converged"])
        self.assertLess(conv["iterations"], 10000)
        strengths = [row["bt_strength"] for row in board]
        self.assertTrue(all(s > 0 and s != float("inf") for s in strengths))
        self.assertEqual(board[0]["model"], "alpha")
        self.assertEqual(board[-1]["model"], "delta")
        self.assertEqual(board[0]["wins"], 3)
        self.assertEqual(board[-1]["losses"], 3)
        # Geometric-mean centering: product of the centered strengths is 1.
        product = 1.0
        for s in strengths:
            product *= s
        self.assertTrue(abs(product - 1.0) < 1e-5)

    def test_disconnected_graph_stays_finite_and_centered(self):
        # Two disconnected components plus an isolated-ish chain must not explode.
        matches = [
            {"model_a": "alpha", "model_b": "beta", "winner": "alpha"},
            {"model_a": "gamma", "model_b": "delta", "winner": "gamma"},
        ]
        board, conv = fit_bradley_terry(matches)
        self.assertTrue(conv["converged"])
        elos = [row["elo"] for row in board]
        self.assertTrue(all(abs(e) < 10000 for e in elos))
        product = 1.0
        for row in board:
            product *= row["bt_strength"]
        self.assertTrue(abs(product - 1.0) < 1e-5)

    def test_tie_fractional_wins_and_deterministic_tie_order(self):
        # Perfectly symmetric data -> identical Elo and win rate, model name breaks ties.
        matches = [
            {"model_a": "zeta", "model_b": "alpha", "winner": "tie"},
            {"model_a": "zeta", "model_b": "alpha", "winner": "tie"},
        ]
        board, _ = fit_bradley_terry(matches)
        self.assertEqual(board[0]["elo"], board[1]["elo"])
        self.assertEqual(board[0]["win_rate"], 0.5)
        self.assertEqual([row["model"] for row in board], ["alpha", "zeta"])
        self.assertEqual([row["rank"] for row in board], [1, 2])

    def test_reproducibility_across_runs_and_input_order(self):
        matches_a = [
            {"model_a": "alpha", "model_b": "beta", "winner": "alpha"},
            {"model_a": "beta", "model_b": "gamma", "winner": "gamma"},
            {"model_a": "alpha", "model_b": "gamma", "winner": "tie"},
        ]
        matches_b = list(reversed(matches_a))
        board_a, conv_a = fit_bradley_terry(matches_a)
        board_b, conv_b = fit_bradley_terry(matches_b)
        self.assertEqual(
            [(r["model"], r["elo"], r["bt_strength"]) for r in board_a],
            [(r["model"], r["elo"], r["bt_strength"]) for r in board_b],
        )
        self.assertEqual(conv_a["iterations"], conv_b["iterations"])

    def test_invalid_arguments_rejected(self):
        with self.assertRaises(EvalJudgeError):
            fit_bradley_terry([])
        with self.assertRaises(EvalJudgeError):
            fit_bradley_terry([{"model_a": "a", "model_b": "b", "winner": "a"}], prior=-1.0)
        with self.assertRaises(EvalJudgeError):
            fit_bradley_terry([{"model_a": "a", "model_b": "b", "winner": "a"}], tol=0)
        with self.assertRaises(EvalJudgeError):
            fit_bradley_terry([{"model_a": "a", "model_b": "b", "winner": "a"}], max_iter=True)
        with self.assertRaises(EvalJudgeError):
            fit_bradley_terry([{"model_a": "a", "model_b": "a", "winner": "tie"}])
        with self.assertRaises(EvalJudgeError):
            fit_bradley_terry([{"model_a": "a", "model_b": "b", "winner": "c"}])


class StructuralValidationTest(unittest.TestCase):
    def test_bad_case_shapes(self):
        for bad in (None, {}, {"operations": []}, {"operations": "x"}):
            report = evaluate_case(bad)
            self.assertFalse(report["valid"])

    def test_bad_judgment_fields_invalidate_case(self):
        base = pair("p1", "j1", "alpha", "beta", "first", "second")
        tampered = [dict(base[0], order="XY"), base[1]]
        report = evaluate_case({"operations": [{"op": "pair_audit", "judgments": tampered}]})
        self.assertFalse(report["valid"])

        equal_models = [dict(base[0], model_a="x", model_b="x")]
        report = evaluate_case({"operations": [{"op": "pair_audit", "judgments": equal_models}]})
        self.assertFalse(report["valid"])

    def test_unknown_op_and_bad_config_invalidate_case(self):
        judgments = pair("p1", "j1", "alpha", "beta", "first", "second")
        report = evaluate_case({"operations": [{"op": "mystery", "judgments": judgments}]})
        self.assertFalse(report["valid"])
        report = evaluate_case({
            "operations": [{"op": "pair_audit", "judgments": judgments,
                            "config": {"require_paired": "yes"}}],
        })
        self.assertFalse(report["valid"])

    def test_operation_error_is_isolated_from_sibling_operations(self):
        good = {"op": "pair_audit",
                "judgments": pair("p1", "j1", "alpha", "beta", "first", "second")}
        bad = {"op": "evaluate",
               "judgments": [round_record("p9", "j1", "alpha", "beta", "AB", "first")],
               "config": {"require_paired": True}}
        report = evaluate_case({"operations": [good, bad]})
        self.assertTrue(report["valid"])
        self.assertTrue(report["results"][0]["ok"])
        self.assertFalse(report["results"][1]["ok"])
        self.assertEqual(report["results"][1]["error_code"], "UNPAIRED_JUDGMENT")


class StrictFixtureTest(unittest.TestCase):
    def test_strict_eval_end_to_end(self):
        case = json.loads((ROOT / "fixtures/strict_eval.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        results = report["results"]

        r0 = results[0]
        self.assertTrue(r0["ok"])
        bias = {rec["prompt_id"] + ":" + rec["judge_id"]: rec
                for rec in r0["paired_results"] if not rec["consistent"]}
        self.assertEqual(bias["p3:j1"]["bias_type"], "first")
        self.assertEqual(bias["p4:j2"]["bias_type"], "second")
        self.assertEqual(r0["judge_stats"]["j1"]["consistency_rate"], 0.75)
        self.assertEqual(r0["judge_stats"]["j2"]["second_position_bias"], 0.25)
        self.assertEqual(r0["overall_agreement_rate"], 0.75)
        self.assertEqual(r0["inter_judge_agreement"][0]["shared_pairs"], 4)
        self.assertTrue(r0["bt_convergence"]["converged"])
        self.assertEqual(r0["leaderboard"][0]["model"], "alpha")
        # beta and gamma are exchangeable in the data: equal Elo, alphabetical tiebreak.
        beta = next(row for row in r0["leaderboard"] if row["model"] == "beta")
        gamma = next(row for row in r0["leaderboard"] if row["model"] == "gamma")
        self.assertEqual(beta["elo"], gamma["elo"])
        self.assertLess(beta["rank"], gamma["rank"])

        # Operation 2: strict pairing rejects the missing BA half-round.
        self.assertFalse(results[1]["ok"])
        self.assertEqual(results[1]["error_code"], "UNPAIRED_JUDGMENT")

        # Operation 3: quarantine mode keeps the case healthy and drops the orphan.
        self.assertTrue(results[2]["ok"])
        self.assertEqual(len(results[2]["unpaired_records"]), 1)
        self.assertEqual(len(results[2]["paired_results"]), 2)

        # Operation 4: direct rank calibration with an all-win model converges finitely.
        r3 = results[3]
        self.assertTrue(r3["ok"])
        self.assertTrue(r3["bt_convergence"]["converged"])
        self.assertEqual(r3["leaderboard"][0]["model"], "alpha")

    def test_cli_exit_codes_and_json(self):
        strict = ROOT / "fixtures" / "strict_eval.json"
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "evaljudge_check.py"), str(strict)],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload[0]["valid"])

        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "evaljudge_check.py")],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
