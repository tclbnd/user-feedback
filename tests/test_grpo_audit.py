"""离线回归测试：覆盖审计与训练日志对不上的每一类已确认根因。

根因 -> 用例映射：
1. KL 用了有符号一阶差 (new-ref) -> 批均值可能为负；改用 Schulman 非负 k2。
2. clip_high 被忽略、裁剪计数恒用对称 eps -> 非对称裁剪输出不变、裁剪比例虚高。
3. reduction 分支未实现，恒走 seq_mean -> 切换归约口径输出不变。
4. advantage=dr_grpo 未实现 -> 去标准差归一开关无效。
5. 过程分 reward 为 dict 时 float() 崩溃 -> 按 (1-w)*outcome+w*process 合并。
6. 整段 mask 的采样 sum()/len() 除零 -> 仅计入优势，不进损失与 token 统计。
7. 极端比率 math.exp 溢出 / stdev 崩 / 全零 token 除零 -> 稳健处理且契约输出。
8. 输入校验缺失 -> 按 README 错误码拒绝。
另含 fixtures/strict_grpoeval.json 的整档契约回放（数值由独立参考实现核对）。
"""
import json
import math
import subprocess
import sys
import unittest
from pathlib import Path

from grpoeval import GrpoEvalError, evaluate

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"

MASK = [0, 1, 1]


def rollout(rid, reward, new, old, ref, mask=None):
    n = len(new)
    return {
        "id": rid,
        "reward": reward,
        "logp_new": new,
        "logp_old": old,
        "logp_ref": ref,
        "action_mask": mask if mask is not None else [0] + [1] * (n - 1),
    }


def group(gid, rollouts):
    return {"id": gid, "rollouts": rollouts}


def doc(groups, **config):
    out = {"groups": groups}
    if config:
        out["config"] = config
    return out


