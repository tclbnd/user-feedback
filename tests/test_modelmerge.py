import json
import math
import subprocess
import sys
import unittest
from pathlib import Path

from modelmerge import (
    METHODS,
    SLERP_PARALLEL_EPS,
    _elect_and_merge,
    _slerp_layer,
    _trim,
    check,
    evaluate,
    out,
    run_job,
)

ROOT = Path(__file__).resolve().parents[1]


def run_fixture(name):
    data = json.loads((ROOT / "fixtures" / name).read_text(encoding="utf-8"))
    return evaluate(data)


def job(method, base, models, **extra):
    return {"id": "j", "method": method, "base": base, "models": models, **extra}


def model(name, params, weight=1, **extra):
    return {"name": name, "weight": weight, "params": params, **extra}


class PrototypeTest(unittest.TestCase):
    """Original prototype tests, kept as regression coverage."""

    def test_usage_error(self):
        p = subprocess.run([sys.executable, "-B", "modelmerge_check.py"],
                           cwd=ROOT, capture_output=True)
        self.assertEqual(p.returncode, 2)

    def test_basic_fixture_merges_every_job(self):
        result = run_fixture("basic_modelmerge.json")
        self.assertEqual((result["ok"], result["failed"]), (4, 0))

    def test_weighted_task_vectors(self):
        j = job("linear", {"w": [1, 1]}, [
            model("a", {"w": [2, 1]}, weight=2),
            model("b", {"w": [1, 3]}, weight=1),
        ])
        row = evaluate({"jobs": [j]})["jobs"][0]
        self.assertEqual(row["params"]["w"], [3.0, 3.0])
        self.assertEqual(row["contrib"], {"a": 0.5, "b": 0.5})


class TiesMergingTest(unittest.TestCase):
    def test_trim_keeps_top_k_with_stable_ties(self):
        # k = ceil(0.5 * 4) = 2; equal magnitudes keep the smaller index
        self.assertEqual(_trim([1, -1, 3, 2], 0.5), [0.0, 0.0, 3, 2])
        self.assertEqual(_trim([5, 5, -5, 1], 0.5), [5, 5, 0.0, 0.0])
        # density 1 keeps everything; tiny density always keeps the top one
        self.assertEqual(_trim([1, 2, 3], 1), [1, 2, 3])
        self.assertEqual(_trim([0, 0, 9], 0.01), [0.0, 0.0, 9])

    def test_trim_decimal_exact_product(self):
        # ceil(density*n) must use the exact decimal product: 0.29*10 -> 3
        self.assertEqual(sum(x != 0 for x in _trim(list(range(1, 11)), 0.7)), 7)
        self.assertEqual(sum(x != 0 for x in _trim(list(range(1, 11)), 0.29)), 3)

    def test_sign_election_magnitude_vote_and_disjoint_mean(self):
        # coord0: positives 1+1 vs negative -3 -> negative wins -> -3
        # coord1: +2 vs -2 tie -> dropped; coord2: only +4 and +8 -> mean 6
        vectors = [[1, 2, 4], [1, 0, 8], [-3, -2, 0]]
        self.assertEqual(_elect_and_merge(vectors, [1, 1, 1]),
                         [-3.0, 0.0, 6.0])

    def test_disjoint_mean_uses_weights(self):
        # sign positive, contributor weights 2 and 1: (2*4 + 1*1) / 3
        self.assertEqual(_elect_and_merge([[4], [1], [0]], [2, 1, 1]), [3.0])

    def test_ties_vote_fixture_job(self):
        rows = {r["id"]: r for r in run_fixture("strict_modelmerge.json")["jobs"]}
        row = rows["ties-vote"]
        self.assertEqual(row["params"], {
            "attn": [1.0, -2.0, 1.25, 0.0],
            "mlp": [1.5, -1.0],
        })
        self.assertEqual(row["stats"], {
            "attn": {"kept": 0.5, "conflict": 0.25},
            "mlp": {"kept": 0.5, "conflict": 0.5},
        })
        self.assertEqual(row["contrib"],
                         {"code": 0.195122, "math": 0.365854, "chat": 0.439024})

    def test_ties_trim_fixture_job_with_lambda(self):
        rows = {r["id"]: r for r in run_fixture("strict_modelmerge.json")["jobs"]}
        row = rows["ties-trim"]
        self.assertEqual(row["params"]["w"],
                         [5.0, 4.5, 4.0, 3.5, 3.0, -3.0, -3.5, -4.0, -4.5, -5.0])
        self.assertEqual(row["stats"]["w"], {"kept": 0.7, "conflict": 0.4})
        self.assertEqual(row["contrib"], {"a": 0.666667, "b": 0.333333})

    def test_ties_lambda_scales_increment_only(self):
        # n=4, density=0.5 -> k=2 per model. a trims to +3@0 (the second kept
        # slot is a zero delta); b trims to -4@0 and +2@1. At coord0 the
        # magnitude vote is negative, so a's +3 dissents and merged is
        # [-4, 2, 0, 0]; lambda 0.25 scales only the base-relative increment.
        j = job("ties", {"w": [10, 10, 10, 10]},
                [model("a", {"w": [13, 10, 10, 10]}),
                 model("b", {"w": [6, 12, 10, 10]})],
                density=0.5, **{"lambda": 0.25})
        self.assertEqual(run_job(j)["params"]["w"],
                         [9.0, 10.5, 10.0, 10.0])


