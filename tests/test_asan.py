import json
import os
from pathlib import Path
import unittest

from test_basic import run_spec


BINARY = Path(__file__).resolve().parents[1] / "egraph_asan"
ENV = dict(os.environ, ASAN_OPTIONS="halt_on_error=1:abort_on_error=1",
           UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1")


class SanitizerTests(unittest.TestCase):
    def test_wrapping_and_unsigned_operations(self):
        result = run_spec(BINARY, """
expr (add 18446744073709551615 8)
expr (shl 1 127)
expr (udiv 7 0)
expr (urem 18446744073709551615 16)
""", ENV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual([r["expression"] for r in json.loads(result.stdout)["results"]],
                         ["7", "9223372036854775808", "0", "15"])

    def test_unbound_variable(self):
        result = run_spec(BINARY, "rule (add ?x 0) <-> ?y\nexpr 0\n", ENV)
        self.assertEqual(result.returncode, 2)
        self.assertIn("unbound pattern variable", result.stderr)
        self.assertNotIn("Sanitizer", result.stderr)


if __name__ == "__main__":
    unittest.main()
