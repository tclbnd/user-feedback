import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shapgame import exact_shapley, kernel_shap  # noqa: E402


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-B", "shapgame_check.py", *args],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )


STRICT_COALITIONS = {
    "": 0.0,
    "a": 2.0,
    "b": 2.0,
    "c": 0.0,
    "b,a": 10.0,
    "a,c": 2.0,
    "c,b": 2.0,
    "a,b,c": 10.0,
}
STRICT_SAMPLES = [
    {"mask": [0, 0, 0], "value": 0.0},
    {"mask": [1, 0, 0], "value": 2.0},
    {"mask": [0, 1, 0], "value": 2.0},
    {"mask": [0, 0, 1], "value": 0.0},
    {"mask": [1, 1, 0], "value": 10.0},
    {"mask": [1, 0, 1], "value": 2.0},
    {"mask": [0, 1, 1], "value": 2.0},
    {"mask": [1, 1, 1], "value": 10.0},
]


class TestExactShapley(unittest.TestCase):
    def test_basic_additive_game(self):
        proc = run_cli("fixtures/basic_shapgame.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["shapley_values"], {"a": 2.0, "b": 3.0})
        self.assertEqual(r0["efficiency_residual"], 0.0)
        self.assertEqual(r0["dummy_features"], [])
        self.assertEqual(r0["interactions"], [{"pair": ["a", "b"], "value": 0.0}])

    def test_strict_game_exact_values(self):
        res = exact_shapley(["a", "b", "c"], STRICT_COALITIONS)
        self.assertTrue(res["ok"])
        self.assertEqual(res["shapley_values"], {"a": 5.0, "b": 5.0, "c": 0.0})
        self.assertEqual(res["efficiency_residual"], 0.0)
        self.assertEqual(res["dummy_features"], ["c"])
        self.assertEqual(res["symmetric_pairs"], [["a", "b"]])
        self.assertEqual(
            res["interactions"],
            [
                {"pair": ["a", "b"], "value": 6.0},
                {"pair": ["a", "c"], "value": 0.0},
                {"pair": ["b", "c"], "value": 0.0},
            ],
        )

    def test_efficiency_holds_for_interacting_game(self):
        # A strong XOR interaction: purely additive LOO would violate efficiency.
        coalitions = {"": 0.0, "a": 0.0, "b": 0.0, "a,b": 1.0}
        res = exact_shapley(["a", "b"], coalitions)
        self.assertEqual(res["shapley_values"], {"a": 0.5, "b": 0.5})
        self.assertEqual(res["efficiency_residual"], 0.0)
        self.assertEqual(res["interactions"], [{"pair": ["a", "b"], "value": 1.0}])

    def test_symmetric_features_split_evenly(self):
        coalitions = {"": 0.0, "x": 1.0, "y": 1.0, "x,y": 2.0}
        res = exact_shapley(["x", "y"], coalitions)
        self.assertEqual(res["shapley_values"], {"x": 1.0, "y": 1.0})
        self.assertEqual(res["symmetric_pairs"], [["x", "y"]])
        self.assertEqual(res["dummy_features"], [])

    def test_dummy_feature_receives_zero(self):
        # z never changes any coalition value -> null player, phi(z) == 0.
        coalitions = {
            "": 0.0, "a": 1.0, "z": 0.0, "a,z": 1.0,
        }
        res = exact_shapley(["a", "z"], coalitions)
        self.assertEqual(res["shapley_values"], {"a": 1.0, "z": 0.0})
        self.assertEqual(res["dummy_features"], ["z"])
        self.assertEqual(res["efficiency_residual"], 0.0)

    def test_coalition_order_is_irrelevant(self):
        reordered = {
            "": 0.0, "a": 2.0, "b": 2.0, "c": 0.0,
            "a,b": 10.0, "c,a": 2.0, "b,c": 2.0, "c,a,b": 10.0,
        }
        self.assertEqual(exact_shapley(["a", "b", "c"], reordered),
                         exact_shapley(["a", "b", "c"], STRICT_COALITIONS))

    def test_missing_subset_is_incomplete(self):
        coalitions = dict(STRICT_COALITIONS)
        del coalitions["a,c"]
        res = exact_shapley(["a", "b", "c"], coalitions)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "INCOMPLETE_COALITIONS")
        self.assertIsNone(res["base_value"])
        self.assertEqual(res["shapley_values"], {})

    def test_unknown_feature_is_incomplete(self):
        coalitions = dict(STRICT_COALITIONS)
        coalitions["d"] = 5.0
        res = exact_shapley(["a", "b", "c"], coalitions)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "INCOMPLETE_COALITIONS")

    def test_conflicting_duplicate_key_is_incomplete(self):
        # "a,b" and "b,a" denote the same subset but carry different values.
        coalitions = dict(STRICT_COALITIONS)
        del coalitions["b,a"]
        coalitions["a,b"] = 10.0
        coalitions["b,a"] = 11.0
        res = exact_shapley(["a", "b", "c"], coalitions)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "INCOMPLETE_COALITIONS")


