import math
import unittest

from specdecode import simulate_speculative
from specdecode.decoder import (
    _apply_truncation,
    _build_distribution,
    _residual_distribution,
    _sample_inverse_cdf,
    _stable_softmax,
)


def _cfg(**overrides):
    base = {
        "vocab_size": 3,
        "temperature": 1.0,
        "top_k": None,
        "top_p": None,
        "eos_token_id": None,
        "max_new_tokens": 10,
        "init_k": 2,
        "min_k": 1,
        "max_k": 4,
        "grow_step": 1,
        "shrink_step": 1,
        "low_threshold": 0.5,
        "ema_alpha": 0.5,
    }
    base.update(overrides)
    return base


class TestSoftmaxStability(unittest.TestCase):
    def test_large_logits_do_not_overflow(self):
        probs = _stable_softmax([1000.0, 1000.0, 1003.0], 1.0)
        self.assertAlmostEqual(sum(probs), 1.0)
        self.assertGreater(probs[2], 0.9)

    def test_extreme_logits_still_normalise(self):
        probs = _stable_softmax([1e6, -1e6, 0.0], 1.0)
        self.assertAlmostEqual(sum(probs), 1.0)
        self.assertEqual(probs[0], 1.0)

    def test_temperature_zero_is_greedy_one_hot(self):
        probs = _build_distribution([0.0, 5.0, 5.0], 0.0, None, None)
        self.assertEqual(probs, [0.0, 1.0, 0.0])  # tie -> smallest id

    def test_greedy_picks_smallest_id_on_tie(self):
        probs = _build_distribution([2.0, 2.0, 1.0], 0.0, None, None)
        self.assertEqual(probs, [1.0, 0.0, 0.0])


class TestTruncation(unittest.TestCase):
    def test_top_k_keeps_and_renormalises(self):
        probs = _apply_truncation(_stable_softmax([0.0, 1.0, 2.0], 1.0), 2, None)
        self.assertEqual(probs[0], 0.0)
        self.assertAlmostEqual(sum(probs), 1.0)
        self.assertGreater(probs[2], probs[1])

    def test_top_p_keeps_nucleus_and_renormalises(self):
        probs = _apply_truncation(_stable_softmax([0.0, 1.0, 2.0], 1.0), None, 0.8)
        self.assertAlmostEqual(sum(probs), 1.0)
        self.assertEqual(probs[0], 0.0)

    def test_top_k_and_top_p_combine(self):
        probs = _apply_truncation(_stable_softmax([0.0, 0.0, 3.0], 1.0), 2, 0.5)
        self.assertEqual(probs[0], 0.0)
        self.assertEqual(probs[1], 0.0)
        self.assertAlmostEqual(probs[2], 1.0)


class TestResidualAndSampling(unittest.TestCase):
    def test_residual_is_normalised_max_zero(self):
        p = [0.5, 0.3, 0.2]
        q = [0.1, 0.6, 0.3]
        residual = _residual_distribution(p, q)
        # max(0, p - q) = [0.4, 0.0, 0.0] -> norm
        self.assertEqual(residual, [1.0, 0.0, 0.0])

    def test_residual_falls_back_to_target_when_empty(self):
        p = [0.2, 0.8]
        residual = _residual_distribution(p, list(p))
        self.assertAlmostEqual(sum(residual), 1.0)
        self.assertGreater(residual[1], residual[0])

    def test_inverse_cdf_is_strict_greater(self):
        self.assertEqual(_sample_inverse_cdf([0.5, 0.5], 0.0), 0)
        self.assertEqual(_sample_inverse_cdf([0.5, 0.5], 0.5), 1)
        self.assertEqual(_sample_inverse_cdf([0.5, 0.5], 0.999), 1)
        self.assertEqual(_sample_inverse_cdf([0.0, 1.0], 0.0), 1)


