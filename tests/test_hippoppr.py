import subprocess, sys, unittest  # noqa: E401
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hippoppr import run_file  # noqa: E402


class BasicTests(unittest.TestCase):
    def test_basic_fixture_ranks_notes_first(self):
        report = run_file(str(ROOT / "fixtures" / "basic_hippoppr.json"))
        self.assertTrue(report["converged"])
        self.assertEqual([row["doc_id"] for row in report["results"]], ["p_notes", "p_byron", "p_engine"])

    def test_missing_argument_exits_2(self):
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "hippoppr_check.py")], capture_output=True)
        self.assertEqual(proc.returncode, 2)
