"""swingcf 引擎离线单元测试。

覆盖任务要求补齐的口径：
- Swing 的 alpha 平滑项与无序用户对口径、IUF 活跃度惩罚；
- Adjusted Cosine 论文公式手算值与 IUF 逐用户加权；
- min_common 共同用户下限；
- 近邻正分过滤、round(score, 12) 判正与排序、同分按编号升序、近邻截断；
- 召回只使用截断近邻、相似度求和、跳过已交互物品、topk；
- 参数与交互数据校验错误码；
- 交互顺序无关的确定性。
"""

import copy
import json
import math
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # 允许从任意 cwd 运行 unittest/pytest
    sys.path.insert(0, str(ROOT))

from swingcf import CFError, evaluate  # noqa: E402
from swingcf.engine import ROUND_DIGITS, Graph, rank_positive  # noqa: E402

FIXTURES = ROOT / "fixtures"


def r12(values):
    return [round(v, 12) for v in values]


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def base_doc():
    """一份最小合法夹具：2 用户、2 物品，各交互一个对角物品。"""
    return {
        "n_users": 2,
        "n_items": 2,
        "interactions": [[0, 0, 1.0], [1, 1, 2.0]],
        "method": "swing",
        "params": {"alpha": 1.0, "penalty": "none", "neighbors": 2, "min_common": 1},
        "targets": [0],
        "recommend": {"users": [0, 1], "topk": 2},
    }


