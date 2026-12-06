# -*- coding: utf-8 -*-
"""制度问答回放的中文回归测试。

复核人员可以直接运行本文件，重复核对同一份证据包结果::

    python3 -m unittest tests.test_replay_regression -v
    # 或
    python3 tests/test_replay_regression.py

覆盖三件事：

1. 以仓库自带回放材料 ``fixtures/basic_graphrag.json`` 为起点，断言多跳局部
   检索不再只返回查询的直接相邻条目（第 1173 条、医疗费/误工费概念在两跳外
   仍应被找到），且被额度跳过的条目以 ``kind:id`` 保留可追查标识；
2. 对新增的中文制度回放 ``fixtures/institution_replay.json`` 冻结完整黄金
   结果（实体分数/跳数、证据顺序、UTF-8 字节占用、跳过清单与中文原文），
   复核人员每次运行都应得到逐字一致的结果；
3. 端到端核对命令行入口 ``graphrag_check.py`` 的输出与退出码。
"""
import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from graphrag.engine import KIND_ORDER, evaluate_case, read_report, text_tokens  # noqa: E402
import graphrag_check  # noqa: E402

FIXTURES = ROOT / "fixtures"
SKIP_ID_RE = re.compile(r"^(entity|relation|community|chunk):[A-Za-z0-9_]+$")

#: iq1 的冻结黄金结果（由 graphrag 引擎按 README 契约生成并人工核对）。
#: 预算 950 UTF-8 字节：两跳外的《第9条》原文（leave_carryover）已进入证据
#: 包；考勤分支的长原文与概念因额度不足进入 skipped，标识可回溯到 fixture。
EXPECTED_IQ1 = {
    "id": "iq1",
    "entities": [
        {"id": "leave_days", "hops": 0, "score": 1.0},
        {"id": "annual_leave", "hops": 1, "score": 0.8},
        {"id": "leave_carryover", "hops": 2, "score": 0.544},
        {"id": "leave_pay", "hops": 3, "score": 0.41344},
        {"id": "attendance", "hops": 1, "score": 0.4},
        {"id": "punch", "hops": 2, "score": 0.288},
    ],
    "context": [
        {"kind": "community", "id": "ic1", "priority": 9.0, "tokens": 36,
         "truncated": False, "text": "年休假天数分档与未休补偿"},
        {"kind": "community", "id": "ic2", "priority": 6.0, "tokens": 27,
         "truncated": False, "text": "日常考勤与打卡管理"},
        {"kind": "entity", "id": "leave_days", "priority": 1.0, "tokens": 189,
         "truncated": False,
         "text": "《员工考勤与休假管理制度》第8条：职工累计工作已满1年不满10年的，年休假5天；已满10年不满20年的，年休假10天；已满20年的，年休假15天。"},
        {"kind": "relation", "id": "lr1", "priority": 1.0, "tokens": 49,
         "truncated": False, "text": "第8条按累计工龄分档确定年休假天数"},
        {"kind": "chunk", "id": "ik1", "priority": 1.0, "tokens": 230,
         "truncated": False,
         "text": "复核回放原文：职工累计工作已满1年不满10年的，年休假5天；单位确因工作需要不能安排年休假的，经本人同意可不安排，对应休未休天数按日工资收入的300%支付工资报酬。"},
        {"kind": "relation", "id": "lr5", "priority": 0.95, "tokens": 46,
         "truncated": False, "text": "应休未休年假按日工资300%支付报酬"},
        {"kind": "relation", "id": "lr4", "priority": 0.9, "tokens": 36,
         "truncated": False, "text": "打卡是日常考勤的基本方式"},
        {"kind": "relation", "id": "lr2", "priority": 0.85, "tokens": 37,
         "truncated": False, "text": "年休假未休完的处理见第9条"},
        {"kind": "entity", "id": "annual_leave", "priority": 0.8, "tokens": 9,
         "truncated": False, "text": "年休假"},
        {"kind": "entity", "id": "leave_carryover", "priority": 0.544, "tokens": 215,
         "truncated": False,
         "text": "《员工考勤与休假管理制度》第9条：单位因工作需要不能安排职工休年休假的，经职工本人同意，可以不安排；对应休未休的天数，按日工资收入的300%支付报酬。"},
        {"kind": "relation", "id": "lr3", "priority": 0.5, "tokens": 42,
         "truncated": False, "text": "考勤记录是核定休假资格的依据"},
        {"kind": "entity", "id": "leave_pay", "priority": 0.41344, "tokens": 27,
         "truncated": False, "text": "未休年休假工资报酬"},
    ],
    "used_tokens": 943,
    "skipped": ["entity:attendance", "chunk:ik2", "entity:punch"],
}

