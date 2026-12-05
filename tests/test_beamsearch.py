import json
import math
import os
import sys
import tempfile
import unittest

from beamsearch import beam_decode, run_operations
from beamsearch.search import (
    _banned_ngram_tokens,
    _length_penalty,
    log_softmax,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def base_config(**overrides):
    cfg = {
        "vocab_size": 4,
        "bos_token_id": 0,
        "eos_token_id": 1,
        "num_beams": 2,
        "max_new_tokens": 4,
        "min_new_tokens": 0,
        "length_penalty": 1.0,
        "no_repeat_ngram_size": 0,
        "early_stopping": True,
        "num_return_sequences": 2,
        "num_beam_groups": 1,
        "diversity_penalty": 0.0,
    }
    cfg.update(overrides)
    return cfg


class TestLogSoftmax(unittest.TestCase):
    def test_large_logits_no_overflow(self):
        out = log_softmax([1000.0, 1005.0, 1003.0, 1001.0])
        self.assertTrue(all(math.isfinite(x) for x in out))
        self.assertEqual([round(x, 6) for x in out],
                         [-5.148755, -0.148755, -2.148755, -4.148755])

    def test_extreme_negative_logits_no_nan(self):
        out = log_softmax([-1e308, -1e308, -1e308 + 1.0])
        self.assertTrue(all(math.isfinite(x) for x in out))
        self.assertAlmostEqual(out[0], out[1])

    def test_probabilities_normalise_to_one(self):
        out = log_softmax([1.0, -2.0, 3.0, 0.5])
        self.assertAlmostEqual(sum(math.exp(x) for x in out), 1.0, places=12)

    def test_uniform_logits(self):
        out = log_softmax([2.5, 2.5, 2.5])
        self.assertTrue(all(abs(x + math.log(3)) < 1e-12 for x in out))

    def test_known_relative_difference(self):
        out = log_softmax([1.0, 2.0])
        self.assertAlmostEqual(out[1] - out[0], 1.0, places=12)


class TestNgramBlocking(unittest.TestCase):
    def test_banned_ngram_helper_bigrams(self):
        self.assertEqual(_banned_ngram_tokens([0, 2, 3, 2], 2), {3})
        self.assertEqual(_banned_ngram_tokens([0, 2], 2), set())
        self.assertEqual(_banned_ngram_tokens([0], 2), set())

    def test_banned_ngram_helper_includes_bos(self):
        # bigram (0, 2) already occurred: appending 2 after suffix (0,)
        # would repeat it.
        self.assertEqual(_banned_ngram_tokens([0, 2, 0], 2), {2})

    def test_banned_ngram_helper_trigrams(self):
        self.assertEqual(_banned_ngram_tokens([0, 1, 2, 0, 1], 3), {2})
        self.assertEqual(_banned_ngram_tokens([0, 1], 3), set())

    def test_decode_never_emits_repeated_bigram(self):
        cfg = base_config(vocab_size=3, num_beams=1, max_new_tokens=3,
                          num_return_sequences=1, no_repeat_ngram_size=2)
        res = beam_decode(cfg, {"0": [-50.0, -50.0, 0.0]},
                          [-50.0, -50.0, 0.0])
        for seq in (s["tokens"] for s in res["sequences"]):
            bigrams = list(zip(seq, seq[1:]))
            self.assertEqual(len(bigrams), len(set(bigrams)))

    def test_full_block_stall_is_safe(self):
        # vocab of two tokens, bigram blocking + long min length: after the
        # alternating prefix every legal continuation (incl. EOS) is blocked.
        cfg = base_config(vocab_size=2, eos_token_id=0, num_beams=1,
                          max_new_tokens=4, min_new_tokens=4,
                          no_repeat_ngram_size=2, num_return_sequences=1)
        res = beam_decode(cfg, {"0": [5.0, 10.0], "0,1": [5.0, 10.0]},
                          [5.0, 10.0])
        self.assertEqual(res["steps_executed"], 3)
        self.assertFalse(res["early_stopped"])
        self.assertEqual(res["sequences"], [])


class TestMinNewTokens(unittest.TestCase):
    def test_eos_blocked_until_min_length(self):
        cfg = base_config(vocab_size=3, num_beams=1, max_new_tokens=3,
                          min_new_tokens=2, num_return_sequences=1)
        res = beam_decode(cfg, {}, [-50.0, 5.0, 0.0])
        # EOS would win immediately but is forbidden on step 1.
        self.assertEqual(res["sequences"][0]["tokens"], [0, 2, 1])
        self.assertTrue(res["sequences"][0]["finished"])

    def test_eos_allowed_exactly_at_min_length_boundary(self):
        # min == max: the min_new-th generated token may itself be EOS.
        cfg = base_config(vocab_size=3, num_beams=1, max_new_tokens=3,
                          min_new_tokens=3, num_return_sequences=1)
        res = beam_decode(cfg, {}, [0.0, 2.0, 0.0])
        self.assertEqual(res["steps_executed"], 3)
        self.assertTrue(res["early_stopped"])
        self.assertEqual(res["sequences"][0]["tokens"], [0, 0, 0, 1])


class TestFinishedPoolSeparation(unittest.TestCase):
    def test_finished_hypothesis_keeps_active_slot_expanding(self):
        cfg = base_config(vocab_size=3, max_new_tokens=4,
                          early_stopping=False)
        res = beam_decode(cfg, {"0": [-50.0, 5.0, 0.0]},
                          [-50.0, -50.0, 0.0])
        finished = [s for s in res["sequences"] if s["finished"]]
        active = [s for s in res["sequences"] if not s["finished"]]
        self.assertTrue(any(s["tokens"] == [0, 1] for s in finished))
        self.assertTrue(any(s["tokens"] == [0, 2, 2, 2, 2] for s in active))
        self.assertEqual(res["steps_executed"], 4)
        self.assertFalse(res["early_stopped"])

    def test_active_never_carries_eos_internally(self):
        cfg = base_config(vocab_size=3, early_stopping=True)
        res = beam_decode(cfg, {"0": [-50.0, -50.0, 0.0]},
                          [-50.0, -50.0, 0.0])
        # EOS unreachable: the decoder runs the full budget and reports
        # unfinished active beams with no EOS token inside.
        self.assertEqual(res["steps_executed"], 4)
        self.assertFalse(res["early_stopped"])
        for s in res["sequences"]:
            self.assertFalse(s["finished"])
            self.assertNotIn(1, s["tokens"])

    def test_early_stopping_requires_full_pool(self):
        cfg = base_config(vocab_size=3, early_stopping=True)
        res = beam_decode(cfg, {"0": [-50.0, -50.0, 0.0]},
                          [-50.0, -50.0, 0.0])
        # Pool can never fill (no EOS reachable): must not stop early.
        self.assertFalse(res["early_stopped"])
        self.assertEqual(res["steps_executed"], 4)


class TestLengthPenalty(unittest.TestCase):
    def test_wu_penalty_formula(self):
        self.assertAlmostEqual(_length_penalty(0, 1.0), (5.0 / 6.0))
        self.assertEqual(_length_penalty(1, 0.0), 1.0)
        self.assertAlmostEqual(_length_penalty(2, 1.2),
                               ((7.0 / 6.0) ** 1.2))

    def test_alpha_zero_is_pure_log_probability(self):
        cfg = base_config(length_penalty=0.0, early_stopping=False)
        res = beam_decode(cfg, {"0": [-5.0, -5.0, 3.0, 2.0]},
                          [-5.0, 3.0, 0.0, 0.0])
        for s in res["sequences"]:
            self.assertEqual(s["score"], s["raw_log_prob"])

    def test_penalty_reranks_short_vs_long(self):
        prefix = {
            "0": [-50.0, 0.1, 0.0, -50.0],
            "0,2": [-50.0, -50.0, 0.0, -50.0],
            "0,2,2": [-50.0, -50.0, 0.0, -50.0],
            "0,2,2,2": [-50.0, -50.0, 0.0, -50.0],
        }
        cfg = base_config(vocab_size=3, max_new_tokens=4,
                          early_stopping=False, length_penalty=1.0)
        raw_order = beam_decode(
            base_config(vocab_size=3, max_new_tokens=4,
                        early_stopping=False, length_penalty=0.0),
            prefix, [-50.0, -50.0, 0.0])
        penalised = beam_decode(cfg, prefix, [-50.0, -50.0, 0.0])
        # Short EOS sequence wins on raw log prob; the long beam wins once
        # the Wu length penalty normalises by generated length.
        self.assertEqual(raw_order["sequences"][0]["tokens"], [0, 1])
        self.assertEqual(penalised["sequences"][0]["tokens"],
                         [0, 2, 2, 2, 2])
        top = penalised["sequences"][0]
        self.assertEqual((top["raw_log_prob"], top["score"]),
                         (-0.744397, -0.496264))

    def test_score_matches_wu_formula_independently(self):
        logits = [-50.0, -50.0, 0.0]  # token 2 dominates, EOS (1) suppressed
        m = max(logits)
        lse = m + math.log(sum(math.exp(x - m) for x in logits))
        step_lp = [x - lse for x in logits]  # independent reference
        cfg = base_config(vocab_size=3, eos_token_id=1, num_beams=1,
                          max_new_tokens=2, num_return_sequences=1,
                          length_penalty=1.5, early_stopping=False)
        res = beam_decode(cfg, {"0": logits, "0,2": logits},
                          [-50.0, -50.0, 0.0])
        tokens = res["sequences"][0]["tokens"]
        self.assertEqual(tokens, [0, 2, 2])
        expected_raw = round(2 * step_lp[2], 6)
        expected_score = round(expected_raw / _length_penalty(2, 1.5), 6)
        self.assertEqual(res["sequences"][0]["raw_log_prob"], expected_raw)
        self.assertEqual(res["sequences"][0]["score"], expected_score)


class TestDiverseBeamSearch(unittest.TestCase):
    def test_groups_select_different_tokens(self):
        cfg = base_config(num_beams=4, max_new_tokens=1,
                          num_return_sequences=4, num_beam_groups=2,
                          diversity_penalty=5.0, early_stopping=False)
        res = beam_decode(cfg, {"0": [-50.0, -50.0, 3.0, 2.0]},
                          [-50.0, -50.0, 3.0, 2.0])
        tokens = [s["tokens"][1] for s in res["sequences"]]
        self.assertEqual(sorted(tokens), [2, 3])

    def test_diversity_penalty_not_baked_into_score(self):
        cfg = base_config(num_beams=2, max_new_tokens=2,
                          num_beam_groups=2, diversity_penalty=3.0)
        res = beam_decode(cfg, {"0": [-5.0, -5.0, 4.0, 3.5]},
                          [-5.0, 5.0, 0.0, 0.0])
        by_tokens = {tuple(s["tokens"]): s for s in res["sequences"]}
        self.assertEqual(by_tokens[(0, 2, 1)]["score"], -0.417995)
        self.assertEqual(by_tokens[(0, 3, 1)]["score"], -0.846567)
        # The second group's choice (token 3) is driven only by the
        # ranking penalty; its reported score remains the pure Wu score.
        self.assertEqual(by_tokens[(0, 3, 1)]["raw_log_prob"], -0.987661)

    def test_zero_diversity_deduplicates_groups(self):
        cfg = base_config(vocab_size=3, num_beams=2, max_new_tokens=2,
                          num_beam_groups=2, diversity_penalty=0.0)
        res = beam_decode(cfg, {"0": [-50.0, 5.0, 0.0]},
                          [-50.0, 5.0, 0.0])
        self.assertEqual(len(res["sequences"]), 1)
        self.assertEqual(res["sequences"][0]["tokens"], [0, 1])

    def test_diverse_groups_finish_distinct_sequences(self):
        cfg = base_config(num_beams=2, max_new_tokens=2,
                          num_beam_groups=2, diversity_penalty=3.0)
        res = beam_decode(cfg, {"0": [-50.0, 4.0, 3.5, 3.0]},
                          [-50.0, 5.0, 0.0, 0.0])
        self.assertTrue(res["early_stopped"])
        self.assertEqual(
            [s["tokens"] for s in res["sequences"]],
            [[0, 1], [0, 3, 1]],
        )


class TestTieBreaking(unittest.TestCase):
    def test_lexicographic_order_on_score_tie(self):
        cfg = base_config(vocab_size=3, eos_token_id=2, max_new_tokens=1)
        res = beam_decode(cfg, {"0": [1.0, 1.0, -50.0]},
                          [1.0, 1.0, -50.0])
        self.assertEqual([s["tokens"] for s in res["sequences"]],
                         [[0, 0], [0, 1]])
        self.assertEqual(res["sequences"][0]["score"],
                         res["sequences"][1]["score"])


class TestEndToEndFixtures(unittest.TestCase):
    def test_basic_beam_finish(self):
        cfg = base_config(vocab_size=4, max_new_tokens=3,
                          length_penalty=0.0)
        pl = {
            "0": [-5.0, -5.0, 3.0, 2.0],
            "0,2": [-5.0, 4.0, 0.0, 0.0],
            "0,3": [-5.0, 4.0, 0.0, 0.0],
        }
        res = beam_decode(cfg, pl, [-5.0, 3.0, 0.0, 0.0])
        self.assertEqual(len(res["sequences"]), 2)
        self.assertEqual(res["steps_executed"], 2)
        self.assertTrue(res["early_stopped"])
        self.assertEqual(
            [(s["tokens"], s["raw_log_prob"]) for s in res["sequences"]],
            [([0, 2, 1], -0.349847), ([0, 3, 1], -1.349847)],
        )

    def test_early_stopped_flag(self):
        cfg = base_config(vocab_size=3, num_beams=1, max_new_tokens=5,
                          length_penalty=0.0, num_return_sequences=1)
        res = beam_decode(cfg, {"0": [-5.0, 5.0, 0.0]},
                          [-5.0, 5.0, 0.0])
        self.assertTrue(res["early_stopped"])
        self.assertEqual(res["steps_executed"], 1)

    def test_strict_fixture_op_one(self):
        cfg = base_config(vocab_size=4, max_new_tokens=4, min_new_tokens=3,
                          length_penalty=1.2, no_repeat_ngram_size=2)
        pl = {
            "0": [1000.0, 1005.0, 1003.0, 1001.0],
            "0,2": [1000.0, 1005.0, 1004.0, 1002.0],
            "0,2,3": [0.0, 5.0, 4.0, 0.0],
        }
        res = beam_decode(cfg, pl, [0.0, 4.0, 1.0, 1.0])
        self.assertEqual(res["steps_executed"], 3)
        self.assertTrue(res["early_stopped"])
        golden = [
            ([0, 2, 2, 1], -3.613952, -2.558915),
            ([0, 2, 3, 1], -5.825574, -4.124889),
        ]
        for seq, (tokens, raw, score) in zip(res["sequences"], golden):
            self.assertEqual(seq["tokens"], tokens)
            self.assertEqual(seq["raw_log_prob"], raw)
            self.assertEqual(seq["score"], score)
            self.assertTrue(seq["finished"])


class TestRunOperationsAndCLI(unittest.TestCase):
    def test_run_operations_batch(self):
        ops = [
            {
                "op": "decode",
                "config": base_config(vocab_size=3, num_beams=1,
                                      num_return_sequences=1),
                "prefix_logits": {"0": [-5.0, 5.0, 0.0]},
                "default_logits": [-5.0, 5.0, 0.0],
            }
        ]
        results = run_operations(ops)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["op"], "decode")
        self.assertIn("sequences", results[0])

    def test_cli_exit_codes(self):
        import beamsearch_check

        self.assertEqual(beamsearch_check.main([]), 2)

        with tempfile.TemporaryDirectory() as tmp:
            good = os.path.join(tmp, "good.json")
            bad = os.path.join(tmp, "bad.json")
            with open(good, "w", encoding="utf-8") as fh:
                json.dump({
                    "name": "ok",
                    "operations": [{
                        "op": "decode",
                        "config": base_config(vocab_size=3, num_beams=1,
                                              num_return_sequences=1),
                        "prefix_logits": {"0": [-5.0, 5.0, 0.0]},
                        "default_logits": [-5.0, 5.0, 0.0],
                    }],
                }, fh)
            with open(bad, "w", encoding="utf-8") as fh:
                json.dump({"name": "bad", "operations": []}, fh)

            self.assertEqual(beamsearch_check.main([good]), 0)
            self.assertEqual(beamsearch_check.main([good, bad]), 1)


if __name__ == "__main__":
    unittest.main()