class TestGreedyVerification(unittest.TestCase):
    def test_greedy_accepts_when_draft_matches_target_argmax(self):
        cfg = _cfg(temperature=0.0, eos_token_id=None, max_new_tokens=10)
        steps = [{
            "draft_tokens": [1],
            "draft_logits": [[0.0, 5.0, 0.0]],
            "target_logits": [[0.0, 5.0, 0.0], [0.0, 5.0, 0.0]],
            "u_accept": [0.99],   # greedy: matching argmax always accepted
            "u_sample": 0.99,
        }]
        res = simulate_speculative(cfg, steps)
        self.assertEqual(res["emitted_tokens"], [1, 1])  # accepted + bonus argmax
        self.assertEqual(res["steps"][0]["accepted_draft"], 1)
        self.assertTrue(res["steps"][0]["bonus_emitted"])

    def test_greedy_rejects_mismatched_draft_and_corrects_to_argmax(self):
        cfg = _cfg(temperature=0.0, eos_token_id=None, max_new_tokens=10)
        steps = [{
            "draft_tokens": [1],           # draft argmax = 1
            "draft_logits": [[0.0, 5.0, 0.0]],
            "target_logits": [[0.0, 0.0, 5.0], [0.0, 0.0, 5.0]],  # target argmax = 2
            "u_accept": [0.0],
            "u_sample": 0.5,
        }]
        res = simulate_speculative(cfg, steps)
        # q(token1)=1, p(token1)=0 -> reject; residual gives target argmax 2.
        self.assertEqual(res["emitted_tokens"], [2])
        self.assertEqual(res["steps"][0]["accepted_draft"], 0)
        self.assertEqual(res["steps"][0]["kv_rollback"], 1)


class TestSpecDecodeBasic(unittest.TestCase):
    def test_all_accepted_with_bonus(self):
        cfg = _cfg(eos_token_id=0)
        steps = [{
            "draft_tokens": [1, 2],
            "draft_logits": [[0.0, 2.0, 0.0], [0.0, 0.0, 2.0]],
            "target_logits": [[0.0, 2.0, 0.0], [0.0, 0.0, 2.0], [0.0, 5.0, 0.0]],
            "u_accept": [0.1, 0.1],
            "u_sample": 0.5,
        }]
        res = simulate_speculative(cfg, steps)
        self.assertEqual(res["emitted_tokens"], [1, 2, 1])
        self.assertEqual(res["total_accepted_draft"], 2)
        self.assertTrue(res["steps"][0]["bonus_emitted"])
        self.assertEqual(res["steps"][0]["next_k"], 3)  # grew on full accept

    def test_zero_rollback_on_full_accept(self):
        cfg = _cfg(vocab_size=2, eos_token_id=None, max_new_tokens=5, init_k=1,
                   min_k=1, max_k=3)
        steps = [{
            "draft_tokens": [1],
            "draft_logits": [[0.0, 3.0]],
            "target_logits": [[0.0, 3.0], [0.0, 3.0]],
            "u_accept": [0.0],
            "u_sample": 0.5,
        }]
        res = simulate_speculative(cfg, steps)
        self.assertEqual(res["total_kv_rollback"], 0)


class TestRejectionAndRollback(unittest.TestCase):
    def test_rejection_samples_residual_not_target(self):
        # q concentrates on token 1, p on token 2 -> residual is token 2.
        cfg = _cfg(max_new_tokens=10)
        steps = [{
            "draft_tokens": [1],
            "draft_logits": [[0.0, 5.0, 0.0]],
            "target_logits": [[0.0, 0.0, 5.0], [0.0, 0.0, 5.0]],
            "u_accept": [0.99],       # ratio ~ e^-5 < 0.99 -> reject
            "u_sample": 0.0,
        }]
        res = simulate_speculative(cfg, steps)
        # Residual sample must land on token 2 (target's support), never token 1.
        self.assertEqual(res["emitted_tokens"], [2])
        self.assertEqual(res["steps"][0]["kv_rollback"], 1)
        self.assertFalse(res["steps"][0]["bonus_emitted"])

    def test_zero_probability_draft_token_is_rejected(self):
        # top_k=1 makes q one-hot on token 1; drafting token 2 has q == 0.
        cfg = _cfg(top_k=1)
        steps = [{
            "draft_tokens": [2],
            "draft_logits": [[0.0, 5.0, 0.0]],
            "target_logits": [[0.0, 0.0, 5.0], [0.0, 0.0, 5.0]],
            "u_accept": [0.0],
            "u_sample": 0.5,
        }]
        res = simulate_speculative(cfg, steps)
        # q(tok)==0 -> ratio 0 -> never accepted; residual samples token 2.
        self.assertEqual(res["steps"][0]["accepted_draft"], 0)
        self.assertEqual(res["emitted_tokens"], [2])


