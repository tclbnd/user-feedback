import json
import unittest
from pathlib import Path

from unitgraph import evaluate_case


class BasicUnitGraphTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_systemd.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        r = rep["results"][0]
        self.assertEqual(r["boot_order"], ["db.service", "web.service"])
        self.assertFalse(r["has_cycle"])


if __name__ == "__main__":
    unittest.main()
