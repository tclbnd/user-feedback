import json
import math
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ndcgmap import (  # noqa: E402
    DUPLICATE_RANKED_DOC,
    NEGATIVE_GRADE_CLAMPED,
    NO_RELEVANT_DOCS,
    SHORT_RANKING,
    evaluate_ranking,
)


def _q(qid, qrels, ranking):
    return {"query_id": qid, "qrels": qrels, "ranking": ranking}


class TestGradedMetrics(unittest.TestCase):
    def test_exp_gain_and_discount(self):
        # grades 3,2 -> gains 7,3; discounts 1, 1/log2(3)
        res = evaluate_ranking(2, [_q("q", {"d1": 3, "d2": 2}, ["d1", "d2"])])
        pq = res["per_query"][0]
        self.assertAlmostEqual(pq["dcg"], 7.0 + 3.0 / 1.584962500721156, places=6)
        self.assertAlmostEqual(pq["idcg"], pq["dcg"], places=6)
        self.assertEqual(pq["ndcg"], 1.0)

    def test_linear_gain_mode(self):
        res = evaluate_ranking(
            2, [_q("q", {"d1": 1, "d2": 1}, ["d1", "d2"])], gain_mode="linear"
        )
        pq = res["per_query"][0]
        self.assertAlmostEqual(pq["dcg"], 1.0 + 1.0 / 1.584962500721156, places=6)
        self.assertEqual(pq["ndcg"], 1.0)

    def test_negative_grade_clamped_to_zero(self):
        res = evaluate_ranking(2, [_q("q", {"d1": -2, "d2": -1}, ["d1", "d2"])])
        pq = res["per_query"][0]
        self.assertEqual(pq["dcg"], 0.0)
        self.assertEqual(pq["idcg"], 0.0)
        self.assertEqual(pq["ndcg"], 0.0)
        self.assertIn(NEGATIVE_GRADE_CLAMPED, res["diagnostics"])
        # A positive doc must still clamp the negative one in the ideal order.
        res2 = evaluate_ranking(2, [_q("q", {"d1": -1, "d2": 2}, ["d2", "d1"])])
        self.assertAlmostEqual(res2["per_query"][0]["idcg"], 3.0, places=6)

    def test_idcg_uses_all_qrels_not_only_ranked(self):
        # d3 is never ranked but must enter IDCG; ideal gains @2 = [7, 1]
        res = evaluate_ranking(2, [_q("q", {"d1": 1, "d2": 1, "d3": 3}, ["d1", "d2"])])
        pq = res["per_query"][0]
        self.assertAlmostEqual(pq["idcg"], 7.0 + 1.0 / math.log2(3), places=6)
        self.assertLess(pq["ndcg"], 1.0)

    def test_duplicate_doc_keeps_slot_first_only_counts(self):
        # rank2 is a duplicate slot that must not contribute; d1 stays at rank3
        res = evaluate_ranking(
            4, [_q("q", {"d1": 3, "d2": 2, "d3": 1}, ["d2", "d2", "d1", "d3"])]
        )
        pq = res["per_query"][0]
        # rank1 d2: 3*1; rank2 dup: 0; rank3 d1: 7/log2(4); rank4 d3: 1/log2(5)
        expected_dcg = 3.0 + 7.0 / math.log2(4) + 1.0 / math.log2(5)
        self.assertAlmostEqual(pq["dcg"], expected_dcg, places=6)
        self.assertIn(DUPLICATE_RANKED_DOC, res["diagnostics"])

    def test_duplicate_beyond_k_still_diagnosed(self):
        res = evaluate_ranking(2, [_q("q", {"d1": 1}, ["d1", "x", "x"])])
        self.assertIn(DUPLICATE_RANKED_DOC, res["diagnostics"])

    def test_docs_absent_from_qrels_have_zero_gain(self):
        res = evaluate_ranking(2, [_q("q", {"d1": 1}, ["unknown", "d1"])])
        pq = res["per_query"][0]
        self.assertAlmostEqual(pq["dcg"], 1.0 / 1.584962500721156, places=6)


