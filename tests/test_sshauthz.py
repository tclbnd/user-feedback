import json
import unittest
from pathlib import Path

from sshauthz import evaluate_case


class BasicSshAuthzTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_sshauthz.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        d = rep["results"][0]["decision"]
        self.assertTrue(d["allowed"])
        self.assertTrue(d["pty_granted"])
        self.assertEqual(d["effective_command"], "uptime")


if __name__ == "__main__":
    unittest.main()
