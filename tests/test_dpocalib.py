import unittest
from dpocalib import evaluate_batch


class BasicDPOTests(unittest.TestCase):
    def test_basic_dpo_positive_margin(self):
        samples = [{
            "sample_id": "s1",
            "chosen": {"policy_logps": [-0.5, -0.5], "ref_logps": [-1.0, -1.0], "mask": [1, 1]},
            "rejected": {"policy_logps": [-1.5, -1.5], "ref_logps": [-1.0, -1.0], "mask": [1, 1]},
        }]
        res = evaluate_batch("dpo", 0.5, samples)
        self.assertTrue(res["ok"])
        self.assertEqual(res["reward_accuracy"], 1.0)
        self.assertGreater(res["mean_margin"], 0.0)

    def test_zero_margin_gives_ln2(self):
        samples = [{
            "sample_id": "s0",
            "chosen": {"policy_logps": [-1.0], "ref_logps": [-1.0], "mask": [1]},
            "rejected": {"policy_logps": [-1.0], "ref_logps": [-1.0], "mask": [1]},
        }]
        res = evaluate_batch("dpo", 0.1, samples)
        self.assertAlmostEqual(res["mean_loss"], 0.693147, places=5)


if __name__ == "__main__":
    unittest.main()