class DareTest(unittest.TestCase):
    def test_dare_drop_rescale_and_boundary(self):
        # u >= drop_rate survives (equality kept), rescaled by 1/(1-p)
        j = job("dare_linear", {"w": [0, 0, 0, 0]},
                [model("a", {"w": [4, 4, 4, 4]}, u={"w": [0.5, 0.49, 0.9, 0.0]})],
                drop_rate=0.5)
        row = run_job(j)
        self.assertEqual(row["params"]["w"], [8.0, 0.0, 8.0, 0.0])
        self.assertEqual(row["stats"]["w"]["kept"], 0.5)

    def test_dare_linear_fixture_job(self):
        rows = {r["id"]: r for r in run_fixture("strict_modelmerge.json")["jobs"]}
        row = rows["dare"]
        self.assertEqual(row["params"]["w"], [5.0, 1.0, -2.0, 1.0])
        self.assertEqual(row["stats"]["w"], {"kept": 0.375, "conflict": 0.25})
        self.assertEqual(row["contrib"], {"a": 0.888889, "b": 0.111111})

    def test_dare_ties_fixture_job(self):
        rows = {r["id"]: r for r in run_fixture("strict_modelmerge.json")["jobs"]}
        row = rows["dare-ties"]
        self.assertEqual(row["params"]["w"], [2.0, -2.0, 4.0])
        self.assertEqual(row["stats"]["w"],
                         {"kept": 0.833333, "conflict": 0.666667})
        self.assertEqual(row["contrib"], {"a": 0.421053, "b": 0.578947})

    def test_dare_ties_rejects_dissenting_components(self):
        # coord0 after rescale: a=+2 vs b=-8, magnitude vote negative,
        # so a's component is discarded and merged coord0 is -8
        j = job("dare_ties", {"w": [0, 0]}, [
            model("a", {"w": [1, 0]}, u={"w": [0.9, 0.0]}),
            model("b", {"w": [-4, 3]}, u={"w": [0.9, 0.9]}),
        ], drop_rate=0.5)
        self.assertEqual(run_job(j)["params"]["w"], [-8.0, 6.0])


class SlerpTest(unittest.TestCase):
    def test_orthogonal_slerp_midpoint(self):
        # quarter-circle vectors, t=0.5 -> angle-bisector direction
        vals = _slerp_layer([3.0, 0.0], [0.0, 4.0], 0.5)
        self.assertEqual([out(v) for v in vals], [2.12132, 2.828427])

    def test_parallel_falls_back_to_linear(self):
        # anti-parallel: |cos| = 1 > 0.9995
        vals = _slerp_layer([1.0, 2.0, -1.0], [-2.0, -4.0, 2.0], 0.25)
        self.assertEqual([out(v) for v in vals], [0.25, 0.5, -0.25])

    def test_zero_vector_falls_back_to_linear(self):
        self.assertEqual(_slerp_layer([0.0, 0.0], [2.0, 4.0], 0.5),
                         [1.0, 2.0])
        self.assertEqual(_slerp_layer([2.0, 4.0], [0.0, 0.0], 0.25),
                         [1.5, 3.0])

    def test_endpoints_and_threshold_constant(self):
        b, m = [1.0, 0.0], [0.0, 1.0]
        self.assertEqual([out(v) for v in _slerp_layer(b, m, 0.0)], b)
        self.assertEqual([out(v) for v in _slerp_layer(b, m, 1.0)], m)
        self.assertEqual(SLERP_PARALLEL_EPS, 0.9995)

    def test_slerp_fixture_jobs_have_null_stats_and_contrib(self):
        rows = {r["id"]: r for r in run_fixture("strict_modelmerge.json")["jobs"]}
        ortho = rows["slerp-ortho"]
        self.assertEqual(ortho["params"],
                         {"w": [2.12132, 2.828427], "b": [1.5, 1.5, 0.0]})
        self.assertIsNone(ortho["stats"])
        self.assertIsNone(ortho["contrib"])
        flip = rows["slerp-flip"]
        self.assertEqual(flip["params"]["w"], [0.25, 0.5, -0.25])
        self.assertIsNone(flip["stats"])
        self.assertIsNone(flip["contrib"])


