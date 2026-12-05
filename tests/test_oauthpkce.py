import json
import unittest
from pathlib import Path

from oauthpkce import evaluate_case


class BasicOAuthTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_oauth.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        evs = rep["results"][0]["events"]
        self.assertTrue(evs[0]["ok"])
        self.assertTrue(evs[1]["ok"])
        self.assertTrue(evs[2]["active"])


if __name__ == "__main__":
    unittest.main()