class SwingFormulaTest(unittest.TestCase):
    def test_alpha_changes_score_and_unordered_pairs(self):
        """2 用户都点了 0、1 两件商品：唯一的无序用户对重叠数为 2，
        Swing(0,1) = 1/(alpha+2)；旧架子忽略 alpha 且按有序对双计。"""
        interactions = [[0, 0, 1], [0, 1, 1], [1, 0, 1], [1, 1, 1]]
        expected = {0: 0.5, 1: 1.0 / 3.0, 2: 0.25, 10: 1.0 / 12.0}
        previous = None
        for alpha, want in expected.items():
            doc = {
                "n_users": 2,
                "n_items": 2,
                "interactions": interactions,
                "method": "swing",
                "params": {"alpha": alpha, "neighbors": 2},
                "targets": [0],
            }
            report = evaluate(doc)
            scores = report["neighbors"][0]["scores"]
            self.assertEqual(report["neighbors"][0]["ids"], [1])
            self.assertAlmostEqual(scores[0], want, places=12)
            self.assertEqual(report["pairs"], 1)
            if previous is not None:
                self.assertNotAlmostEqual(scores[0], previous, places=6)
            previous = scores[0]

    def test_basic_fixture_hand_computed(self):
        """fixtures/basic.json 按 README 口径的手算结果（无序对 + alpha=1）。"""
        report = evaluate(load_fixture("basic.json"))
        self.assertEqual(report["pairs"], 2)
        self.assertEqual(
            [(n["item"], n["ids"], r12(n["scores"])) for n in report["neighbors"]],
            [
                (0, [1], [1.0]),
                (1, [0, 2], [1.0, round(1.0 / 3.0, 12)]),
            ],
        )
        self.assertEqual(
            [(r["user"], r["ids"], r12(r["scores"])) for r in report["recommendations"]],
            [
                (1, [2], [round(1.0 / 3.0, 12)]),
                (3, [0], [1.0]),
            ],
        )

    def test_swing_iuf_multiplies_both_users(self):
        """u0 活跃 3 件、u1 活跃 2 件；用户对 (u0,u1) 共同物品数为 2。
        iuf 得分 = w0*w1/(alpha+2)，两人各乘一次权重。"""
        interactions = [[0, 0, 1], [0, 1, 1], [0, 2, 1], [1, 0, 1], [1, 1, 1]]
        a = 1.0 / math.log(1 + 3)  # |I_u0| = 3
        b = 1.0 / math.log(1 + 2)  # |I_u1| = 2
        doc = {
            "n_users": 2,
            "n_items": 3,
            "interactions": interactions,
            "method": "swing",
            "params": {"alpha": 1, "penalty": "iuf", "neighbors": 3},
            "targets": [0],
        }
        graph = Graph({(u, i): 1.0 for u, i in [(e[0], e[1]) for e in interactions]},
                     "swing", {"alpha": 1.0, "penalty": "iuf", "neighbors": 3, "min_common": 1})
        self.assertAlmostEqual(graph.weight(0), a, places=12)
        self.assertAlmostEqual(graph.weight(1), b, places=12)
        score = evaluate(doc)["neighbors"][0]["scores"][0]
        self.assertAlmostEqual(score, a * b / 3.0, places=12)

        doc["params"]["penalty"] = "none"
        plain = evaluate(doc)["neighbors"][0]["scores"][0]
        self.assertAlmostEqual(plain, 1.0 / 3.0, places=12)
        self.assertLess(score, plain)  # 活跃度惩罚压低了高活跃用户的贡献

    def test_single_common_user_gives_zero_and_is_filtered(self):
        """物品 0、1 只有一个共同用户时，凑不出不同用户对，Swing 为 0，
        零分不得进入近邻列表，pairs 也不计。"""
        doc = {
            "n_users": 2,
            "n_items": 2,
            "interactions": [[0, 0, 1], [0, 1, 1], [1, 0, 1]],
            "method": "swing",
            "params": {"neighbors": 3},
            "targets": [0, 1],
        }
        report = evaluate(doc)
        self.assertEqual(report["pairs"], 0)
        self.assertEqual(report["neighbors"][0], {"item": 0, "ids": [], "scores": []})
        self.assertEqual(report["neighbors"][1], {"item": 1, "ids": [], "scores": []})

    def test_min_common_lower_bound(self):
        interactions = [[0, 0, 1], [0, 1, 1], [1, 0, 1], [1, 1, 1]]
        doc = {
            "n_users": 2,
            "n_items": 2,
            "interactions": interactions,
            "method": "swing",
            "params": {"neighbors": 2, "min_common": 2},
            "targets": [0],
        }
        report = evaluate(doc)
        self.assertEqual(report["neighbors"][0]["ids"], [1])
        self.assertEqual(report["pairs"], 1)

        doc["params"]["min_common"] = 3
        report = evaluate(doc)
        self.assertEqual(report["neighbors"][0]["ids"], [])
        self.assertEqual(report["pairs"], 0)

    def test_click_farm_accounts_are_downweighted(self):
        """三个刷单账号各点上百件商品时，iuf 必须显著压低其贡献，
        且权重随活跃度单调下降。"""
        n_items = 120
        interactions = []
        for farm in range(3):  # 刷单账号：每人点满 120 件
            for i in range(n_items):
                interactions.append([farm, i, 1])
        normal_sets = [range(0, 6), range(2, 8), range(0, 5), range(5, 10), range(0, 12, 2)]
        for k, items in enumerate(normal_sets):
            for i in items:
                interactions.append([3 + k, i, 1])

        def build(penalty):
            return {
                "n_users": 8,
                "n_items": n_items,
                "interactions": interactions,
                "method": "swing",
                "params": {"alpha": 1, "penalty": penalty, "neighbors": 5},
                "targets": [0, 1],
                "recommend": {"users": [3], "topk": 5},
            }

        none_report = evaluate(build("none"))
        iuf_report = evaluate(build("iuf"))
        none_scores = none_report["neighbors"][0]["scores"]
        iuf_scores = iuf_report["neighbors"][0]["scores"]
        self.assertTrue(all(0 < s < none_scores[k] for k, s in enumerate(iuf_scores)))

        ratings = {(u, i): 1.0 for u, i, _ in interactions}
        graph = Graph(ratings, "swing",
                      {"alpha": 1.0, "penalty": "iuf", "neighbors": 5, "min_common": 1})
        farm_w = graph.weight(0)
        normal_w = graph.weight(3)
        self.assertAlmostEqual(farm_w, 1.0 / math.log(1 + n_items), places=12)
        self.assertLess(farm_w, normal_w)


