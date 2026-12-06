import json
import unittest
from pathlib import Path

from bsonwire import SchemaError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCodecTest(unittest.TestCase):
    def test_encode_profile(self):
        first = load("basic_bsonwire.json")["results"][0]
        self.assertTrue(first["ok"])
        self.assertTrue(first["hex"].startswith("5b000000027573657200"))
        self.assertTrue(first["hex"].endswith("000000"))

    def test_decode_session(self):
        results = load("basic_bsonwire.json")["results"]
        self.assertEqual(results[1]["value"], {"sid": "k9", "ttl": 600, "live": True, "meta": None})
        self.assertEqual(results[2], {"id": "dec-short", "ok": False, "error": "TRUNCATED_INPUT"})

    def test_missing_cases(self):
        with self.assertRaises(SchemaError):
            evaluate_case({"name": "t"})


if __name__ == "__main__":
    unittest.main()
