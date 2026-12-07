import unittest
from loraquant import run_scenario


class BasicLoraQuantTests(unittest.TestCase):
    def test_exact_int4_sym_single_group(self):
        res = run_scenario([{
            "op": "quantize",
            "weight": [[-0.7, 0.0, 0.7], [0.3, -0.3, 0.7]],
            "scheme": "int4_sym",
            "group_size": 6,
        }])[0]
        self.assertTrue(res["ok"])
        self.assertEqual(res["num_groups"], 1)
        self.assertEqual(res["mse"], 0.0)
        self.assertIsNone(res["snr_db"])

    def test_zero_weight_safe(self):
        res = run_scenario([{
            "op": "quantize",
            "weight": [[0.0, 0.0]],
            "scheme": "int4_sym",
            "group_size": 2,
        }])[0]
        self.assertEqual(res["dequantized"], [[0.0, 0.0]])
        self.assertIsNone(res["snr_db"])


if __name__ == "__main__":
    unittest.main()
