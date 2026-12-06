import json
import unittest
from pathlib import Path

from ldapdn import evaluate_case


class BasicLdapDnTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_dn.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        self.assertTrue(rep["results"][1]["equal"])
        self.assertTrue(rep["results"][2]["is_ancestor"])


if __name__ == "__main__":
    unittest.main()