# 两组、每组两条，奖励 [1, 0]：grpo 优势约为 +-1（std=0.5, scale≈0.5）。
def two_group_doc():
    g = group("g", [
        rollout("g/a", 1, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
        rollout("g/b", 0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
    ])
    return doc([g])


class SchulmanKLTest(unittest.TestCase):
    """根因 1：参考策略惩罚批均值为负。"""

    def test_kl_and_approx_kl_are_nonnegative_k2(self):
        # ref 与 old 都比 new 更“高概率”，旧实现的 new-ref/new-old 为负。
        d = two_group_doc()
        d["groups"][0]["rollouts"][0] = rollout(
            "g/a", 1,
            [0.0, -1.0, -0.5],
            [0.0, -0.2, 0.3],
            [0.0, -0.4, 0.8],
        )
        rep = evaluate(d)
        self.assertGreater(rep["kl"], 0.0)
        self.assertGreater(rep["stats"]["approx_kl"], 0.0)
        self.assertGreater(rep["loss"], rep["policy_loss"])

    def test_k2_formula_exact_value(self):
        # 单有效 token、零优势：policy_loss 为 0，kl 即 k2 = e^d - 1 - d。
        d = two_group_doc()
        d["groups"][0]["rollouts"][0] = rollout(
            "g/a", 1, [0.0, -0.3], [0.0, -0.3], [0.0, -0.7])
        d["groups"][0]["rollouts"][1] = rollout(
            "g/b", 0, [0.0, 0.2], [0.0, 0.2], [0.0, 0.2])
        rep = evaluate(d)
        expected_k2 = ((math.exp(0.4) - 1 - 0.4) + (math.exp(0.0) - 1 - 0.0)) / 2
        self.assertAlmostEqual(rep["kl"], round(expected_k2, 6), places=6)
        self.assertAlmostEqual(rep["stats"]["approx_kl"], 0.0, places=6)
        self.assertAlmostEqual(rep["policy_loss"], 0.0, places=6)


class AsymmetricClipTest(unittest.TestCase):
    """根因 2：非对称裁剪被忽略、裁剪比例虚高。"""

    def _clip_doc(self, low, high):
        d = two_group_doc()
        cfg = {"clip_low": low, "clip_high": high}
        d["config"] = cfg
        # 正优势采样：比率 1.5（越过 1+high=1.2，被裁剪）。
        d["groups"][0]["rollouts"][0] = rollout(
            "g/a", 1, [0.0, math.log(1.5)], [0.0, 0.0], [0.0, 0.0])
        # 负优势采样：比率 0.5（下界 1-low=0.8，被裁剪）。
        d["groups"][0]["rollouts"][1] = rollout(
            "g/b", 0, [0.0, math.log(0.5)], [0.0, 0.0], [0.0, 0.0])
        return evaluate(d)

    def test_asymmetric_bounds_change_output(self):
        sym = self._clip_doc(0.2, 0.2)
        asym = self._clip_doc(0.2, 0.28)
        self.assertEqual(sym["stats"]["clip_fraction"], 1.0)
        self.assertEqual(asym["stats"]["clip_fraction"], 1.0)
        self.assertNotEqual(sym["policy_loss"], asym["policy_loss"])

    def test_widening_high_bound_stops_clip(self):
        # high 放到 0.6 后 1.5 不再越上界；下界 0.8 仍使 0.5 越界 -> 1/2。
        wide = self._clip_doc(0.2, 0.6)
        self.assertEqual(wide["stats"]["clip_fraction"], 0.5)

    def test_clip_fraction_counts_bound_violations(self):
        # 4 个有效 token 中仅 1 个越过对称 0.2 区间 -> 0.25，不再整体虚高。
        d = two_group_doc()
        d["groups"][0]["rollouts"][0] = rollout(
            "g/a", 1, [0.0, 0.0, 0.0, 1.0], [0.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 0.0])
        d["groups"][0]["rollouts"][1] = rollout(
            "g/b", 0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0])
        d["config"] = {"ratio_alarm": 1.5}
        rep = evaluate(d)
        self.assertEqual(rep["stats"]["clip_fraction"], 0.25)
        self.assertEqual(rep["stats"]["ratio_outliers"], 1)  # e^1 > 1.5 告警


class ReductionTest(unittest.TestCase):
    """根因 3：seq_mean / token_mean 口径切换输出不变。"""

    def _unequal_length_doc(self):
        # 两条不等长采样，使序列均值与 token 全局均值必然不同。
        g = group("g", [
            rollout("g/a", 1, [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]),
            rollout("g/b", 0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
        ])
        # 让 a 携带非零目标项：比率 e^0.5，正优势。
        g["rollouts"][0] = rollout(
            "g/a", 1, [0.0, 0.5, 0.5], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0])
        return doc([g])

    def test_reductions_differ_and_match_formula(self):
        d = self._unequal_length_doc()
        seq = evaluate({"groups": d["groups"], "config": {"reduction": "seq_mean"}})
        tok = evaluate({"groups": d["groups"], "config": {"reduction": "token_mean"}})
        self.assertNotEqual(seq["policy_loss"], tok["policy_loss"])
        # 手工参考值（grpo 优势：ddof=1 时 std=1/sqrt(2)，scale≈sqrt(0.5+eps)）。
        adv = 0.5 / math.sqrt(0.5 + 1e-6)
        per_token = min(math.exp(0.5) * adv, 1.2 * adv)
        # 每条序列先内部平均（a 有 2 个 token），再对两条序列等权取均值。
        seq_obj = ((2 * per_token) / 2 + (-adv)) / 2
        # 全部有效 token 汇总后做一次全局平均（长序列权重更大）。
        tok_obj = (2 * per_token + (-adv)) / 3
        self.assertAlmostEqual(seq["policy_loss"], round(-seq_obj, 6), places=6)
        self.assertAlmostEqual(tok["policy_loss"], round(-tok_obj, 6), places=6)


class AdvantageNormalizationTest(unittest.TestCase):
    """根因 4：去标准差归一（Dr. GRPO）开关无效。"""

    def test_dr_grpo_drops_std_division(self):
        d = two_group_doc()
        grpo = evaluate(d)
        dr = evaluate(doc(d["groups"], advantage="dr_grpo"))
        self.assertNotEqual(grpo["groups"][0]["advantages"], dr["groups"][0]["advantages"])
        # dr_grpo 优势即中心化奖励，量纲与奖励一致：[0.5, -0.5]。
        self.assertEqual(dr["groups"][0]["advantages"], [0.5, -0.5])
        self.assertEqual(dr["groups"][0]["std"], 0.707107)  # ddof=1：sqrt(0.5)

    def test_zero_variance_advantages_are_zero_in_both_modes(self):
        g = group("g", [
            rollout("g/a", 1, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
            rollout("g/b", 1, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
        ])
        for mode in ("grpo", "dr_grpo"):
            rep = evaluate(doc([g], advantage=mode))
            self.assertEqual(rep["groups"][0]["advantages"], [0.0, 0.0])
            self.assertEqual(rep["diagnostics"]["zero_variance"], ["g"])


class ProcessRewardTest(unittest.TestCase):
    """根因 5：过程分 dict 奖励崩溃。"""

    def test_dict_reward_merged_with_process_weight(self):
        g = group("g", [
            rollout("g/a", {"outcome": 1, "process": 0.8},
                    [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
            rollout("g/b", {"outcome": 0, "process": 0.6},
                    [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
        ])
        rep = evaluate(doc([g], process_weight=0.3))
        # (1-0.3)*outcome + 0.3*process -> 0.94 与 0.18。
        self.assertEqual(rep["groups"][0]["mean"], round((0.94 + 0.18) / 2, 6))
        self.assertEqual(rep["error"], None)

    def test_invalid_reward_shape_raises_code(self):
        g = group("g", [
            rollout("g/a", {"outcome": 1}, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
            rollout("g/b", 0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
        ])
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(doc([g]))
        self.assertEqual(ctx.exception.code, "INVALID_REWARD")

    def test_bool_reward_rejected(self):
        g = group("g", [
            rollout("g/a", True, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
            rollout("g/b", 0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
        ])
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(doc([g]))
        self.assertEqual(ctx.exception.code, "INVALID_REWARD")


class EmptyMaskTest(unittest.TestCase):
    """根因 6：整段被 mask 的采样导致除零。"""

    def test_empty_mask_rollout_only_counts_in_advantage(self):
        empty = rollout("g/c", 1, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0], mask=[0, 0])
        g = group("g", [
            rollout("g/a", 1, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
            rollout("g/b", 0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
            empty,
        ])
        rep = evaluate(doc([g]))
        self.assertEqual(rep["diagnostics"]["empty_mask"], ["g/c"])
        self.assertEqual(rep["stats"]["tokens"], 2)  # 仅两条有效采样
        self.assertEqual(len(rep["groups"][0]["advantages"]), 3)  # 优势仍含 3 条

    def test_all_empty_batch_emits_null_floats(self):
        g = group("g", [
            rollout("g/a", 1, [0.0], [0.0], [0.0], mask=[0]),
            rollout("g/b", 0, [0.0], [0.0], [0.0], mask=[0]),
        ])
        rep = evaluate(doc([g]))
        self.assertEqual(rep["stats"]["tokens"], 0)
        self.assertIsNone(rep["loss"])
        self.assertIsNone(rep["policy_loss"])
        self.assertIsNone(rep["kl"])
        self.assertIsNone(rep["stats"]["clip_fraction"])
        self.assertIsNone(rep["stats"]["approx_kl"])
        self.assertEqual(rep["diagnostics"]["empty_mask"], ["g/a", "g/b"])
        json.dumps(rep)  # 契约输出必须可 JSON 序列化


class SkippedGroupTest(unittest.TestCase):
    """根因 7a：不足 2 条采样的组触发 statistics.stdev 崩溃。"""

    def test_singleton_group_skipped_but_kept_in_output(self):
        singleton = group("solo", [rollout("solo/0", 1, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0])])
        normal = group("g", [
            rollout("g/a", 1, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
            rollout("g/b", 0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
        ])
        rep = evaluate(doc([singleton, normal]))
        self.assertEqual(rep["diagnostics"]["skipped"], ["solo"])
        self.assertEqual(rep["groups"][0],
                         {"id": "solo", "mean": None, "std": None, "advantages": None})
        self.assertEqual(rep["stats"]["tokens"], 2)


class ExtremeRatioTest(unittest.TestCase):
    """根因 7b：极端比率 exp 溢出 / 极端 log 比率报错。"""

    def test_huge_log_ratio_is_capped_counted_and_serializable(self):
        g = group("g", [
            rollout("g/a", 1, [0.0, 2000.0], [0.0, 0.0], [0.0, 0.0]),
            rollout("g/b", 0, [0.0, -2000.0], [0.0, 0.0], [0.0, 0.0]),
        ])
        rep = evaluate(doc([g], ratio_alarm=10))
        self.assertEqual(rep["stats"]["ratio_outliers"], 2)
        self.assertTrue(math.isfinite(rep["loss"]))
        self.assertTrue(math.isfinite(rep["kl"]))
        json.dumps(rep)  # 不允许 NaN/Infinity 泄漏到输出

    def test_moderate_ratios_not_outliers(self):
        g = group("g", [
            rollout("g/a", 1, [0.0, math.log(5.0)], [0.0, 0.0], [0.0, 0.0]),
            rollout("g/b", 0, [0.0, math.log(0.5)], [0.0, 0.0], [0.0, 0.0]),
        ])
        rep = evaluate(doc([g], ratio_alarm=10))
        self.assertEqual(rep["stats"]["ratio_outliers"], 0)


class ValidationTest(unittest.TestCase):
    """根因 8：输入畸形未按 README 错误码拒绝。"""

    def _base(self):
        return two_group_doc()

    def test_unknown_top_level_field(self):
        d = self._base()
        d["bogus"] = 1
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(d)
        self.assertEqual(ctx.exception.code, "INVALID_FIXTURE")

    def test_non_dict_document(self):
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate([1, 2, 3])
        self.assertEqual(ctx.exception.code, "INVALID_FIXTURE")

    def test_config_wrong_type(self):
        d = self._base()
        d["config"] = [("clip_low", 0.1)]
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(d)
        self.assertEqual(ctx.exception.code, "INVALID_CONFIG")

    def test_unknown_config_field_and_bad_value(self):
        d = self._base()
        d["config"] = {"reduction": "weird"}
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(d)
        self.assertEqual(ctx.exception.code, "INVALID_CONFIG")

    def test_length_mismatch(self):
        d = self._base()
        d["groups"][0]["rollouts"][0]["logp_new"] = [0.0]
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(d)
        self.assertEqual(ctx.exception.code, "LENGTH_MISMATCH")

    def test_malformed_rollout_is_invalid_rollout(self):
        d = self._base()
        d["groups"][0]["rollouts"][0]["id"] = 123  # id 必须是字符串
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(d)
        self.assertEqual(ctx.exception.code, "INVALID_ROLLOUT")

    def test_missing_logp_sequence_is_length_mismatch(self):
        d = self._base()
        del d["groups"][0]["rollouts"][0]["logp_ref"]
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(d)
        self.assertEqual(ctx.exception.code, "LENGTH_MISMATCH")

    def test_duplicate_ids_batch_wide(self):
        g1 = group("g", [rollout("x", 1, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
                         rollout("y", 0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0])])
        g2 = group("h", [rollout("x", 1, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]),
                         rollout("z", 0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0])])
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(doc([g1, g2]))
        self.assertEqual(ctx.exception.code, "DUPLICATE_ID")

    def test_nonfinite_logp_at_kept_position(self):
        d = self._base()
        d["groups"][0]["rollouts"][0]["logp_new"][1] = float("inf")
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(d)
        self.assertEqual(ctx.exception.code, "NONFINITE_LOGP")

    def test_null_logp_allowed_only_under_mask(self):
        d = self._base()
        d["groups"][0]["rollouts"][0]["logp_new"][1] = None  # 该位置 mask=1
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(d)
        self.assertEqual(ctx.exception.code, "INVALID_ROLLOUT")
        # mask=0 位置的 null 必须放行（strict fixture 即依赖此口径）。
        ok = evaluate(json.loads((FIXTURES / "strict_grpoeval.json").read_text()))
        self.assertIsNone(ok["error"])

    def test_bad_mask_value(self):
        d = self._base()
        d["groups"][0]["rollouts"][0]["action_mask"][1] = 2
        with self.assertRaises(GrpoEvalError) as ctx:
            evaluate(d)
        self.assertEqual(ctx.exception.code, "INVALID_MASK")


class StrictFixtureContractTest(unittest.TestCase):
    """fixtures/strict_grpoeval.json 整档回放：数值经独立参考实现核对。"""

    @classmethod
    def setUpClass(cls):
        cls.rep = evaluate(json.loads(
            (FIXTURES / "strict_grpoeval.json").read_text(encoding="utf-8")))

    def test_top_level_floats(self):
        rep = self.rep
        self.assertIsNone(rep["error"])
        self.assertEqual(rep["loss"], 0.102711)
        self.assertEqual(rep["policy_loss"], 0.100631)
        self.assertEqual(rep["kl"], 0.041606)

    def test_token_level_stats(self):
        stats = self.rep["stats"]
        self.assertEqual(stats["tokens"], 63)
        self.assertEqual(stats["clip_fraction"], 0.301587)
        self.assertEqual(stats["approx_kl"], 0.024948)
        self.assertEqual(stats["ratio_outliers"], 4)

    def test_group_advantages_contract(self):
        groups = self.rep["groups"]
        self.assertEqual([g["id"] for g in groups], ["q-geo", "q-easy", "q-code"])
        self.assertEqual(groups[0]["mean"], 0.576)
        self.assertEqual(groups[0]["std"], 0.440602)
        self.assertEqual(groups[0]["advantages"],
                         [0.826141, -0.898768, 0.41761, -1.239211, 0.894229])
        self.assertEqual(groups[1]["std"], 0.0)
        self.assertEqual(groups[1]["advantages"], [0.0, 0.0, 0.0])

    def test_diagnostics_in_input_order(self):
        self.assertEqual(self.rep["diagnostics"], {
            "zero_variance": ["q-easy"],
            "skipped": [],
            "empty_mask": ["q-code/2"],
        })

    def test_cli_replay_exit_code_zero(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "grpoeval_check.py"),
             str(FIXTURES / "strict_grpoeval.json")],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["loss"], 0.102711)
        self.assertIsNone(payload["error"])

    def test_cli_missing_file_is_exit_1_invalid_fixture(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "grpoeval_check.py"),
             str(FIXTURES / "does_not_exist.json")],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": "INVALID_FIXTURE"})

    def test_cli_usage_error_is_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "grpoeval_check.py")],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage", proc.stderr)


if __name__ == "__main__":
    unittest.main()
