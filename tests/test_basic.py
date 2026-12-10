import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Arithmetic(unittest.TestCase):
    executable = ROOT / "earley"

    def parse(self, case):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path = Path(folder) / "case.txt"
            path.write_text(case, encoding="utf-8")
            proc = subprocess.run([self.executable, "run", path], text=True,
                                  capture_output=True, timeout=5)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        return json.loads(proc.stdout)

    def test_arithmetic(self):
        case = (ROOT / "examples/arithmetic.txt").read_text(encoding="utf-8")
        result = self.parse(case)
        self.assertTrue(result["accepted"])
        self.assertEqual(result["error_pos"], 3)
        self.assertEqual(result["count_mod"], 1)
        self.assertEqual(result["depth"], 2)
        self.assertEqual(result["tree"], [
            {"rule": 2, "children": []}, {"rule": 0, "children": [0, 0]},
        ])

    def test_chunking(self):
        grammar = "START Expr\nExpr -> name + name\n"
        self.assertEqual(self.parse(grammar + "FEED name + name\nEND\n"),
                         self.parse(grammar + "FEED name\nFEED\nFEED +\nFEED name\nEND\n"))

    def test_unknown_word(self):
        result = self.parse("START Expr\nExpr -> name + name\nFEED name wrong name\nEND\n")
        self.assertFalse(result["accepted"])
        self.assertEqual(result["error_pos"], 1)
        self.assertEqual(result["count_sat"], 0)
        self.assertIsNone(result["digest"])


if __name__ == "__main__":
    unittest.main()