class TestEosAndBudget(unittest.TestCase):
    def test_eos_stops_session_and_skips_remaining_steps(self):
        cfg = _cfg(eos_token_id=1, max_new_tokens=10)
        steps = [
            {
                "draft_tokens": [1],
                "draft_logits": [[0.0, 5.0, 0.0]],
                "target_logits": [[0.0, 5.0, 0.0], [0.0, 0.0, 5.0]],
                "u_accept": [0.0],
                "u_sample": 0.5,
            },
            {
                "draft_tokens": [2],
                "draft_logits": [[0.0, 0.0, 5.0]],
                "target_logits": [[0.0, 0.0, 5.0], [0.0, 0.0, 5.0]],
                "u_accept": [0.0],
                "u_sample": 0.5,
            },
        ]
        res = simulate_speculative(cfg, steps)
        self.assertEqual(res["stopped_reason"], "EOS")
        self.assertEqual(res["emitted_tokens"], [1])
        self.assertTrue(res["steps"][0]["hit_eos"])
        self.assertEqual(len(res["steps"]), 1)  # second step never executed

    def test_budget_suppresses_bonus_token(self):
        cfg = _cfg(eos_token_id=None, max_new_tokens=2, init_k=2)
        steps = [{
            "draft_tokens": [1, 2],
            "draft_logits": [[0.0, 5.0, 0.0], [0.0, 0.0, 5.0]],
            "target_logits": [[0.0, 5.0, 0.0], [0.0, 0.0, 5.0], [5.0, 0.0, 0.0]],
            "u_accept": [0.0, 0.0],
            "u_sample": 0.5,
        }]
        res = simulate_speculative(cfg, steps)
        self.assertEqual(res["stopped_reason"], "MAX_TOKENS")
        self.assertEqual(res["emitted_tokens"], [1, 2])
        self.assertFalse(res["steps"][0]["bonus_emitted"])

    def test_steps_exhausted_when_budget_and_eos_unhit(self):
        cfg = _cfg(eos_token_id=None, max_new_tokens=100)
        steps = [{
            "draft_tokens": [1],
            "draft_logits": [[0.0, 2.0, 0.0]],
            "target_logits": [[0.0, 2.0, 0.0], [0.0, 2.0, 0.0]],
            "u_accept": [0.0],
            "u_sample": 0.5,
        }]
        res = simulate_speculative(cfg, steps)
        self.assertEqual(res["stopped_reason"], "STEPS_EXHAUSTED")

    def test_effective_k_tracks_truncated_verification(self):
        # K = 2 drafted, but the first accepted token is EOS -> only 1 verified.
        cfg = _cfg(eos_token_id=1, max_new_tokens=10, init_k=2)
        steps = [{
            "draft_tokens": [1, 2],
            "draft_logits": [[0.0, 5.0, 0.0], [0.0, 0.0, 5.0]],
            "target_logits": [[0.0, 5.0, 0.0], [0.0, 0.0, 5.0], [0.0, 0.0, 5.0]],
            "u_accept": [0.0, 0.0],
            "u_sample": 0.5,
        }]
        res = simulate_speculative(cfg, steps)
        step = res["steps"][0]
        self.assertEqual(step["effective_k"], 1)       # only EOS token verified
        self.assertEqual(step["accepted_draft"], 1)
        # All 2 submitted slots accounted for: 1 retained, 1 rolled back.
        self.assertEqual(step["kv_rollback"], 1)
        self.assertEqual(step["step_acceptance_rate"], 1.0)


class TestAdaptiveWindowAndEma(unittest.TestCase):
    def _step(self, accept_ok):
        if accept_ok:
            draft = [0.0, 2.0, 0.0]
            target = [0.0, 2.0, 0.0]
            u = 0.0
        else:  # draft favours token 1, target favours token 2 -> ratio < 1
            draft = [0.0, 5.0, 0.0]
            target = [0.0, 0.0, 5.0]
            u = 0.99
        return {
            "draft_tokens": [1],
            "draft_logits": [draft],
            "target_logits": [target, [0.0, 0.0, 2.0]],
            "u_accept": [u],
            "u_sample": 0.5,
        }

    def test_grow_on_full_accept_respects_max_k(self):
        cfg = _cfg(init_k=3, max_k=4, grow_step=2)
        res = simulate_speculative(cfg, [self._step(True)])
        self.assertEqual(res["steps"][0]["next_k"], 4)  # clamped to max_k

    def test_shrink_on_low_acceptance_respects_min_k(self):
        cfg = _cfg(init_k=2, min_k=1, shrink_step=2, low_threshold=0.6)
        res = simulate_speculative(cfg, [self._step(False)])
        self.assertEqual(res["steps"][0]["next_k"], 1)  # clamped to min_k

    def test_ema_first_then_smoothed(self):
        cfg = _cfg(init_k=2, low_threshold=0.5, ema_alpha=0.5)
        steps = [self._step(True), self._step(False)]
        res = simulate_speculative(cfg, steps)
        self.assertEqual(res["steps"][0]["step_acceptance_rate"], 1.0)
        # step1 reject -> rate 0; ema = 0.5*0 + 0.5*1 = 0.5
        self.assertAlmostEqual(res["final_ema_acceptance"], 0.5)


if __name__ == "__main__":
    unittest.main()

