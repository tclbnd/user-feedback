"""swingcf_check.py 命令行的离线集成测试。

保持原有用法 `python3 swingcf_check.py <fixture.json>` 不变，覆盖：
- 两个内置夹具的端到端报告与退出码；
- 单行 JSON 输出、重复运行与打乱交互顺序后的字节级一致性；
- 数据错误输出 {"error":{"code": ...}} 且退出 1；
- 用法错误（缺少/多余参数）退出 2。
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "swingcf_check.py"
FIXTURES = ROOT / "fixtures"


def run_cli(fixture_path, *extra):
    proc = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), str(fixture_path), *extra],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    return proc


def write_fixture(payload, suffix=".json"):
    """在仓库内临时目录写夹具，返回 (路径, 清理函数)。"""
    tmp_dir = Path(tempfile.mkdtemp(prefix="swingcf_test_", dir=str(ROOT)))
    path = tmp_dir / f"fixture{suffix}"
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def cleanup():
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return path, cleanup


class CliReportTest(unittest.TestCase):
    def test_clicks_cli_golden(self):
        proc = run_cli(FIXTURES / "clicks.json")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 1, msg="报告必须是单行 JSON")
        report = json.loads(lines[0])
        self.assertEqual(report["method"], "adjusted_cosine")
        self.assertEqual(report["pairs"], 8)
        self.assertEqual([n["item"] for n in report["neighbors"]], [0, 3, 6])
        self.assertEqual([n["ids"] for n in report["neighbors"]], [[1, 6], [6, 5, 2], [3, 4, 0]])
        self.assertEqual(
            [r["ids"] for r in report["recommendations"]],
            [[3, 6], [5, 0]],
        )
        # 负分/零分商品不得出现在近邻或召回里
        for block in report["neighbors"] + report["recommendations"]:
            self.assertTrue(all(round(s, 12) > 0 for s in block["scores"]))

    def test_basic_cli_corrected_values(self):
        proc = run_cli(FIXTURES / "basic.json")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["pairs"], 2)
        self.assertEqual(
            [(n["item"], n["ids"]) for n in report["neighbors"]],
            [(0, [1]), (1, [0, 2])],
        )
        self.assertAlmostEqual(report["neighbors"][1]["scores"][1], 1.0 / 3.0, places=12)
        self.assertEqual(
            [(r["user"], r["ids"]) for r in report["recommendations"]],
            [(1, [2]), (3, [0])],
        )

    def test_output_is_deterministic_across_runs_and_order(self):
        proc1 = run_cli(FIXTURES / "clicks.json")
        proc2 = run_cli(FIXTURES / "clicks.json")
        self.assertEqual(proc1.returncode, 0)
        self.assertEqual(proc1.stdout, proc2.stdout)

        doc = json.loads((FIXTURES / "clicks.json").read_text(encoding="utf-8"))
        import random
        shuffled = [row[:] for row in doc["interactions"]]
        random.Random(7).shuffle(shuffled)
        doc["interactions"] = shuffled
        path, cleanup = write_fixture(doc)
        self.addCleanup(cleanup)
        proc3 = run_cli(path)
        self.assertEqual(proc3.returncode, 0, msg=proc3.stderr)
        self.assertEqual(json.loads(proc3.stdout), json.loads(proc1.stdout))


class CliErrorTest(unittest.TestCase):
    def assert_error(self, payload_or_text, code, raw=False):
        path, cleanup = write_fixture(payload_or_text)
        self.addCleanup(cleanup)
        proc = run_cli(path)
        self.assertEqual(proc.returncode, 1, msg=proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"error": {"code": code}})

    def test_missing_fixture_file(self):
        proc = run_cli(ROOT / "fixtures" / "does_not_exist.json")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout), {"error": {"code": "BAD_FIXTURE"}})

    def test_invalid_json_is_bad_fixture(self):
        self.assert_error("{not valid json", "BAD_FIXTURE")

    def test_nan_token_is_bad_fixture(self):
        text = (
            '{"n_users":1,"n_items":1,'
            '"interactions":[[0,0,NaN]],"method":"swing",'
            '"params":{"neighbors":1}}'
        )
        self.assert_error(text, "BAD_FIXTURE")

    def test_duplicate_interaction_is_bad_interactions(self):
        doc = {
            "n_users": 1,
            "n_items": 1,
            "interactions": [[0, 0, 1], [0, 0, 2]],
            "method": "swing",
            "params": {"neighbors": 1},
        }
        self.assert_error(doc, "BAD_INTERACTIONS")

    def test_bad_method_is_bad_method(self):
        doc = {
            "n_users": 1,
            "n_items": 1,
            "interactions": [[0, 0, 1]],
            "method": "cosine",
            "params": {"neighbors": 1},
        }
        self.assert_error(doc, "BAD_METHOD")

    def test_bad_params_is_bad_params(self):
        doc = {
            "n_users": 1,
            "n_items": 1,
            "interactions": [[0, 0, 1]],
            "method": "swing",
            "params": {"alpha": -2, "neighbors": 1},
        }
        self.assert_error(doc, "BAD_PARAMS")

    def test_bad_query_is_bad_query(self):
        doc = {
            "n_users": 1,
            "n_items": 1,
            "interactions": [[0, 0, 1]],
            "method": "swing",
            "params": {"neighbors": 1},
            "recommend": {"users": [9], "topk": 1},
        }
        self.assert_error(doc, "BAD_QUERY")

    def test_usage_errors_exit_2(self):
        no_args = subprocess.run(
            [sys.executable, "-B", str(SCRIPT)],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        self.assertEqual(no_args.returncode, 2)

        extra_args = run_cli(FIXTURES / "basic.json", "unexpected")
        self.assertEqual(extra_args.returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