class TestKernelShap(unittest.TestCase):
    def test_recovers_exact_shapley_with_efficiency(self):
        res = kernel_shap(["a", "b", "c"], 0.0, 10.0, STRICT_SAMPLES)
        self.assertTrue(res["ok"])
        self.assertEqual(res["shapley_values"], {"a": 5.0, "b": 5.0, "c": 0.0})
        self.assertEqual(res["efficiency_residual"], 0.0)

    def test_drops_full_and_empty_masks(self):
        res = kernel_shap(["a", "b", "c"], 0.0, 10.0, STRICT_SAMPLES)
        self.assertEqual(res["used_samples"], 6)

    def test_single_feature_exact(self):
        res = kernel_shap(["a"], 1.0, 4.0, [])
        self.assertTrue(res["ok"])
        self.assertEqual(res["shapley_values"], {"a": 3.0})
        self.assertEqual(res["efficiency_residual"], 0.0)

    def test_rank_deficient_when_no_informative_samples(self):
        res = kernel_shap(["a", "b", "c"], 0.0, 10.0, [
            {"mask": [0, 0, 0], "value": 0.0},
            {"mask": [1, 1, 1], "value": 10.0},
        ])
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "RANK_DEFICIENT")

    def test_rank_deficient_when_samples_span_insufficiently(self):
        # Masks [1,1,0] and [0,0,1] plus the sum-to-one row stay rank 2 < m=3:
        # a non-trivial null direction survives both the design and the
        # efficiency constraint, so the solution is not unique.
        res = kernel_shap(["a", "b", "c"], 0.0, 10.0, [
            {"mask": [1, 1, 0], "value": 4.0},
            {"mask": [0, 0, 1], "value": 1.0},
        ])
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "RANK_DEFICIENT")

    def test_invalid_mask_length(self):
        res = kernel_shap(["a", "b", "c"], 0.0, 10.0, [
            {"mask": [1, 0], "value": 2.0},
        ])
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "INVALID_MASK")

    def test_invalid_mask_value(self):
        res = kernel_shap(["a", "b"], 0.0, 1.0, [
            {"mask": [1, 2], "value": 2.0},
            {"mask": [0, 1], "value": 1.0},
        ])
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "INVALID_MASK")


class TestCli(unittest.TestCase):
    def test_no_args_exit_2(self):
        proc = run_cli()
        self.assertEqual(proc.returncode, 2)

    def test_strict_fixture_all_ok(self):
        proc = run_cli("fixtures/basic_shapgame.json", "fixtures/strict_shapgame.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports], ["basic_shapgame", "strict_shapgame"])
        for rep in reports:
            self.assertTrue(rep["valid"])
            for r in rep["results"]:
                self.assertTrue(r["ok"])

    def test_invalid_payload_exit_1(self):
        tmp = ROOT / "tests" / "_invalid_payload.json"
        tmp.write_text(json.dumps({"name": "", "operations": []}), encoding="utf-8")
        try:
            proc = run_cli(str(tmp))
        finally:
            tmp.unlink()
        self.assertEqual(proc.returncode, 1)
        rep = json.loads(proc.stdout)[0]
        self.assertFalse(rep["valid"])
        self.assertEqual(rep["results"], [])


if __name__ == "__main__":
    unittest.main()
