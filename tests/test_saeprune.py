"""saeprune 离线单元测试：JumpReLU / TopK 前向、指标、重采样、吸收分析与 CLI。

仅依赖标准库与仓库内 fixtures，可离线运行：

    python3 -m unittest discover -s tests -v
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from saeprune import SAEError, evaluate  # noqa: E402
from saeprune.engine import _parse_sae, _weighted_pick, encode  # noqa: E402

FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def assert_almost_list(testcase, actual, expected, delta=1e-10):
    testcase.assertEqual(len(actual), len(expected))
    for got, want in zip(actual, expected):
        testcase.assertAlmostEqual(got, want, delta=delta)


def run_cli(*args):
    proc = subprocess.run(
        [sys.executable, "-B", str(ROOT / "saeprune_check.py"), *args],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    return proc


class JumpReluForwardTest(unittest.TestCase):
    def test_basic_fixture_codes_unchanged(self):
        report = evaluate(load_fixture("basic.json"))
        self.assertEqual(report["arch"], "jumprelu")
        self.assertEqual(
            [[c["feature"] for c in row] for row in report["codes"]],
            [[0], [1]],
        )
        self.assertEqual(
            [[c["value"] for c in row] for row in report["codes"]],
            [[1.0], [0.9]],
        )
        self.assertEqual(report["l0"], 1.0)

    def test_threshold_is_inclusive_and_value_is_raw_pre(self):
        doc = {
            "sae": {
                "arch": "jumprelu",
                "W_enc": [[1.0]],
                "b_enc": [0.0],
                "threshold": [0.5],
                "W_dec": [[1.0]],
                "b_dec": [0.0],
            },
            "inputs": [[0.5], [0.49]],
        }
        report = evaluate(doc)
        # pre == theta 边界放行，且激活值是原始 pre（0.5），不是 pre-theta。
        self.assertEqual(report["codes"][0], [{"feature": 0, "value": 0.5}])
        self.assertEqual(report["codes"][1], [])

    def test_biases_are_handled(self):
        raw_sae = {
            "arch": "jumprelu",
            "W_enc": [[1.0]],
            "b_enc": [0.2],
            "threshold": [0.5],
            "W_dec": [[2.0]],
            "b_dec": [0.1],
        }
        sae = _parse_sae(raw_sae)
        # pre = 1*0.3 + 0.2 = 0.5，恰在阈值上。
        codes = encode(sae, [0.3])
        self.assertEqual(codes, {0: 0.5})
        recon = []
        out = list(sae["b_dec"])
        for i, value in codes.items():
            for d, weight in enumerate(sae["W_dec"][i]):
                out[d] += value * weight
        self.assertAlmostEqual(out[0], 0.1 + 0.5 * 2.0)


class TopKForwardTest(unittest.TestCase):
    def _sae(self, **overrides):
        sae = {
            "arch": "topk",
            "k": 2,
            "W_enc": [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]],
            "b_enc": [0.0, 0.0, 0.0],
            "W_dec": [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]],
            "b_dec": [0.5, 0.0],
        }
        sae.update(overrides)
        return _parse_sae(sae)

    def test_centering_and_selection(self):
        sae = self._sae()
        # x = [1.5, 0]；中心化后 [1.0, 0]，pre = [1.0, 0.0, 1.0]。
        codes = encode(sae, [1.5, 0.0])
        # 取最大的 k=2；f0 与 f2 并列第一，编号升序使 f0 优先，二者都入选。
        self.assertEqual(set(codes), {0, 2})
        self.assertAlmostEqual(codes[0], 1.0)  # 证明使用了 x - b_dec
        self.assertAlmostEqual(codes[2], 1.0)

    def test_tie_break_ascending_index_for_k_cutoff(self):
        sae = self._sae(k=1)
        codes = encode(sae, [1.5, 0.0])
        self.assertEqual(list(codes), [0])  # f0、f2 并列时小编号胜出

    def test_topk_keeps_raw_pre_even_when_negative(self):
        sae = _parse_sae(
            {
                "arch": "topk",
                "k": 1,
                "W_enc": [[1.0]],
                "b_enc": [-5.0],
                "W_dec": [[1.0]],
                "b_dec": [0.0],
            }
        )
        codes = encode(sae, [0.0])
        self.assertEqual(codes, {0: -5.0})  # TopK 不做 ReLU

    def test_k_must_be_integer_in_range(self):
        base = {
            "arch": "topk",
            "W_enc": [[1.0], [0.0]],
            "b_enc": [0.0, 0.0],
            "W_dec": [[1.0], [0.0]],
            "b_dec": [0.0],
        }
        for bad_k in (0, 3, -1, 1.5, "2", True, None):
            doc_sae = dict(base)
            doc_sae["k"] = bad_k
            with self.assertRaises(SAEError) as ctx:
                _parse_sae(doc_sae)
            self.assertEqual(str(ctx.exception), "BAD_SAE")
        for good_k in (1, 2):
            doc_sae = dict(base)
            doc_sae["k"] = good_k
            self.assertEqual(_parse_sae(doc_sae)["k"], good_k)

    def test_topk_requires_k(self):
        doc = load_fixture("topk_audit.json")
        del doc["sae"]["k"]
        with self.assertRaises(SAEError) as ctx:
            evaluate(doc)
        self.assertEqual(str(ctx.exception), "BAD_SAE")


class TopkFixtureReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = load_fixture("topk_audit.json")
        cls.report = evaluate(cls.doc)

    def test_header(self):
        r = self.report
        self.assertEqual(r["arch"], "topk")
        self.assertEqual((r["n_inputs"], r["d_in"], r["d_sae"]), (5, 3, 5))

    def test_codes_match_hand_computation(self):
        expected = [
            [(0, 0.92), (2, 0.335)],
            [(1, 0.7550000000000001), (2, 0.6350000000000001)],
            [(1, 0.43500000000000005), (2, 1.2550000000000001)],
            [(0, 0.7000000000000001), (1, 0.505)],
            [(0, 0.1), (2, 0.18)],
        ]
        self.assertEqual(
            [[c["feature"] for c in row] for row in self.report["codes"]],
            [[f for f, _ in row] for row in expected],
        )
        for row, exp_row in zip(self.report["codes"], expected):
            for code, (_, value) in zip(row, exp_row):
                self.assertAlmostEqual(code["value"], value, delta=1e-12)

    def test_sparsity_and_dead(self):
        r = self.report
        self.assertEqual(r["l0"], 2.0)  # TopK 每条恰好 k=2 个
        assert_almost_list(
            self, r["fire_rate"], [0.6, 0.6, 0.8, 0.0, 0.0]
        )
        self.assertEqual(r["dead"], [3, 4])

    def test_reconstruction_quality(self):
        self.assertAlmostEqual(self.report["mse"], 0.036341104166666686, delta=1e-12)
        self.assertAlmostEqual(
            self.report["fvu"], 0.2424895740658364, delta=1e-12
        )
        self.assertGreaterEqual(self.report["fvu"], 0.0)

    def test_resample_payload(self):
        rs = self.report["resample"]
        self.assertIsNotNone(rs)
        self.assertEqual(set(rs.keys()), {"loss_mass", "alive_enc_norm", "assignments"})
        assert_almost_list(
            self,
            rs["loss_mass"],
            [
                0.1356138853330108,
                0.2966130523689601,
                0.47040157122358595,
                0.08484572966905575,
                0.012525761405387487,
            ],
            delta=1e-12,
        )
        self.assertAlmostEqual(sum(rs["loss_mass"]), 1.0, delta=1e-12)
        assert_almost_list(
            self,
            rs["alive_enc_norm"],
            [0.9055385138137417, 0.8544003745317532, 0.9433981132056605],
            delta=1e-12,
        )
        assigns = rs["assignments"]
        self.assertEqual(len(assigns), 2)
        self.assertEqual(
            [a["feature"] for a in assigns], [3, 4]
        )  # 按死特征升序
        self.assertEqual([a["sample"] for a in assigns], [1, 2])  #  draws 0.37/0.81
        for a in assigns:
            self.assertEqual(set(a.keys()), {"feature", "sample", "W_enc", "W_dec", "b_enc"})
            self.assertEqual(a["b_enc"], 0.0)
            self.assertEqual(a["W_enc"], a["W_dec"])  # 绑定同一归一化方向

        assert_almost_list(
            self,
            assigns[0]["W_dec"],
            [0.0, 0.8944271909999157, 0.44721359549995787],
            delta=1e-12,
        )
        assert_almost_list(
            self,
            assigns[1]["W_dec"],
            [0.15605486292817408, 0.1560548629281741, 0.9753428933010881],
            delta=1e-12,
        )

    def test_absorption_payload(self):
        ab = self.report["absorption"]
        self.assertIsNotNone(ab)
        self.assertEqual(ab["main_features"], [0])
        self.assertEqual(ab["positives"], [0, 3, 4])
        self.assertEqual(ab["false_negatives"], [])
        self.assertEqual(ab["absorbed"], [])
        self.assertEqual(ab["absorption_rate"], 0.0)
        self.assertEqual(ab["absorbing_features"], [4])


class FvuMetricTest(unittest.TestCase):
    def test_perfect_reconstruction_gives_zero_fvu(self):
        doc = {
            "sae": {
                "arch": "jumprelu",
                "W_enc": [[1.0]],
                "b_enc": [0.0],
                "threshold": [0.0],
                "W_dec": [[1.0]],
                "b_dec": [0.0],
            },
            "inputs": [[1.0], [2.0], [3.0]],
        }
        report = evaluate(doc)
        self.assertEqual(report["mse"], 0.0)
        self.assertEqual(report["fvu"], 0.0)

    def test_constant_inputs_make_fvu_null(self):
        doc = {
            "sae": {
                "arch": "jumprelu",
                "W_enc": [[1.0], [0.0]],
                "b_enc": [0.0, 0.0],
                "threshold": [0.0, 0.0],
                "W_dec": [[1.0], [0.0]],
                "b_dec": [0.0],
            },
            "inputs": [[0.5], [0.5], [0.5]],
        }
        report = evaluate(doc)
        self.assertIsNone(report["fvu"])

    def test_basic_fvu_value(self):
        report = evaluate(load_fixture("basic.json"))
        self.assertAlmostEqual(report["mse"], 0.0325, delta=1e-12)
        self.assertAlmostEqual(report["fvu"], 0.26530612244897955, delta=1e-12)
        self.assertEqual(report["dead"], [2])


class ResampleSamplingTest(unittest.TestCase):
    def test_weighted_pick_inverse_cdf(self):
        cumulative = [0.25, 0.5, 1.0]  # 各样本质量区间：[0,.25] (.25,.5] (.5,1)
        self.assertEqual(_weighted_pick(cumulative, 0.0), 0)
        self.assertEqual(_weighted_pick(cumulative, 0.24), 0)
        self.assertEqual(_weighted_pick(cumulative, 0.25), 0)  # 边界取更早
        self.assertEqual(_weighted_pick(cumulative, 0.26), 1)
        self.assertEqual(_weighted_pick(cumulative, 0.3), 1)
        self.assertEqual(_weighted_pick(cumulative, 0.5), 1)
        self.assertEqual(_weighted_pick(cumulative, 0.99), 2)

    def test_resample_report_uses_loss_weights_and_draws(self):
        from saeprune.engine import _build_resample_report

        sae = {"d_in": 1, "b_dec": [0.0], "W_enc": [[0.0]], "d_sae": 3}
        inputs = [[0.0], [0.0], [0.0]]
        sse_list = [1.0, 1.0, 2.0]  # mass = [0.25, 0.25, 0.5]
        counts = [1, 0, 0]  # 死特征 1、2；存活特征 0
        raw = {"draws": [0.3, 0.9]}
        rs = _build_resample_report(sae, inputs, sse_list, counts, [1, 2], raw)
        assert_almost_list(self, rs["loss_mass"], [0.25, 0.25, 0.5])
        self.assertEqual(rs["alive_enc_norm"], [0.0])
        self.assertEqual(
            [(a["feature"], a["sample"], a["b_enc"]) for a in rs["assignments"]],
            [(1, 1, 0.0), (2, 2, 0.0)],
        )

    def test_resample_rejects_bad_draws(self):
        doc = load_fixture("topk_audit.json")
        bad_cases = [
            {"draws": [0.37]},            # 数量与死特征数不符
            {"draws": [0.37, 1.0]},       # 1.0 不在 [0,1)
            {"draws": [0.37, -0.1]},      # 负数
            {"draws": [0.37, "0.81"]},    # 非数值
            {"draws": [0.37, float("nan")]},
            {"draws": "0.37,0.81"},       # 非列表
            [],
        ]
        for bad in bad_cases:
            doc_copy = json.loads(json.dumps(doc, allow_nan=True))
            doc_copy["resample"] = bad
            with self.assertRaises(SAEError) as ctx:
                evaluate(doc_copy)
            self.assertEqual(str(ctx.exception), "BAD_RESAMPLE", msg=bad)

    def test_resample_section_must_be_object(self):
        doc = load_fixture("topk_audit.json")
        doc["resample"] = [0.37, 0.81]
        with self.assertRaises(SAEError) as ctx:
            evaluate(doc)
        self.assertEqual(str(ctx.exception), "BAD_RESAMPLE")


class AbsorptionAnalysisTest(unittest.TestCase):
    def _concept_doc(self, labels, with_absorber=True):
        w1 = [0.8, 0.6] if with_absorber else [0.0, 1.0]
        return {
            "sae": {
                "arch": "jumprelu",
                "W_enc": [[1.0, 0.0], w1, [0.0, 1.0]],
                "b_enc": [0.0, 0.0, 0.0],
                "threshold": [0.5, 0.5, 0.5],
                "W_dec": [[1.0, 0.0], w1, [0.0, 1.0]],
                "b_dec": [0.0, 0.0],
            },
            "inputs": [[1.0, 0.0], [0.0, 1.0], [0.1, 0.1], [0.0, 0.0]],
            "absorption": {
                "probe": [1.0, 0.0],
                "labels": labels,
                "main_cos": 0.9,
                "absorb_cos": 0.5,
            },
        }

    def test_main_hit_miss_and_absorbed_events(self):
        report = evaluate(self._concept_doc([True, True, True, False]))
        ab = report["absorption"]
        self.assertEqual(ab["main_features"], [0])
        self.assertEqual(ab["absorbing_features"], [1])  # cos=0.8 的非主特征
        self.assertEqual(ab["positives"], [0, 1, 2])
        # x1 主特征 f0 未触发但吸收特征 f1 触发 -> 被吸收；
        # x2 两者都未触发 -> 仅漏检。
        self.assertEqual(ab["false_negatives"], [1, 2])
        self.assertEqual(ab["absorbed"], [1])
        self.assertAlmostEqual(ab["absorption_rate"], 1 / 3)

    def test_no_positives_rate_is_null(self):
        report = evaluate(self._concept_doc([False, False, False, False]))
        ab = report["absorption"]
        self.assertEqual(ab["positives"], [])
        self.assertEqual(ab["false_negatives"], [])
        self.assertEqual(ab["absorbed"], [])
        self.assertIsNone(ab["absorption_rate"])
        self.assertEqual(ab["main_features"], [0])
        self.assertEqual(ab["absorbing_features"], [1])

    def test_absorption_validation(self):
        doc = self._concept_doc([True, True, True, False])
        bad = [
            ({"probe": [1.0], "labels": [True] * 4, "main_cos": 0.9, "absorb_cos": 0.3},
             "BAD_ABSORPTION"),  # probe 维度不符
            ({"probe": [1.0, 0.0], "labels": [True, True, True], "main_cos": 0.9, "absorb_cos": 0.3},
             "BAD_ABSORPTION"),  # labels 长度不符
            ({"probe": [1.0, 0.0], "labels": [1, 1, 1, 0], "main_cos": 0.9, "absorb_cos": 0.3},
             "BAD_ABSORPTION"),  # labels 非布尔
            ({"probe": [1.0, 0.0], "labels": [True] * 4, "main_cos": 1.5, "absorb_cos": 0.3},
             "BAD_ABSORPTION"),  # cos 越界
            ({"probe": [1.0, 0.0], "labels": [True] * 4, "main_cos": 0.9, "absorb_cos": "x"},
             "BAD_ABSORPTION"),  # cos 非数值
            ("not-a-dict", "BAD_ABSORPTION"),
        ]
        for section, code in bad:
            doc_copy = json.loads(json.dumps(doc))
            doc_copy["absorption"] = section
            with self.assertRaises(SAEError) as ctx:
                evaluate(doc_copy)
            self.assertEqual(str(ctx.exception), code, msg=section)


class InputAndSaeValidationTest(unittest.TestCase):
    def test_document_must_be_object(self):
        with self.assertRaises(SAEError) as ctx:
            evaluate([])
        self.assertEqual(str(ctx.exception), "BAD_FIXTURE")

    def test_bad_sae_codes(self):
        good_inputs = [[1.0, 0.0]]
        base_sae = {
            "arch": "jumprelu",
            "W_enc": [[1.0, 0.0]],
            "b_enc": [0.0],
            "threshold": [0.5],
            "W_dec": [[1.0, 0.0]],
            "b_dec": [0.0, 0.0],
        }
        bad_saes = [
            None,
            {},
            {"arch": "relu"},
            dict(base_sae, arch="jumprelu", threshold=None),
            dict(base_sae, threshold=[-0.1]),
            dict(base_sae, threshold=[0.5, 0.5]),
            dict(base_sae, b_enc=[0.0, 0.0]),
            dict(base_sae, b_dec=[0.0]),
            dict(base_sae, W_enc=[[1.0]]),
            dict(base_sae, W_dec=[[1.0, 0.0], [0.0, 1.0]]),
            dict(base_sae, W_enc=[[1.0, float("nan")]]),
        ]
        for bad in bad_saes:
            with self.assertRaises(SAEError) as ctx:
                evaluate({"sae": bad, "inputs": good_inputs})
            self.assertEqual(str(ctx.exception), "BAD_SAE", msg=bad)

    def test_bad_input_codes(self):
        sae = {
            "arch": "jumprelu",
            "W_enc": [[1.0, 0.0]],
            "b_enc": [0.0],
            "threshold": [0.0],
            "W_dec": [[1.0, 0.0]],
            "b_dec": [0.0, 0.0],
        }
        bad_inputs = [
            None,
            [],
            [[1.0]],              # 维度不符
            [[1.0, "x"]],         # 非数值
            [1.0, 0.0],           # 不是向量数组
        ]
        for bad in bad_inputs:
            with self.assertRaises(SAEError) as ctx:
                evaluate({"sae": sae, "inputs": bad})
            self.assertEqual(str(ctx.exception), "BAD_INPUT", msg=bad)


class CliIntegrationTest(unittest.TestCase):
    def test_topk_fixture_cli_success_single_line_json(self):
        proc = run_cli(str(FIXTURES / "topk_audit.json"))
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1)  # 单行 JSON
        report = json.loads(lines[0])
        self.assertEqual(report["arch"], "topk")
        self.assertEqual(report["dead"], [3, 4])
        self.assertEqual(
            [a["feature"] for a in report["resample"]["assignments"]], [3, 4]
        )
        self.assertEqual(report["absorption"]["absorbing_features"], [4])

    def test_basic_fixture_cli_still_works(self):
        proc = run_cli(str(FIXTURES / "basic.json"))
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual([[c["feature"] for c in row] for row in report["codes"]], [[0], [1]])

    def test_missing_fixture_cli_bad_fixture(self):
        proc = run_cli(str(FIXTURES / "does_not_exist.json"))
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": {"code": "BAD_FIXTURE"}})

    def test_no_arguments_is_usage_error(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "saeprune_check.py")],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 2)

    def test_malformed_json_and_bad_sae_cli_codes(self):
        bad_sae_doc = {
            "sae": {
                "arch": "topk",
                "k": 9,
                "W_enc": [[1.0]],
                "b_enc": [0.0],
                "W_dec": [[1.0]],
                "b_dec": [0.0],
            },
            "inputs": [[1.0]],
        }
        short_draws = json.dumps(load_fixture("topk_audit.json")).replace(
            '"draws": [0.37, 0.81]', '"draws": [0.37]'
        )
        cases = [
            ("{not valid json", "BAD_FIXTURE"),
            (json.dumps(bad_sae_doc), "BAD_SAE"),
            (short_draws, "BAD_RESAMPLE"),
        ]
        for content, code in cases:
            fd, path = tempfile.mkstemp(suffix=".json", prefix="saeprune_test_")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(content)
                proc = run_cli(path)
                self.assertEqual(proc.returncode, 1, msg=(content, proc.stdout, proc.stderr))
                self.assertEqual(json.loads(proc.stdout), {"error": {"code": code}})
            finally:
                os.unlink(path)


if __name__ == "__main__":
    unittest.main()
