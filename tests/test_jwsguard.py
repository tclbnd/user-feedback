"""Basic unit tests for jwsguard."""
import json
import unittest
from pathlib import Path

from jwsguard import verify_case

ROOT = Path(__file__).resolve().parent.parent


class BasicJwsGuardTest(unittest.TestCase):
    def test_basic_session_passes(self):
        case = json.loads((ROOT / "fixtures/basic_session.json").read_text(encoding="utf-8"))
        report = verify_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["passed"], 2)
        self.assertEqual(report["failed"], 0)
        self.assertEqual(report["results"][0]["alg"], "HS256")
        self.assertEqual(report["results"][0]["kid"], "k-prod-1")
        self.assertEqual(report["results"][0]["claims"]["sub"], "user-42")
        self.assertEqual(report["results"][1]["claims"]["sub"], "user-99")


if __name__ == "__main__":
    unittest.main()
