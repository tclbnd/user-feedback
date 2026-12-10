import json
import unittest

from test_basic import BINARY, invoke, records


SANITIZED = BINARY.with_name("pikevm_asan")


class SanitizerTests(unittest.TestCase):
    def test_binary_class(self):
        result = invoke(SANITIZED, records(rb"^([^\x01-\xfe]+)$", b"\x00\xff"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), [[0, 2], [0, 2]])

    def test_bad_syntax_and_bad_hex(self):
        for payload in (records(b"(a"), records(b"[z-a]"), b"P 61\nF z0\nE\n", b"P 61\n"):
            with self.subTest(payload=payload):
                result = invoke(SANITIZED, payload)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertRegex(result.stderr, r"\Apikevm: (line \d+: |missing E record\n\Z)")
                self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)


if __name__ == "__main__":
    unittest.main()