class AdjustedCosineTest(unittest.TestCase):
    def test_paper_formula_unweighted_exact(self):
        """手算（Sarwar 调整余弦）：
        物品0评分 [5,1,3]，均值3，中心化 [2,-2,0]；
        物品1评分 [5,2,4]，均值11/3，中心化 [4/3,-5/3,1/3]；
        sim = 6 / sqrt(8 * 14/3) = 0.9819805060619656。"""
        doc = {
            "n_users": 3,
            "n_items": 3,
            "interactions": [
                [0, 0, 5], [0, 1, 5], [0, 2, 1],
                [1, 0, 1], [1, 1, 2],
                [2, 0, 3], [2, 1, 4],
            ],
            "method": "adjusted_cosine",
            "params": {"penalty": "none", "neighbors": 3, "min_common": 1},
            "targets": [0],
        }
        score = evaluate(doc)["neighbors"][0]["scores"][0]
        self.assertAlmostEqual(score, 0.9819805060619656, places=12)

    def test_iuf_weights_numerator_and_both_norms(self):
        """同一数据开启 iuf：u0 活跃 3 件 w0=1/ln4=a，u1/u2 活跃 2 件
        w1=w2=1/ln3=b。按 README 逐用户加权后
        sim = (4a+5b) / sqrt((a+b)(16a+26b)) = 0.9811811823393338。
        若权重只乘分子（或完全不生效），数值都会不同。"""
        doc = {
            "n_users": 3,
            "n_items": 3,
            "interactions": [
                [0, 0, 5], [0, 1, 5], [0, 2, 1],
                [1, 0, 1], [1, 1, 2],
                [2, 0, 3], [2, 1, 4],
            ],
            "method": "adjusted_cosine",
            "params": {"penalty": "iuf", "neighbors": 3, "min_common": 1},
            "targets": [0],
        }
        report = evaluate(doc)
        self.assertEqual(report["neighbors"][0]["ids"], [1])
        score = report["neighbors"][0]["scores"][0]
        a = 1.0 / math.log(4)
        b = 1.0 / math.log(3)
        oracle = (4 * a + 5 * b) / math.sqrt((a + b) * (16 * a + 26 * b))
        self.assertAlmostEqual(score, oracle, places=12)
        self.assertAlmostEqual(score, 0.9811811823393338, places=12)
        # 与未加权结果确实不同，证明 penalty 被接线
        doc["params"]["penalty"] = "none"
        plain = evaluate(doc)["neighbors"][0]["scores"][0]
        self.assertNotAlmostEqual(score, plain, places=8)

    def test_negative_cosine_is_filtered_everywhere(self):
        """完全反相关的两物品 sim=-1：近邻、pairs、召回都不得出现负分。"""
        doc = {
            "n_users": 2,
            "n_items": 2,
            "interactions": [[0, 0, 5], [0, 1, 3], [1, 0, 3], [1, 1, 5]],
            "method": "adjusted_cosine",
            "params": {"neighbors": 3},
            "targets": [0, 1],
            "recommend": {"users": [0, 1], "topk": 3},
        }
        report = evaluate(doc)
        self.assertEqual(report["pairs"], 0)
        self.assertEqual(report["neighbors"], [
            {"item": 0, "ids": [], "scores": []},
            {"item": 1, "ids": [], "scores": []},
        ])
        self.assertEqual(report["recommendations"], [
            {"user": 0, "ids": [], "scores": []},
            {"user": 1, "ids": [], "scores": []},
        ])

    def test_zero_variance_item_scores_zero_and_filtered(self):
        """只有一个评分者的物品中心化平方和为 0，相似度按 0 处理并被过滤。"""
        doc = {
            "n_users": 2,
            "n_items": 2,
            "interactions": [[0, 0, 4], [0, 1, 5], [1, 0, 2]],
            "method": "adjusted_cosine",
            "params": {"neighbors": 3},
            "targets": [1],
        }
        report = evaluate(doc)
        # 物品1 只有 u0 评分；与物品0 的共同用户只有 u0，且物品1 中心化恒为 0
        self.assertEqual(report["neighbors"][0], {"item": 1, "ids": [], "scores": []})
        self.assertEqual(report["pairs"], 0)

    def test_clicks_fixture_golden(self):
        """fixtures/clicks.json（线上抽样评分样本）修复后的端到端黄金值。
        旧实现忽略 iuf、保留负分/零分、用全部相似度汇总，结果与此不同。"""
        report = evaluate(load_fixture("clicks.json"))
        self.assertEqual((report["method"], report["n_users"], report["n_items"]),
                         ("adjusted_cosine", 8, 7))
        self.assertEqual(report["pairs"], 8)
        self.assertEqual(
            [(n["item"], n["ids"], r12(n["scores"])) for n in report["neighbors"]],
            [
                (0, [1, 6], [0.329306259217, 0.007141908329]),
                (3, [6, 5, 2], [0.648629557044, 0.413687651499, 0.268509354794]),
                (6, [3, 4, 0], [0.648629557044, 0.201373750295, 0.007141908329]),
            ],
        )
        self.assertEqual(
            [(r["user"], r["ids"], r12(r["scores"])) for r in report["recommendations"]],
            [
                (0, [3, 6], [0.504902298508, 0.208515658624]),
                (5, [5, 0], [0.413687651499, 0.007141908329]),
            ],
        )
        # 所有输出分数都必须是正的有限数，且 JSON 可严格序列化
        for block in report["neighbors"] + report["recommendations"]:
            self.assertTrue(block["scores"])
            for score in block["scores"]:
                self.assertTrue(math.isfinite(score))
                self.assertGreater(round(score, 12), 0)
        json.dumps(report, allow_nan=False)


