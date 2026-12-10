import unittest

from test_basic import run_case


class AddressCases(unittest.TestCase):
    def test_repeated_lookup_and_delete(self):
        commands = "PUT 61 1\nGET 61\nDEL 61\nSCAN 61 62\n" * 80
        result = run_case(commands, "artree_asan")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout.splitlines(), ["OK", "VALUE 1", "DELETED", "ROWS"] * 80)
