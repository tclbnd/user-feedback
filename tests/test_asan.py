import json
import unittest

from test_basic import SQUARE, execute


class Sanitized(unittest.TestCase):
    def run_case(self, body):
        p = execute("./elasto2d_asan", body)
        self.assertNotIn("Sanitizer", p.stderr)
        self.assertNotIn("runtime error:", p.stderr)
        return p

    def test_native_square(self):
        p = self.run_case(SQUARE)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertAlmostEqual(json.loads(p.stdout)["heat"]["values"][-1], 1)

    def test_truncated_input(self):
        p = self.run_case(SQUARE.replace("ROBIN 0\nEND", "ROBIN 1\n0 1 T 3"))
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(p.stdout, "")

    def test_invalid_node_index(self):
        p = self.run_case(SQUARE.replace("0 1 4 0", "0 1 5 0"))
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(p.stdout, "")


if __name__ == "__main__":
    unittest.main()