class RankingAndRecallTest(unittest.TestCase):
    def test_tie_breaks_by_smaller_id_and_truncates(self):
        """构造 4 个与物品0 相似度恰好都为 1 的候选（评分列相同），
        k=2 时必须按编号取 [1,2]，召回也只能用到截断后的 [1,2]。"""
        interactions = [[0, 0, 3]]  # 推荐用户 u0 只交互过物品 0
        for u, rating in [(1, 5), (2, 3), (3, 1)]:  # 骨干用户对所有物品固定评分
            for i in range(5):
                interactions.append([u, i, rating])
        doc = {
            "n_users": 4,
            "n_items": 5,
            "interactions": interactions,
            "method": "adjusted_cosine",
            "params": {"neighbors": 2, "min_common": 1},
            "targets": [0],
            "recommend": {"users": [0], "topk": 5},
        }
        report = evaluate(doc)
        self.assertEqual(report["pairs"], 10)
        self.assertEqual(report["neighbors"][0]["ids"], [1, 2])
        self.assertEqual(report["neighbors"][0]["scores"], [1.0, 1.0])
        self.assertEqual(report["recommendations"][0]["ids"], [1, 2])
        self.assertEqual(report["recommendations"][0]["scores"], [1.0, 1.0])

        doc["params"]["neighbors"] = 4
        report = evaluate(doc)
        self.assertEqual(report["neighbors"][0]["ids"], [1, 2, 3, 4])
        self.assertEqual(report["recommendations"][0]["ids"], [1, 2, 3, 4])

    def test_round12_equality_is_tie_and_tiny_positive_dropped(self):
        """排序/判正以 round(score,12) 为准：12 位小数相同的原始分按编号升序；
        四舍五入后为 0 的微小正分视为非正，丢弃。"""
        ranked = rank_positive([
            (2, 0.3333333333339),   # round12 = 0.333333333334
            (1, 0.3333333333331),   # round12 = 0.333333333333
            (3, 0.3333333333334),   # round12 = 0.333333333333，与 1 并列
            (4, 1e-13),             # round12 = 0 -> 丢弃
            (5, -0.5),
        ], limit=10)
        self.assertEqual([j for j, _ in ranked], [2, 1, 3])
        self.assertEqual(rank_positive([(9, 1e-13)], 5), [])
        self.assertEqual([j for j, _ in rank_positive([(9, 1e-12)], 5)], [9])

    def test_recall_sums_truncated_neighbors_and_skips_seen(self):
        """用桩 Graph 直接验证召回汇总：跨已交互物品累加、跳过已交互、
        按总分排序并应用 topk。"""

        class FakeGraph:
            user_items = {7: {10, 11}}

            def truncated_neighbors(self, item):
                return {
                    10: [(20, 1.0), (21, 0.4)],
                    11: [(20, 0.3), (22, 0.9)],
                }[item]

        from swingcf.engine import recall
        result = recall(FakeGraph(), [7], topk=5)[0]
        self.assertEqual(result["user"], 7)
        self.assertEqual(result["ids"], [20, 22, 21])
        self.assertAlmostEqual(result["scores"][0], 1.3, places=12)
        self.assertAlmostEqual(result["scores"][1], 0.9, places=12)
        self.assertAlmostEqual(result["scores"][2], 0.4, places=12)

        class SkipGraph:
            user_items = {0: {0, 1}}  # 用户已交互 0 和 1

            def truncated_neighbors(self, item):
                return {0: [(1, 0.9), (2, 0.2)], 1: [(3, 0.7)]}[item]

        result = recall(SkipGraph(), [0], topk=5)[0]
        self.assertEqual(result["ids"], [3, 2])  # 邻居 1 是已交互物品，跳过
        self.assertEqual(r12(result["scores"]), [0.7, 0.2])

    def test_user_without_interactions_gets_empty_recall(self):
        doc = base_doc()
        doc["n_users"] = 3
        doc["interactions"] = [[0, 0, 1.0], [1, 1, 2.0]]
        doc["recommend"] = {"users": [2], "topk": 3}
        report = evaluate(doc)
        self.assertEqual(report["recommendations"], [{"user": 2, "ids": [], "scores": []}])

    def test_targets_and_users_keep_order_and_duplicates(self):
        doc = load_fixture("clicks.json")
        doc["targets"] = [6, 0, 6]
        doc["recommend"]["users"] = [5, 0, 5]
        report = evaluate(doc)
        self.assertEqual([n["item"] for n in report["neighbors"]], [6, 0, 6])
        self.assertEqual([r["user"] for r in report["recommendations"]], [5, 0, 5])
        self.assertEqual(len(report["neighbors"]), 3)
        self.assertEqual(len(report["recommendations"]), 3)


