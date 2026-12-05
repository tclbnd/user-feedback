import json
import unittest
from pathlib import Path

from imapset import evaluate_case


class BasicImapSetTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_imap.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["results"][0]["matched"], [1, 2])
        self.assertEqual(rep["results"][1]["matched"], [1])


if __name__ == "__main__":
    unittest.main()
