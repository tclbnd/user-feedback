import json
import math
import subprocess
import sys
import unittest
from pathlib import Path

from qiniuplift import UpliftError, evaluate

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    return json.loads((ROOT / "fixtures" / name).read_text(encoding="utf-8"))


class ReportTest(unittest.TestCase):
    def test_fixture_counts(self):
        result = evaluate(load("campaign.json"))
        self.assertEqual((result["n"], result["n_treatment"], result["n_control"]), (8, 3, 5))
        self.assertEqual(result["curve"][0]["size"], 0)

    def test_cli_output(self):
        proc = subprocess.run([sys.executable, "-B", "qiniuplift_check.py", "fixtures/ties.json"],
                              cwd=ROOT, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(proc.stdout)["n"], 6)

    def test_qini_uses_group_scales_and_random_baseline(self):
        result = evaluate(load("campaign.json"))
        curve = result["curve"]
        sizes = [point["size"] for point in curve]
        # 没有同分：每个可圈出人数都有一个截点。
        self.assertEqual(sizes, [0, 1, 2, 3, 4, 5, 6, 7, 8])
        # 第一个截点只有处理组，缺对照组时记 null，报告继续。
        self.assertIsNone(curve[1]["qini"])
        self.assertIsNone(curve[1]["uplift"])
        # s=2：处理累计 9，对照累计 1，n1=1, n0=1。
        self.assertEqual(curve[2]["qini"], 9.0 - 1.0)
        # s=4：处理累计 17（9+8），对照累计 4（1+3），n1=2, n0=2 按规模折算。
        self.assertEqual(curve[4]["qini"], 17.0 - (2.0 / 2.0) * 4.0)
        self.assertAlmostEqual(result["qini_final"], 21.0 - (3.0 / 5.0) * 14.0)
        self.assertEqual(result["qini_final"], curve[-1]["random"])
        self.assertEqual(curve[0]["random"], 0.0)
        self.assertAlmostEqual(result["random_area"], 0.5 * 8 * result["qini_final"])
        self.assertAlmostEqual(result["qini_area"], 80.55)
        self.assertAlmostEqual(
            result["qini_coefficient"],
            (result["qini_area"] - result["random_area"]) / (8 * 3),
        )

    def test_auuc_is_separate_from_qini_area(self):
        result = evaluate(load("campaign.json"))
        uplift = [point["uplift"] for point in result["curve"]]
        self.assertEqual(uplift[0], 0.0)
        self.assertIsNone(uplift[1])
        self.assertEqual(uplift[2], 9.0 - 1.0)
        # 按覆盖比例 size/N 积分，跳过 null 段，数值与 Qini 面积不同。
        self.assertAlmostEqual(result["auuc"], 5.48125)
        self.assertNotAlmostEqual(result["auuc"], result["qini_area"])

    def test_ties_share_one_cutoff_and_survive_row_reordering(self):
        doc = load("ties.json")
        baseline = evaluate(doc)
        # 同分行 [0,2]（0.9）与 [1,4,5]（0.4）各自只贡献一个截点。
        self.assertEqual(
            [point["size"] for point in baseline["curve"]], [0, 2, 3, 6]
        )
        # 块内换行：同分记录连同各自的 treatment/outcome 一起换序。
        shuffled = {
            "score": [0.9, 0.4, 0.4, 0.8, 0.4, 0.9],
            "treatment": [0, 0, 1, 1, 0, 1],
            "outcome": [2, 4, 2, 1, -1, 4],
            "params": {"bins": 2},
        }
        reordered = evaluate(shuffled)
        self.assertEqual(
            [point["size"] for point in reordered["curve"]], [0, 2, 3, 6]
        )
        for key in ("curve", "qini_area", "random_area", "qini_coefficient",
                    "qini_final", "auuc", "buckets"):
            self.assertEqual(baseline[key], reordered[key])

    def test_equal_sized_buckets_with_two_gain_columns(self):
        result = evaluate(load("campaign.json"))
        buckets = result["buckets"]
        self.assertEqual([bucket["size"] for bucket in buckets], [3, 3, 2])
        self.assertEqual(sum(bucket["size"] for bucket in buckets), 8)
        # 实际组间均值差；首桶处理均值 9、对照均值 2；末桶没有处理组，记 null。
        self.assertEqual(buckets[0]["uplift"], 9.0 - 2.0)
        self.assertIsNone(buckets[2]["uplift"])
        # Transformed Outcome 用全表 p=3/8 加权，缺组仍可估计。
        p = 3.0 / 8.0
        w1, w0 = 1.0 / p, -1.0 / (1.0 - p)
        self.assertAlmostEqual(
            buckets[0]["to_uplift"],
            (w1 * 9 + w0 * (3 + 1)) / 3,
        )
        self.assertAlmostEqual(buckets[2]["to_uplift"], w0 * (3 + 5) / 2)
        # TO 列在第 2 桶反升，实际增益列没有反升。
        self.assertEqual(result["to_violations"], [1])
        self.assertFalse(result["to_monotonic"])
        self.assertEqual(result["violations"], [])
        self.assertTrue(result["monotonic"])

    def test_missing_group_segments_keep_report_going(self):
        result = evaluate(load("balance.json"))
        curve = result["curve"]
        # 前三名单全是对照组，这些截点 Qini/uplift 为 null，但随机线仍在。
        for point in curve[1:4]:
            self.assertIsNone(point["qini"])
            self.assertTrue(math.isfinite(point["random"]))
        # 全局两组都在，末点可估计。
        self.assertIsNotNone(curve[-1]["qini"])
        self.assertTrue(math.isfinite(result["qini_area"]))
        self.assertTrue(math.isfinite(result["auuc"]))
        # 前两个桶各缺一组，实际增益为 null，TO 仍有值。
        for bucket in result["buckets"][:2]:
            self.assertIsNone(bucket["uplift"])
            self.assertTrue(math.isfinite(bucket["to_uplift"]))

    def test_signed_smd_and_constant_covariates(self):
        result = evaluate(load("balance.json"))
        smd = result["smd"]
        # 处理组消费额系统性更低：有符号 SMD 为负，绝对值超 0.25 阈值。
        self.assertLess(smd["value"], 0.0)
        self.assertLess(abs(smd["value"]), 2.0)
        self.assertEqual(result["imbalanced"], ["value"])
        # 常量列无法标准化，记 null 且不进失衡名单。
        campaign = evaluate(load("campaign.json"))
        self.assertIsNone(campaign["smd"]["market"])
        self.assertNotIn("market", campaign["imbalanced"])
        self.assertGreater(campaign["smd"]["visits"], 0.0)

    def test_bad_records_and_params(self):
        good = load("campaign.json")
        for patch in (
            {"treatment": [1, 1, 1, 1, 1, 1, 1, 1]},
            {"treatment": [0, 0, 0, 0, 0, 0, 0, 0]},
            {"outcome": [1] * 7},
            {"score": [0.1, float("nan")] + [0.0] * 6},
        ):
            bad = dict(good)
            bad.update(patch)
            with self.assertRaises(UpliftError):
                evaluate(bad)
        bad_params = dict(good, params={"bins": 0})
        with self.assertRaises(UpliftError):
            evaluate(bad_params)
        bad_covariates = dict(good, covariates={"age": [1, 2, 3]})
        with self.assertRaises(UpliftError):
            evaluate(bad_covariates)

    def test_all_ties_single_bin_and_json_safe(self):
        doc = {
            "score": [5, 5, 5, 5],
            "treatment": [1, 0, 1, 0],
            "outcome": [-2, 1, 3, -4],
            "params": {"bins": 1},
        }
        report = evaluate(doc)
        # 全部同分：只有一个截点，分桶也只有一个。
        self.assertEqual([point["size"] for point in report["curve"]], [0, 4])
        self.assertEqual(report["qini_final"], 1.0 - (2.0 / 2.0) * (-3.0))
        self.assertEqual(len(report["buckets"]), 1)
        self.assertEqual(report["buckets"][0]["size"], 4)
        # 输出可被严格 JSON 序列化（无 NaN/Infinity），重复运行结果一致。
        text = json.dumps(report, allow_nan=False)
        self.assertNotIn("NaN", text)
        self.assertNotIn("Infinity", text)
        self.assertEqual(evaluate(json.loads(json.dumps(doc))), report)

    def test_additional_error_codes(self):
        good = load("campaign.json")
        with self.assertRaises(UpliftError):
            evaluate({})
        with self.assertRaises(UpliftError):
            evaluate(dict(good, params={"smd_threshold": 0}))
        with self.assertRaises(UpliftError):
            evaluate(dict(good, covariates={"age": "not-a-column"}))
        with self.assertRaises(UpliftError):
            evaluate(dict(good, covariates={"age": [1, float("inf")] + [0] * 6}))

    def test_cli_bad_fixture_exit_code(self):
        proc = subprocess.run(
            [sys.executable, "-B", "qiniuplift_check.py", "README.md"],
            cwd=ROOT, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout)["error"]["code"], "BAD_FIXTURE")


if __name__ == "__main__":
    unittest.main()
