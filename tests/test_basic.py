import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def run_ops(source, binary="spgemm"):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "input.ops"
        path.write_text(source, encoding="utf-8")
        return subprocess.run(
            [str(ROOT / binary), "run", str(path)], cwd=ROOT, text=True,
            capture_output=True, timeout=15,
        )


class BasicTests(unittest.TestCase):
    def results(self, source):
        proc = run_ops(source)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_rectangular_product(self):
        [out] = self.results(
            "CSR A 2 2 4\n0 2 4\n0 1 0 1\n1 2 3 4\n"
            "CSR B 2 3 6\n0 3 6\n0 1 2 0 1 2\n5 6 7 8 9 10\n"
            "MUL P A B 2\n"
        )
        self.assertEqual(out["row_ptr"], [0, 3, 6])
        self.assertEqual(out["col_idx"], [0, 1, 2, 0, 1, 2])
        self.assertEqual(out["values"], [21, 24, 27, 47, 54, 61])

    def test_transpose_and_chain(self):
        transposed, chained = self.results(
            "CSR A 2 2 2 0 1 2 0 1 2 3\n"
            "CSR B 2 2 2 0 1 2 0 1 4 5\n"
            "TRANSPOSE T A\nCHAIN_MUL P A T B 1\n"
        )
        self.assertEqual(transposed["values"], [2, 3])
        self.assertEqual(chained["col_idx"], [0, 1])
        self.assertEqual(chained["values"], [16, 45])