#: iq2 是小额度 + 一跳 + 0 级社区的复核切片：引用关系原文优先于长条款
#: 进入证据包，长条款与回放块被跳过但保留标识。
EXPECTED_IQ2 = {
    "id": "iq2",
    "entities": [
        {"id": "annual_leave", "hops": 0, "score": 1.0},
        {"id": "leave_days", "hops": 1, "score": 0.8},
        {"id": "leave_carryover", "hops": 1, "score": 0.68},
    ],
    "context_ids": [
        ("community", "ic0", 5.0, 33),
        ("entity", "annual_leave", 1.0, 9),
        ("relation", "lr1", 1.0, 49),
        ("relation", "lr2", 0.85, 37),
    ],
    "used_tokens": 128,
    "skipped": ["entity:leave_days", "chunk:ik1", "entity:leave_carryover"],
}


def load_case(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def replay(name):
    return evaluate_case(load_case(name))


def id_text_index(doc):
    """把回放材料里所有可追查条目建成 ``kind:id -> 中文原文`` 索引。"""
    index = {}
    for entity in doc["entities"]:
        index[f"entity:{entity['id']}"] = entity["text"]
    for relation in doc["relations"]:
        index[f"relation:{relation['id']}"] = relation["text"]
    for community in doc["communities"]:
        index[f"community:{community['id']}"] = community["text"]
    for chunk in doc["chunks"]:
        index[f"chunk:{chunk['id']}"] = chunk["text"]
    return index


class InstitutionReplayGoldenTest(unittest.TestCase):
    """新增的中文制度问答回放：逐字冻结同一份证据包。"""

    @classmethod
    def setUpClass(cls):
        cls.doc = load_case("institution_replay.json")
        cls.report = evaluate_case(cls.doc)
        cls.queries = {q["id"]: q for q in cls.report["queries"]}
        cls.texts = id_text_index(cls.doc)

    def test_report_is_valid(self):
        self.assertTrue(self.report["valid"])
        self.assertIsNone(self.report["error"])
        self.assertEqual(self.report["name"], "institution_replay")

    def test_iq1_matches_frozen_golden_result(self):
        self.assertEqual(self.queries["iq1"], EXPECTED_IQ1)

    def test_iq1_delivers_two_hop_chinese_original(self):
        # 回归核心：旧回放只能看到与种子直接相邻的条目，两跳外的《第9条》
        # （“未休年休假如何处理”的支撑原文）现在必须被检索并交付生成端。
        iq1 = self.queries["iq1"]
        rows = {e["id"]: e for e in iq1["entities"]}
        self.assertEqual(rows["leave_carryover"],
                         {"id": "leave_carryover", "hops": 2, "score": 0.544})
        self.assertIn("entity:leave_carryover",
                      [f"{c['kind']}:{c['id']}" for c in iq1["context"]])
        delivered = {f"{c['kind']}:{c['id']}": c["text"] for c in iq1["context"]}
        self.assertIn("第9条", delivered["entity:leave_carryover"])
        self.assertIn("300%", delivered["entity:leave_carryover"])
        # 引用关系原文同样在包内，复核人员可沿 lr2 找到第9条。
        self.assertEqual(delivered["relation:lr2"], "年休假未休完的处理见第9条")

    def test_iq1_skipped_markers_are_traceable_to_chinese_source(self):
        iq1 = self.queries["iq1"]
        self.assertEqual(iq1["skipped"], EXPECTED_IQ1["skipped"])
        for marker in iq1["skipped"]:
            self.assertRegex(marker, SKIP_ID_RE)
            # 每个被额度挡下的条目都能凭 kind:id 回到回放材料中的中文原文。
            self.assertIn(marker, self.texts)
            self.assertTrue(self.texts[marker].strip())
        self.assertEqual(self.texts["entity:attendance"],
                         "《员工考勤与休假管理制度》第5条：员工应按规定打卡考勤，"
                         "迟到、早退按考勤细则处理。")

    def test_iq2_tight_budget_slice(self):
        q = self.queries["iq2"]
        self.assertEqual(q["entities"], EXPECTED_IQ2["entities"])
        self.assertEqual(q["used_tokens"], EXPECTED_IQ2["used_tokens"])
        self.assertEqual(q["skipped"], EXPECTED_IQ2["skipped"])
        actual = [(c["kind"], c["id"], c["priority"], c["tokens"]) for c in q["context"]]
        self.assertEqual(actual, EXPECTED_IQ2["context_ids"])
        # 小额度下引用链原文仍然保留，且全部为中文可读内容。
        joined = "".join(c["text"] for c in q["context"])
        self.assertIn("年休假", joined)
        self.assertIn("第9条", joined)
        for marker in q["skipped"]:
            self.assertIn(marker, self.texts)

    def test_utf8_byte_occupancy_and_ordering_contract(self):
        budget_by_id = {q["id"]: q["budget"] for q in self.doc["queries"]}
        for query in self.report["queries"]:
            used = 0
            for evidence in query["context"]:
                self.assertEqual(evidence["tokens"],
                                 text_tokens(evidence["text"]))
                self.assertEqual(evidence["truncated"], False)
                used += evidence["tokens"]
            self.assertEqual(query["used_tokens"], used)
            self.assertLessEqual(query["used_tokens"], budget_by_id[query["id"]])
            # 实体排序：分数降序、跳数升序、ID 升序。
            entity_keys = [(-e["score"], e["hops"], e["id"]) for e in query["entities"]]
            self.assertEqual(entity_keys, sorted(entity_keys))
            # 证据排序：优先级降序，同类按 entity/relation/community/chunk、ID 升序。
            evidence_keys = [
                (-c["priority"], KIND_ORDER[c["kind"]], c["id"])
                for c in query["context"]
            ]
            self.assertEqual(evidence_keys, sorted(evidence_keys))
            for marker in query["skipped"]:
                self.assertRegex(marker, SKIP_ID_RE)
        # 中文字符按 UTF-8 计 3 字节，而不是按字符数计 1。
        self.assertEqual(text_tokens("年休假"), 9)


class BasicReplayMultiHopRegressionTest(unittest.TestCase):
    """以仓库自带的民法典回放材料为起点，锁定多跳检索修复。"""

    @classmethod
    def setUpClass(cls):
        cls.report = replay("basic_graphrag.json")
        cls.doc = load_case("basic_graphrag.json")
        cls.q1 = cls.report["queries"][0]
        cls.q2 = cls.report["queries"][1]
        cls.texts = id_text_index(cls.doc)

    def test_q1_reaches_beyond_direct_neighbours(self):
        rows = {e["id"]: e for e in self.q1["entities"]}
        # 旧回放只到 art1165 的直接邻居 fault / art1179；修复后两跳条目齐全。
        self.assertEqual(rows["art1165"], {"id": "art1165", "hops": 0, "score": 1.0})
        self.assertEqual(rows["fault"]["hops"], 1)
        self.assertEqual(rows["art1179"]["hops"], 1)
        self.assertEqual(rows["art1173"], {"id": "art1173", "hops": 2, "score": 0.8})
        self.assertEqual(rows["medical"], {"id": "medical", "hops": 2, "score": 0.54})
        self.assertEqual(rows["lostwage"], {"id": "lostwage", "hops": 2, "score": 0.54})
        # 顺序遵循分数降序、跳数升序、ID 升序。
        self.assertEqual([e["id"] for e in self.q1["entities"]],
                         ["art1165", "fault", "art1173", "art1179", "lostwage", "medical"])

    def test_q1_chinese_original_chain_is_traceable(self):
        # 两跳条款的中文原文存在于回放材料中；若因额度未进包，也必须以
        # entity:art1173 之类的标识出现在 skipped，供复核人员回溯。
        self.assertIn("民法典第1173条", self.texts["entity:art1173"])
        delivered = {f"{c['kind']}:{c['id']}" for c in self.q1["context"]}
        deferred = set(self.q1["skipped"])
        self.assertTrue("entity:art1173" in delivered or "entity:art1173" in deferred)
        # 种子原文始终是可核对的中文原文。
        seed = next(c for c in self.q1["context"] if c["id"] == "art1165")
        self.assertIn("应当承担侵权责任", seed["text"])

    def test_q2_respects_max_hops_one(self):
        # q2 显式 max_hops=1：种子 medical 只能到达直接邻居 art1179，
        # art1179 的下游 lostwage 不得被拉入实体列表。
        self.assertEqual([e["id"] for e in self.q2["entities"]],
                         ["medical", "art1179"])
        self.assertLessEqual(self.q2["used_tokens"], 40)
        self.assertEqual(self.q2["used_tokens"],
                         sum(c["tokens"] for c in self.q2["context"]))

    def test_all_basic_queries_keep_traceable_markers(self):
        for query in self.report["queries"]:
            for marker in query["skipped"]:
                self.assertRegex(marker, SKIP_ID_RE)
                self.assertIn(marker, self.texts)


class CliReplayRegressionTest(unittest.TestCase):
    """命令行回放入口的端到端核对（供复核人员重复执行同一命令）。"""

    def _run_cli(self, *argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = graphrag_check.main(list(argv))
        return rc, stdout.getvalue(), stderr.getvalue()

    def test_cli_institution_replay_json(self):
        rc, out, err = self._run_cli(str(FIXTURES / "institution_replay.json"))
        self.assertEqual(rc, 0, msg=err)
        reports = json.loads(out)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["file"], "institution_replay.json")
        self.assertTrue(report["valid"])
        # stdout 为 ensure_ascii=False 的 JSON，中文原文可直接核对。
        self.assertIn("年休假5天", out)
        self.assertIn("未休年休假工资报酬", out)

    def test_cli_no_arguments_returns_2(self):
        rc, _out, err = self._run_cli()
        self.assertEqual(rc, 2)
        self.assertIn("usage", err)

    def test_cli_invalid_fixture_returns_1_and_null_queries(self):
        rc, out, _err = self._run_cli(str(FIXTURES / "invalid_graphrag.json"))
        self.assertEqual(rc, 1)
        report = json.loads(out)[0]
        self.assertFalse(report["valid"])
        self.assertIsNone(report["queries"])
        self.assertIn("unknown entity", report["error"])

    def test_cli_missing_file_returns_1(self):
        rc, out, _err = self._run_cli(str(FIXTURES / "does_not_exist.json"))
        self.assertEqual(rc, 1)
        report = json.loads(out)[0]
        self.assertFalse(report["valid"])
        self.assertIsNone(report["queries"])

    def test_cli_input_order_preserved_across_files(self):
        rc, out, _err = self._run_cli(
            str(FIXTURES / "institution_replay.json"),
            str(FIXTURES / "invalid_graphrag.json"),
        )
        self.assertEqual(rc, 1)
        reports = json.loads(out)
        self.assertEqual([r["file"] for r in reports],
                         ["institution_replay.json", "invalid_graphrag.json"])
        self.assertTrue(reports[0]["valid"])
        self.assertFalse(reports[1]["valid"])

    def test_read_report_helper(self):
        report = read_report(FIXTURES / "institution_replay.json")
        self.assertTrue(report["valid"])
        self.assertEqual(len(report["queries"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
