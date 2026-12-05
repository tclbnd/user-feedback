import unittest

from specdecode import simulate_speculative


class TestSpecDecodeBasic(unittest.TestCase):
    def test_all_accepted_with_bonus(self):
        cfg = {
            "vocab_size": 3,
            "temperature": 1.0,
            "top_k": None,
            "top_p": None,
            "eos_token_id": 0,
            "max_new_tokens": 10,
            "init_k": 2,
            "min_k": 1,
            "max_k": 4,
            "grow_step": 1,
            "shrink_step": 1,
            "low_threshold": 0.5,
            "ema_alpha": 0.5,
        }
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

    def test_zero_rollback_on_full_accept(self):
        cfg = {
            "vocab_size": 2,
            "temperature": 1.0,
            "top_k": None,
            "top_p": None,
            "eos_token_id": None,
            "max_new_tokens": 5,
            "init_k": 1,
            "min_k": 1,
            "max_k": 3,
            "grow_step": 1,
            "shrink_step": 1,
            "low_threshold": 0.5,
            "ema_alpha": 0.5,
        }
        steps = [{
            "draft_tokens": [1],
            "draft_logits": [[0.0, 3.0]],
            "target_logits": [[0.0, 3.0], [0.0, 3.0]],
            "u_accept": [0.0],
            "u_sample": 0.5,
        }]
        res = simulate_speculative(cfg, steps)
        self.assertEqual(res["total_kv_rollback"], 0)


if __name__ == "__main__":
    unittest.main()