class ErrorCodeTest(unittest.TestCase):
    def test_every_method_is_accepted(self):
        for method in METHODS:
            models = [model("a", {"w": [2.0, 2.0]}, u={"w": [0.5, 0.5]})]
            extra = {}
            if method == "ties":
                extra["density"] = 0.5
            if method in ("dare_linear", "dare_ties"):
                extra["drop_rate"] = 0.5
            if method == "slerp":
                extra["t"] = 0.5
            self.assertIsNone(check(job(method, {"w": [1.0, 1.0]},
                                        models, **extra)), method)

    def test_error_codes(self):
        good = lambda: job("linear", {"w": [0, 0]}, [model("a", {"w": [1, 1]})])
        cases = [
            ("BAD_METHOD", {"id": "x", "method": "frank", "base": {"w": [0]},
                            "models": [model("a", {"w": [1]})]}),
            ("BAD_MODELS", job("linear", {"w": [0]}, [])),
            ("BAD_WEIGHT", job("linear", {"w": [0]},
                               [model("a", {"w": [1]}, weight=0)])),
            ("BAD_WEIGHT", job("linear", {"w": [0]},
                               [model("a", {"w": [1]}, weight=-2)])),
            ("BAD_WEIGHT", job("linear", {"w": [0]},
                               [model("a", {"w": [1]}, weight=float("inf"))])),
            ("BAD_DENSITY", job("ties", {"w": [0]}, [model("a", {"w": [1]})],
                                density=0)),
            ("BAD_DENSITY", job("ties", {"w": [0]}, [model("a", {"w": [1]})],
                                density=1.5)),
            ("BAD_DROP_RATE", job("dare_linear", {"w": [0]},
                                  [model("a", {"w": [1]}, u={"w": [0.5]})],
                                  drop_rate=1)),
            ("BAD_DROP_RATE", job("dare_ties", {"w": [0]},
                                  [model("a", {"w": [1]}, u={"w": [0.5]})],
                                  drop_rate=-0.1)),
            ("BAD_T", job("slerp", {"w": [0]}, [model("a", {"w": [1]})], t=1.1)),
            ("BAD_SHAPE", job("linear", {"w": [0, 0]},
                              [model("a", {"w": [1]})])),
            ("BAD_SHAPE", job("linear", {"w": [0]},
                              [model("a", {"q": [1]})])),
            ("BAD_SHAPE", job("linear", {"w": []},
                              [model("a", {"w": []})])),
            ("BAD_SHAPE", job("dare_linear", {"w": [0]},
                              [model("a", {"w": [1]})], drop_rate=0.5)),
            ("BAD_SHAPE", job("dare_linear", {"w": [0]},
                              [model("a", {"w": [1]}, u={"w": [1.5]})],
                              drop_rate=0.5)),
            ("NON_FINITE", job("linear", {"w": [0, float("nan")]},
                               [model("a", {"w": [1, 1]})])),
            ("NON_FINITE", job("linear", {"w": [0, 0]},
                               [model("a", {"w": [1, float("inf")]})])),
            ("NON_FINITE", {**good(), "lambda": float("nan")}),
        ]
        for expected, j in cases:
            self.assertEqual(check(j), expected, j)

    def test_first_error_wins(self):
        # unknown method outranks every other defect
        self.assertEqual(check({"id": "x", "method": "nope", "models": []}),
                         "BAD_METHOD")
        # BAD_MODELS outranks BAD_WEIGHT
        self.assertEqual(check(job("linear", {"w": [0]}, [])), "BAD_MODELS")
        # BAD_DENSITY is reported before shape problems
        self.assertEqual(check(job("ties", {"w": [0, 0]},
                                  [model("a", {"w": [1]})], density=0)),
                         "BAD_DENSITY")
        # structural shape defect outranks a non-finite value
        self.assertEqual(check(job("linear", {"w": [0, float("nan")]},
                                  [model("a", {"w": [1]})])),
                         "BAD_SHAPE")

    def test_duplicate_or_empty_model_names_are_bad_models(self):
        j = job("linear", {"w": [0]},
                [model("a", {"w": [1]}), model("a", {"w": [2]})])
        self.assertEqual(check(j), "BAD_MODELS")
        self.assertEqual(check(job("linear", {"w": [0]},
                                  [model("", {"w": [1]})])), "BAD_MODELS")

    def test_slerp_requires_exactly_one_model(self):
        j = job("slerp", {"w": [0]},
                [model("a", {"w": [1]}), model("b", {"w": [2]})], t=0.5)
        self.assertEqual(check(j), "BAD_MODELS")


