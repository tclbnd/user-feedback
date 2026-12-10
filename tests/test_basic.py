import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def invoke(binary, source, k, emit=False):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "program.ir"
        path.write_text(source, encoding="utf-8")
        args = [str(ROOT / binary), "run", str(path), "--k", str(k)]
        if emit:
            args.append("--emit")
        return subprocess.run(args, text=True, capture_output=True, timeout=10)


class BasicTests(unittest.TestCase):
    def test_two_word_sum(self):
        proc = invoke("regalloc", """
            BLOCK entry
            CONST x 19
            CONST y 23
            ADD answer x y
            PRINT answer
            RET answer
        """, 3)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["allocated"], {"outputs": [42], "return": 42})
        self.assertTrue(data["equivalent"])
        self.assertTrue(data["conflict_free"])
        self.assertEqual(data["spills"], 0)

    def test_straight_line_copies(self):
        proc = invoke("regalloc", """
            INPUT R1 -1
            BLOCK start
            MOV v R1
            MOV R0 v
            RET R0
        """, 2, emit=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["original"]["return"], (1 << 64) - 1)
        self.assertEqual(data["moves_before"], 2)
        self.assertGreaterEqual(data["moves_removed"], 1)
        self.assertIn("RET R0", data["allocated_ir"])

    def test_unresolved_jump(self):
        proc = invoke("regalloc", "BLOCK start\nJMP missing\n", 4)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown target", proc.stderr)


if __name__ == "__main__":
    unittest.main()
