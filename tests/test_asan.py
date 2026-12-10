import json
import unittest

from test_basic import run_ops


class SanitizedTests(unittest.TestCase):
    def test_empty_inner_dimension(self):
        proc = run_ops(
            "CSR A 3 0 0 0 0 0 0\nCSR B 0 8 0 0\nMUL C A B 4\n",
            "spgemm_asan",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        out = json.loads(proc.stdout)
        self.assertEqual((out["rows"], out["cols"], out["row_ptr"]), (3, 8, [0, 0, 0, 0]))

    def test_invalid_column(self):
        proc = run_ops("CSR A 1 2 1 0 1 2 4\n", "spgemm_asan")
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("column", proc.stderr)
        self.assertNotIn("Sanitizer", proc.stderr)
        self.assertNotIn("runtime error:", proc.stderr)