class DeterminismTest(unittest.TestCase):
    def test_shuffled_interaction_order_produces_identical_report(self):
        rng = random.Random(20261208)
        for name in ("basic.json", "clicks.json"):
            doc = load_fixture(name)
            expected = evaluate(copy.deepcopy(doc))
            shuffled = copy.deepcopy(doc)
            rows = shuffled["interactions"]
            rng.shuffle(rows)
            self.assertEqual(evaluate(shuffled), expected)
            # 再打乱一次（不同顺序）仍然一致
            rng.shuffle(rows)
            self.assertEqual(evaluate(shuffled), expected)

    def test_random_fixtures_satisfy_report_invariants(self):
        rng = random.Random(147)
        for trial in range(20):
            n_users = rng.randint(1, 6)
            n_items = rng.randint(1, 8)
            k = rng.randint(1, 4)
            min_common = rng.randint(1, 3)
            rows = set()
            for _ in range(rng.randint(0, n_users * n_items)):
                rows.add((rng.randrange(n_users), rng.randrange(n_items)))
            interactions = [[u, i, rng.choice([1, 2, 3, 4, 5, -1.0])] for u, i in rows]
            rng.shuffle(interactions)
            doc = {
                "n_users": n_users,
                "n_items": n_items,
                "interactions": interactions,
                "method": rng.choice(["swing", "adjusted_cosine"]),
                "params": {
                    "alpha": rng.choice([0, 0.5, 1, 2]),
                    "penalty": rng.choice(["none", "iuf"]),
                    "neighbors": k,
                    "min_common": min_common,
                },
                "targets": [rng.randrange(n_items) for _ in range(rng.randint(0, 3))],
                "recommend": {
                    "users": [rng.randrange(n_users) for _ in range(rng.randint(0, 3))],
                    "topk": rng.randint(1, 4),
                },
            }
            first = evaluate(copy.deepcopy(doc))
            second = evaluate(copy.deepcopy(doc))
            self.assertEqual(first, second)
            for block in first["neighbors"]:
                self.assertLessEqual(len(block["ids"]), k)
                self.assertEqual(len(block["ids"]), len(set(block["ids"])))
                keys = [(-round(s, 12), j) for j, s in zip(block["ids"], block["scores"])]
                self.assertEqual(keys, sorted(keys))
                for s in block["scores"]:
                    self.assertGreater(round(s, 12), 0)
            seen_by_user = {}
            for u, i, _ in interactions:
                seen_by_user.setdefault(u, set()).add(i)
            for rec in first["recommendations"]:
                self.assertLessEqual(len(rec["ids"]), doc["recommend"]["topk"])
                self.assertEqual(len(rec["ids"]), len(set(rec["ids"])))
                seen = seen_by_user.get(rec["user"], set())
                self.assertTrue(all(j not in seen for j in rec["ids"]))
                keys = [(-round(s, 12), j) for j, s in zip(rec["ids"], rec["scores"])]
                self.assertEqual(keys, sorted(keys))


