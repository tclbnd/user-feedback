import json
import math
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from logitsamp import mirostat_v2, process_logits


def _softmax(vals):
    m = max(vals)
    exps = [math.exp(v - m) for v in vals]
    s = sum(exps)
    return [e / s for e in exps]


class TestLogitsampBaseline(unittest.TestCase):
    def test_basic_topk(self):
        proc = subprocess.run(
            [sys.executable, "-B", "logitsamp_check.py", "fixtures/basic_logitsamp.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        cands = rep["results"][0]["candidates"]
        self.assertEqual([c["token_id"] for c in cands], [0, 1])

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "logitsamp_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


class TestPenalties(unittest.TestCase):
    def test_repetition_penalty_negative_logit_multiplied(self):
        # CTRL rule: negative logits are *multiplied* (pushed further down),
        # not divided, so the penalty direction never flips.
        res = process_logits([-2.0, 0.0], generated_ids=[0], repetition_penalty=2.0)
        logits = {c["token_id"]: c["logit"] for c in res["candidates"]}
        self.assertEqual(logits[0], -4.0)
        self.assertEqual(logits[1], 0.0)

    def test_repetition_penalty_positive_logit_divided(self):
        res = process_logits([4.0, 0.0], generated_ids=[0], repetition_penalty=2.0)
        logits = {c["token_id"]: c["logit"] for c in res["candidates"]}
        self.assertEqual(logits[0], 2.0)

    def test_repetition_penalty_applies_once_per_token(self):
        res = process_logits([4.0, 0.0], generated_ids=[0, 0, 0], repetition_penalty=2.0)
        logits = {c["token_id"]: c["logit"] for c in res["candidates"]}
        self.assertEqual(logits[0], 2.0)

    def test_frequency_penalty_scales_with_count(self):
        res = process_logits([5.0, 0.0], generated_ids=[0, 0, 0], frequency_penalty=0.5)
        logits = {c["token_id"]: c["logit"] for c in res["candidates"]}
        self.assertEqual(logits[0], 3.5)  # 5.0 - 0.5 * 3

    def test_presence_penalty_flat_per_token(self):
        res = process_logits([5.0, 0.0], generated_ids=[0, 0, 0], presence_penalty=0.25)
        logits = {c["token_id"]: c["logit"] for c in res["candidates"]}
        self.assertEqual(logits[0], 4.75)  # 5.0 - 0.25 (count-independent)

    def test_frequency_and_presence_combined(self):
        res = process_logits(
            [5.0, 0.0], generated_ids=[0, 0],
            frequency_penalty=0.5, presence_penalty=0.25,
        )
        logits = {c["token_id"]: c["logit"] for c in res["candidates"]}
        self.assertEqual(logits[0], 3.75)  # 5.0 - 0.5*2 - 0.25

    def test_penalties_ignore_out_of_range_ids(self):
        res = process_logits([1.0, 0.0], generated_ids=[7, -3], repetition_penalty=3.0,
                             frequency_penalty=1.0, presence_penalty=1.0)
        logits = {c["token_id"]: c["logit"] for c in res["candidates"]}
        self.assertEqual(logits[0], 1.0)
        self.assertEqual(logits[1], 0.0)


class TestTemperature(unittest.TestCase):
    def test_zero_temperature_greedy_single_candidate(self):
        res = process_logits([1.0, 4.0, 4.0], temperature=0.0)
        self.assertEqual(len(res["candidates"]), 1)
        self.assertEqual(res["candidates"][0]["token_id"], 1)  # tie -> lowest id
        self.assertEqual(res["candidates"][0]["prob"], 1.0)
        self.assertEqual(res["entropy"], 0.0)

    def test_zero_temperature_applies_penalties_first(self):
        res = process_logits([3.0, 2.0], generated_ids=[0], presence_penalty=2.0,
                             temperature=0.0)
        # token 0 penalized to 1.0, so greedy picks token 1
        self.assertEqual(res["candidates"][0]["token_id"], 1)

    def test_temperature_scales_logits(self):
        res = process_logits([2.0, 0.0], temperature=2.0)
        probs = {c["token_id"]: c["prob"] for c in res["candidates"]}
        expected = _softmax([1.0, 0.0])
        self.assertAlmostEqual(probs[0], expected[0], places=6)
        self.assertAlmostEqual(probs[1], expected[1], places=6)


class TestTruncation(unittest.TestCase):
    def test_top_k_respects_min_tokens_to_keep(self):
        res = process_logits([3.0, 2.0, 1.0], top_k=1, min_tokens_to_keep=2)
        self.assertEqual([c["token_id"] for c in res["candidates"]], [0, 1])

    def test_top_p_includes_first_crossing_token(self):
        # softmax([2,1,0]) ~ [0.6652, 0.2447, 0.0900]; top_p=0.8 must keep the
        # second token because it is the one that first pushes cum >= top_p.
        res = process_logits([2.0, 1.0, 0.0], top_p=0.8)
        self.assertEqual([c["token_id"] for c in res["candidates"]], [0, 1])

    def test_top_p_boundary_exact(self):
        res = process_logits([0.0, 0.0], top_p=0.5)
        # first token alone reaches cum == top_p -> keep exactly one
        self.assertEqual([c["token_id"] for c in res["candidates"]], [0])

    def test_top_p_respects_min_tokens_to_keep(self):
        res = process_logits([10.0, 0.0, -1.0], top_p=0.5, min_tokens_to_keep=2)
        self.assertEqual([c["token_id"] for c in res["candidates"]], [0, 1])

    def test_min_p_relative_to_peak(self):
        # probs ~ [0.7214, 0.2655, 0.0132]; min_p=0.5 -> threshold 0.3607
        # keeps only token 0 (absolute-threshold bug would keep 0 and 1).
        res = process_logits([0.0, -1.0, -4.0], min_p=0.5)
        self.assertEqual([c["token_id"] for c in res["candidates"]], [0])
        res2 = process_logits([0.0, -1.0, -4.0], min_p=0.3)
        self.assertEqual([c["token_id"] for c in res2["candidates"]], [0, 1])

    def test_min_p_respects_min_tokens_to_keep(self):
        res = process_logits([0.0, -1.0, -4.0], min_p=0.9, min_tokens_to_keep=2)
        self.assertEqual([c["token_id"] for c in res["candidates"]], [0, 1])

    def test_probs_renormalized_and_entropy(self):
        res = process_logits([1.0, 1.0], top_k=2)
        for c in res["candidates"]:
            self.assertAlmostEqual(c["prob"], 0.5, places=6)
        self.assertAlmostEqual(res["entropy"], math.log(2), places=6)


class TestMirostatV2(unittest.TestCase):
    LOGITS = [4.0, 2.5, 1.0, -3.0]

    def test_truncation_and_mu_update(self):
        res = mirostat_v2(self.LOGITS, tau=1.5, eta=0.1, chosen_token_id=1)
        self.assertTrue(res["ok"])
        self.assertIsNone(res["error_code"])
        self.assertEqual(res["mu_before"], 3.0)  # default mu = 2 * tau
        self.assertEqual([c["token_id"] for c in res["candidates"]], [0, 1])
        p = _softmax(self.LOGITS)
        total = p[0] + p[1]
        p1 = p[1] / total
        self.assertAlmostEqual(res["candidates"][1]["prob"], round(p1, 6), places=6)
        observed = -math.log2(p1)
        self.assertAlmostEqual(res["observed_surprisal"], round(observed, 6), places=6)
        self.assertAlmostEqual(
            res["mu_after"], round(3.0 - 0.1 * (observed - 1.5), 6), places=6
        )

    def test_explicit_mu_and_token_pruned(self):
        res = mirostat_v2(self.LOGITS, tau=1.5, eta=0.1, chosen_token_id=2)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "TOKEN_PRUNED")
        self.assertIsNone(res["mu_after"])
        self.assertIsNone(res["observed_surprisal"])

    def test_no_chosen_token_leaves_mu_unchanged(self):
        res = mirostat_v2(self.LOGITS, tau=1.5, eta=0.1)
        self.assertTrue(res["ok"])
        self.assertIsNone(res["mu_after"])
        self.assertIsNone(res["observed_surprisal"])
        self.assertEqual([c["token_id"] for c in res["candidates"]], [0, 1])

    def test_keeps_at_least_one_token(self):
        res = mirostat_v2([0.0, 5.0], tau=1.5, eta=0.1, mu=0.0, chosen_token_id=1)
        # mu=0 prunes everything by surprisal, but top token must survive
        self.assertTrue(res["ok"])
        self.assertEqual([c["token_id"] for c in res["candidates"]], [1])
        self.assertEqual(res["candidates"][0]["prob"], 1.0)
        self.assertEqual(res["observed_surprisal"], 0.0)
        self.assertEqual(res["mu_after"], round(0.0 - 0.1 * (0.0 - 1.5), 6))


class TestStrictFixture(unittest.TestCase):
    def test_strict_fixture_end_to_end(self):
        proc = subprocess.run(
            [sys.executable, "-B", "logitsamp_check.py", "fixtures/strict_logitsamp.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        self.assertEqual(len(rep["results"]), 3)

        # op 1: full pipeline with penalties + top_p + min_p + min_tokens_to_keep
        r1 = rep["results"][0]
        self.assertEqual([c["token_id"] for c in r1["candidates"]], [2, 1])
        probs = {c["token_id"]: c["prob"] for c in r1["candidates"]}
        expected = _softmax([3.125, 1.25])
        self.assertAlmostEqual(probs[2], round(expected[0], 6), places=6)
        self.assertAlmostEqual(probs[1], round(expected[1], 6), places=6)
        ent = -sum(p * math.log(p) for p in expected)
        self.assertAlmostEqual(r1["entropy"], round(ent, 6), places=6)

        # op 2: temperature 0.0 -> greedy degenerate
        r2 = rep["results"][1]
        self.assertEqual(len(r2["candidates"]), 1)
        self.assertEqual(r2["candidates"][0]["token_id"], 1)
        self.assertEqual(r2["candidates"][0]["prob"], 1.0)
        self.assertEqual(r2["entropy"], 0.0)

        # op 3: mirostat v2
        r3 = rep["results"][2]
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["mu_before"], 3.0)
        self.assertEqual([c["token_id"] for c in r3["candidates"]], [0, 1])
        self.assertIsNotNone(r3["mu_after"])
        self.assertIsNotNone(r3["observed_surprisal"])

    def test_invalid_payload_exit_1(self):
        bad = ROOT / "tests" / "_tmp_invalid.json"
        try:
            bad.write_text(json.dumps({"name": "x", "operations": [{"op": "nope"}]}))
            proc = subprocess.run(
                [sys.executable, "-B", "logitsamp_check.py", str(bad)],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 1)
            rep = json.loads(proc.stdout)[0]
            self.assertFalse(rep["valid"])
            self.assertIsNotNone(rep["error"])
        finally:
            bad.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
