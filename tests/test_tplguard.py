import json
import unittest
from pathlib import Path

from tplguard import evaluate_case


class BasicTplGuardTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_tplguard.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["output"], "Hello, Alice!")


if __name__ == "__main__":
    unittest.main()
