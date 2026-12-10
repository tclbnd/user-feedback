import json
import unittest

from test_basic import invoke


class SanitizerTests(unittest.TestCase):
    def test_word_edge_arithmetic(self):
        proc = invoke("regalloc_asan", """
            INPUT R1 0xffffffffffffffff
            BLOCK entry
            CONST n 127
            SHL shifted R1 n
            MUL product shifted R1
            ADD wrapped product product
            PRINT shifted
            PRINT product
            RET wrapped
        """, 4, emit=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(json.loads(proc.stdout)["allocated"],
                         {"outputs": [1 << 63, 1 << 63], "return": 0})

    def test_out_of_range_physical_name(self):
        proc = invoke("regalloc_asan", "BLOCK start\nCONST R4 9\nRET R4\n", 4)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("unavailable register", proc.stderr)
        self.assertNotIn("Sanitizer", proc.stderr)
        self.assertNotIn("runtime error", proc.stderr)


if __name__ == "__main__":
    unittest.main()
