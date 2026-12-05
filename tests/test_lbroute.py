import json
import unittest
from pathlib import Path

from lbroute import evaluate_case


class BasicLbRouteTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_lbroute.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        evs = rep["results"][0]["events"]
        self.assertEqual([e["backend"] for e in evs], ["n1", "n2"])


if __name__ == "__main__":
    unittest.main()
