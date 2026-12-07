import subprocess, sys, unittest  # noqa: E401
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pucttree import run_file  # noqa: E402


class BasicTests(unittest.TestCase):
    def test_basic_fixture_best_action(self):
        report = run_file(str(ROOT / "fixtures" / "basic_pucttree.json"))
        self.assertEqual(report["best_path"], ["q", "a", "a1"])
        self.assertEqual(len(report["waves"]), 9)
        self.assertEqual({n["id"]: n["visits"] for n in report["nodes"]}["q"], 9)

    def test_missing_argument_exits_2(self):
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "pucttree_check.py")], capture_output=True)
        self.assertEqual(proc.returncode, 2)