class TestBinaryMetrics(unittest.TestCase):
    def test_precision_denominator_is_k_for_short_ranking(self):
        res = evaluate_ranking(4, [_q("q", {"x1": 2, "x2": 2}, ["x9", "x1"])],
                               rel_threshold=2)
        pq = res["per_query"][0]
        self.assertEqual(pq["precision"], 0.25)  # 1 hit / k=4, not len=2
        self.assertEqual(pq["recall"], 0.5)      # 1 of 2 relevant docs
        self.assertIn(SHORT_RANKING, res["diagnostics"])

    def test_no_relevant_docs_zeroes_binary_metrics(self):
        res = evaluate_ranking(2, [_q("q", {"z1": 0}, ["z1"])])
        pq = res["per_query"][0]
        self.assertEqual(pq["precision"], 0.0)
        self.assertEqual(pq["recall"], 0.0)
        self.assertEqual(pq["ap"], 0.0)
        self.assertEqual(pq["rr"], 0.0)
        self.assertIn(NO_RELEVANT_DOCS, res["diagnostics"])

    def test_reciprocal_rank_first_hit_only(self):
        res = evaluate_ranking(3, [_q("q", {"a": 1, "b": 1}, ["x", "a", "b"])])
        pq = res["per_query"][0]
        self.assertAlmostEqual(pq["rr"], 0.5, places=6)
        self.assertEqual(res["macro"]["mrr"], 0.5)

    def test_rr_zero_without_hit(self):
        res = evaluate_ranking(3, [_q("q", {"a": 1}, ["x", "y", "z"])])
        self.assertEqual(res["per_query"][0]["rr"], 0.0)

    def test_average_precision_denominator_min_R_k(self):
        # R=2, k=4, hits at ranks 1,3 -> AP = (1/1 + 2/3) / 2
        res = evaluate_ranking(
            4, [_q("q", {"d1": 2, "d2": 2, "d3": 0}, ["d1", "d3", "d2", "d3"])],
            rel_threshold=2,
        )
        pq = res["per_query"][0]
        self.assertAlmostEqual(pq["ap"], (1.0 + 2.0 / 3.0) / 2.0, places=6)

    def test_ap_when_fewer_than_k_relevant(self):
        # Only R=1 relevant doc found at rank 2 -> AP = (1/2) / min(1, k) = 0.5
        res = evaluate_ranking(4, [_q("q", {"a": 1}, ["x", "a"])])
        self.assertAlmostEqual(res["per_query"][0]["ap"], 0.5, places=6)

    def test_rel_threshold_binary_decision(self):
        res = evaluate_ranking(3, [_q("q", {"a": 1, "b": 2}, ["a", "b", "x"])],
                               rel_threshold=2)
        pq = res["per_query"][0]
        self.assertAlmostEqual(pq["precision"], 1.0 / 3.0, places=6)  # only b counts
        self.assertEqual(pq["recall"], 1.0)

    def test_recall_with_missed_relevant_docs(self):
        res = evaluate_ranking(2, [_q("q", {"a": 1, "b": 1, "c": 1}, ["a", "x"])])
        self.assertAlmostEqual(res["per_query"][0]["recall"], 1.0 / 3.0, places=6)

    def test_duplicate_hit_counts_once_in_binary_metrics(self):
        res = evaluate_ranking(3, [_q("q", {"a": 1}, ["a", "a", "a"])])
        pq = res["per_query"][0]
        self.assertAlmostEqual(pq["precision"], 1.0 / 3.0, places=6)  # one hit, denominator k
        self.assertEqual(pq["recall"], 1.0)
        self.assertEqual(pq["ap"], 1.0)
        self.assertEqual(pq["rr"], 1.0)