class ValidationTest(unittest.TestCase):
    def _expect_code(self, doc, code):
        with self.assertRaises(CFError) as ctx:
            evaluate(doc)
        self.assertEqual(str(ctx.exception), code, msg=f"doc={doc}")

    def test_top_level_shape(self):
        self._expect_code([], "BAD_FIXTURE")
        self._expect_code("x", "BAD_FIXTURE")
        self._expect_code({}, "BAD_INTERACTIONS")  # 缺 n_users/n_items

    def test_bad_dimensions_and_interactions(self):
        good = base_doc()
        variants = [
            {"n_users": 0}, {"n_users": -1}, {"n_users": "2"}, {"n_users": True},
            {"n_items": 0}, {"n_items": 1.0}, {"n_items": False},
            {"interactions": {}}, {"interactions": "x"},
            {"interactions": [[0, 0]]}, {"interactions": [[0, 0, 1, 2]]},
            {"interactions": [[2, 0, 1]]}, {"interactions": [[0, 2, 1]]},
            {"interactions": [[-1, 0, 1]]}, {"interactions": [[0, -1, 1]]},
            {"interactions": [[0, 0, float("nan")]]},
            {"interactions": [[0, 0, float("inf")]]},
            {"interactions": [[0, 0, "5"]]},
            {"interactions": [[0, 0, True]]},
            {"interactions": [[0, 0, 1], [0, 0, 2]]},  # 重复 (u,i)
        ]
        for patch in variants:
            doc = copy.deepcopy(good)
            doc.update(patch)
            self._expect_code(doc, "BAD_INTERACTIONS")

    def test_bad_method(self):
        doc = base_doc()
        doc["method"] = "knn"
        self._expect_code(doc, "BAD_METHOD")
        doc["method"] = None
        self._expect_code(doc, "BAD_METHOD")

    def test_bad_params(self):
        good_params = {"alpha": 1, "penalty": "none", "neighbors": 2, "min_common": 1}
        bad_params = [
            None, [], "x",
            {"neighbors": 2, "alpha": -1},
            {"neighbors": 2, "alpha": -0.01},
            {"neighbors": 2, "alpha": "1"},
            {"neighbors": 2, "alpha": True},
            {"neighbors": 2, "alpha": float("nan")},
            {"neighbors": 2, "penalty": "iuf2"},
            {"neighbors": 2, "penalty": None},
            {"penalty": "none"},               # 缺 neighbors
            {"neighbors": 0},
            {"neighbors": -3},
            {"neighbors": 1.5},
            {"neighbors": "2"},
            {"neighbors": True},
            {"neighbors": 2, "min_common": 0},
            {"neighbors": 2, "min_common": 1.0},
            {"neighbors": 2, "min_common": False},
        ]
        for params in bad_params:
            doc = base_doc()
            doc["params"] = params
            self._expect_code(doc, "BAD_PARAMS")
        # 合法参数（含 alpha=0、iuf、min_common 大值）不应报错
        for params in [
            dict(good_params),
            {"alpha": 0, "neighbors": 1},
            {"alpha": 2.5, "penalty": "iuf", "neighbors": 10, "min_common": 5},
        ]:
            doc = base_doc()
            doc["params"] = params
            evaluate(doc)

    def test_bad_query(self):
        good = base_doc()
        variants = [
            {"targets": "0"}, {"targets": [2]}, {"targets": [-1]},
            {"targets": [0, "1"]}, {"targets": [True]},
            {"recommend": []}, {"recommend": "x"},
            {"recommend": {"topk": 2}},                    # 缺 users
            {"recommend": {"users": [0]}},                # 缺 topk
            {"recommend": {"users": [0], "topk": 0}},
            {"recommend": {"users": [0], "topk": -1}},
            {"recommend": {"users": [0], "topk": 1.5}},
            {"recommend": {"users": [0], "topk": True}},
            {"recommend": {"users": "0", "topk": 2}},
            {"recommend": {"users": [2], "topk": 2}},
            {"recommend": {"users": [-1], "topk": 2}},
            {"recommend": {"users": [True], "topk": 2}},
        ]
        for patch in variants:
            doc = copy.deepcopy(good)
            doc.update(patch)
            self._expect_code(doc, "BAD_QUERY")

    def test_error_codes_are_stable_strings(self):
        from swingcf import engine
        self.assertEqual(ROUND_DIGITS, 12)
        self.assertTrue(issubclass(CFError, ValueError))
        self.assertIs(engine.CFError, CFError)


if __name__ == "__main__":
    unittest.main(verbosity=2)
