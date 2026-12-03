"""Basic unit tests for digestauth."""
import json
import unittest
from pathlib import Path

from digestauth import evaluate_case, parse_auth_header

ROOT = Path(__file__).resolve().parent.parent


class BasicDigestAuthTest(unittest.TestCase):
    def test_basic_digest_fixture(self):
        case = json.loads((ROOT / "fixtures/basic_digest.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["results"][1]["status"], 200)
        self.assertTrue(report["results"][1]["authenticated"])
        self.assertEqual(report["results"][1]["user"], "alice")
        self.assertEqual(report["results"][2]["status"], 401)
        self.assertFalse(report["results"][2]["authenticated"])

    def test_basic_header_parsing(self):
        parsed = parse_auth_header('Digest username="alice", realm="api@example.com", qop=auth, nc=00000001')
        self.assertEqual(parsed["username"], "alice")
        self.assertEqual(parsed["realm"], "api@example.com")
        self.assertEqual(parsed["qop"], "auth")
        self.assertEqual(parsed["nc"], "00000001")


if __name__ == "__main__":
    unittest.main()