class FixtureAndContractTest(unittest.TestCase):
    def test_strict_fixture_replay_contract(self):
        result = run_fixture("strict_modelmerge.json")
        self.assertEqual(len(result["jobs"]), 9)
        self.assertEqual((result["ok"], result["failed"]), (6, 3))
        by_id = {r["id"]: r for r in result["jobs"]}
        self.assertEqual([r["id"] for r in result["jobs"]],
                         ["ties-vote", "ties-trim", "dare", "dare-ties",
                          "slerp-ortho", "slerp-flip", "no-density",
                          "ragged", "nan"])
        for jid, code in [("no-density", "BAD_DENSITY"),
                          ("ragged", "BAD_SHAPE"),
                          ("nan", "NON_FINITE")]:
            self.assertEqual(by_id[jid], {"id": jid, "error": {"code": code}})
        for jid in ("ties-vote", "ties-trim", "dare", "dare-ties",
                    "slerp-ortho", "slerp-flip"):
            self.assertIn("params", by_id[jid])

    def test_bad_fixture_via_cli(self):
        tmp = ROOT / ".test_tmp"
        tmp.mkdir(exist_ok=True)
        path = tmp / "bad.json"
        try:
            path.write_text("not-valid-json{", encoding="utf-8")
            p = subprocess.run([sys.executable, "-B", "modelmerge_check.py",
                                str(path)], cwd=ROOT, capture_output=True,
                               text=True)
            self.assertEqual(p.returncode, 1)
            self.assertEqual(json.loads(p.stdout),
                             {"error": {"code": "BAD_FIXTURE"}})
        finally:
            path.unlink(missing_ok=True)
            tmp.rmdir()

    def test_illegal_fixture_structure_raises(self):
        j = job("linear", {"w": [0]}, [model("a", {"w": [1]})])
        with self.assertRaises(ValueError):
            evaluate({"jobs": [j, dict(j)]})  # duplicate ids
        with self.assertRaises(ValueError):
            evaluate({"jobs": [{"method": "linear", "models": [], "base": {}}]})
        with self.assertRaises(ValueError):
            evaluate({"nope": []})

    def test_cli_success_exit_code_and_json_flag(self):
        p = subprocess.run(
            [sys.executable, "-B", "modelmerge_check.py", "--json",
             str(ROOT / "fixtures" / "basic_modelmerge.json")],
            cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)
        payload = json.loads(p.stdout)
        self.assertEqual((payload["ok"], payload["failed"]), (4, 0))

    def test_rounding_and_negative_zero(self):
        self.assertEqual(out(1.0 / 3.0), 0.333333)
        self.assertEqual(out(-0.0), 0.0)
        self.assertEqual(out(-1e-12), 0.0)
        row = run_job(job("linear", {"w": [0.0]}, [model("a", {"w": [-0.0]})]))
        self.assertEqual(row["params"]["w"], [0.0])
        # no negative sign bits survive in the serialized output
        self.assertTrue(all(math.copysign(1.0, x) > 0
                            for x in row["params"]["w"]))
        # rounding a small negative value to zero normalizes the sign too
        self.assertEqual(math.copysign(1.0, out(-2e-7)), 1.0)

    def test_zero_total_contribution_is_all_zero(self):
        row = run_job(job("linear", {"w": [1, 1]}, [model("a", {"w": [1, 1]})]))
        self.assertEqual(row["contrib"], {"a": 0.0})
        self.assertEqual(row["stats"]["w"], {"kept": 0.0, "conflict": 0.0})

    def test_all_output_values_are_finite_json(self):
        text = json.dumps(run_fixture("strict_modelmerge.json"))
        self.assertNotIn("NaN", text)
        self.assertNotIn("Infinity", text)


if __name__ == "__main__":
    unittest.main()