class TestAggregationAndDiagnostics(unittest.TestCase):
    def test_macro_is_arithmetic_mean_and_rounded(self):
        qs = [
            _q("q1", {"a": 1}, ["a"]),
            _q("q2", {"b": 1, "c": 1}, ["x", "b"]),
        ]
        res = evaluate_ranking(2, qs)
        p1, p2 = res["per_query"]
        self.assertAlmostEqual(
            res["macro"]["recall"], round((p1["recall"] + p2["recall"]) / 2, 6),
            places=9,
        )
        self.assertIn(SHORT_RANKING, res["diagnostics"])

    def test_diagnostics_deduped_and_sorted_ascending(self):
        qs = [
            _q("q1", {"d1": 3, "d4": -1}, ["d2", "d2", "d1", "d4"]),
            _q("q3", {"z1": 0}, ["z1"]),
        ]
        res = evaluate_ranking(4, qs, rel_threshold=2)
        self.assertEqual(
            res["diagnostics"],
            sorted([
                DUPLICATE_RANKED_DOC,
                NO_RELEVANT_DOCS,
                SHORT_RANKING,
                NEGATIVE_GRADE_CLAMPED,
            ]),
        )

    def test_empty_ranking_short_ranking_only(self):
        res = evaluate_ranking(3, [_q("q", {"a": 1}, [])])
        pq = res["per_query"][0]
        self.assertEqual(pq["dcg"], 0.0)
        self.assertEqual(pq["idcg"], 1.0)
        self.assertEqual(pq["ndcg"], 0.0)
        self.assertEqual(pq["precision"], 0.0)
        self.assertEqual(pq["recall"], 0.0)
        self.assertEqual(res["diagnostics"], [SHORT_RANKING])


class TestCliFixtures(unittest.TestCase):
    def _run(self, *paths):
        return subprocess.run(
            [sys.executable, "-B", "ndcgmap_check.py", *paths],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )

    def test_basic_fixture(self):
        proc = self._run("fixtures/basic_ndcgmap.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        pq = r0["per_query"][0]
        self.assertAlmostEqual(pq["dcg"], 1.63093, places=6)
        self.assertEqual(r0["macro"]["ndcg"], 1.0)
        self.assertEqual(r0["macro"]["precision"], 1.0)
        self.assertEqual(r0["macro"]["recall"], 1.0)
        self.assertEqual(r0["diagnostics"], [])

    def test_strict_fixture_full_contract(self):
        proc = self._run("fixtures/strict_ndcgmap.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertEqual(r0["k"], 4)
        self.assertEqual(r0["gain_mode"], "exp")

        q1, q2, q3 = r0["per_query"]
        self.assertEqual(q1["query_id"], "q1")
        self.assertAlmostEqual(q1["dcg"], 6.5, places=6)
        self.assertAlmostEqual(q1["idcg"], 9.392789, places=6)
        self.assertAlmostEqual(q1["ndcg"], 0.69202, places=6)
        self.assertAlmostEqual(q1["ap"], 0.833333, places=6)
        self.assertEqual(q1["rr"], 1.0)
        self.assertEqual(q1["precision"], 0.5)
        self.assertEqual(q1["recall"], 1.0)

        self.assertEqual(q2["query_id"], "q2")
        self.assertAlmostEqual(q2["dcg"], 1.892789, places=6)
        self.assertAlmostEqual(q2["idcg"], 4.892789, places=6)
        self.assertAlmostEqual(q2["ndcg"], 0.386853, places=6)
        self.assertEqual(q2["ap"], 0.25)
        self.assertEqual(q2["rr"], 0.5)
        self.assertEqual(q2["precision"], 0.25)
        self.assertEqual(q2["recall"], 0.5)

        self.assertEqual(q3["query_id"], "q3")
        for f in ("dcg", "idcg", "ndcg", "ap", "rr", "precision", "recall"):
            self.assertEqual(q3[f], 0.0)

        self.assertAlmostEqual(r0["macro"]["ndcg"], 0.359624, places=6)
        self.assertAlmostEqual(r0["macro"]["map"], 0.361111, places=6)
        self.assertAlmostEqual(r0["macro"]["mrr"], 0.5, places=6)
        self.assertAlmostEqual(r0["macro"]["precision"], 0.25, places=6)
        self.assertAlmostEqual(r0["macro"]["recall"], 0.5, places=6)

        self.assertEqual(
            r0["diagnostics"],
            [
                DUPLICATE_RANKED_DOC,
                NEGATIVE_GRADE_CLAMPED,
                NO_RELEVANT_DOCS,
                SHORT_RANKING,
            ],
        )

    def test_multiple_inputs_and_exit_codes(self):
        proc = self._run(
            "fixtures/basic_ndcgmap.json", "fixtures/strict_ndcgmap.json"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_ndcgmap", "strict_ndcgmap"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_no_args_exit_2(self):
        proc = self._run()
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
