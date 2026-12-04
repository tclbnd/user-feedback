import unittest

from beamsearch import beam_decode


class TestBeamSearchBasic(unittest.TestCase):
    def test_basic_beam_finish(self):
        cfg = {
            "vocab_size": 4, "bos_token_id": 0, "eos_token_id": 1,
            "num_beams": 2, "max_new_tokens": 3, "min_new_tokens": 0,
            "length_penalty": 0.0, "no_repeat_ngram_size": 0,
            "early_stopping": True, "num_return_sequences": 2,
            "num_beam_groups": 1, "diversity_penalty": 0.0,
        }
        pl = {"0": [-5.0, -5.0, 3.0, 2.0], "0,2": [-5.0, 4.0, 0.0, 0.0], "0,3": [-5.0, 4.0, 0.0, 0.0]}
        res = beam_decode(cfg, pl, [-5.0, 3.0, 0.0, 0.0])
        self.assertEqual(len(res["sequences"]), 2)
        self.assertEqual(res["sequences"][0]["tokens"], [0, 2, 1])

    def test_early_stopped_flag(self):
        cfg = {
            "vocab_size": 3, "bos_token_id": 0, "eos_token_id": 1,
            "num_beams": 1, "max_new_tokens": 5, "min_new_tokens": 0,
            "length_penalty": 0.0, "no_repeat_ngram_size": 0,
            "early_stopping": True, "num_return_sequences": 1,
            "num_beam_groups": 1, "diversity_penalty": 0.0,
        }
        res = beam_decode(cfg, {"0": [-5.0, 5.0, 0.0]}, [-5.0, 5.0, 0.0])
        self.assertTrue(res["early_stopped"])
        self.assertEqual(res["steps_executed"], 1)


if __name__ == "__main__":
    unittest.main()
