import unittest
from jsonfix import repair_json


class BasicJsonFixTests(unittest.TestCase):
    def test_valid_json_has_no_repairs(self):
        r = repair_json('{"b": 2, "a": 1}')
        self.assertTrue(r["ok"])
        self.assertEqual(r["repairs"], [])
        self.assertEqual(r["canonical_json"], '{"a":1,"b":2}')

    def test_fenced_trailing_comma(self):
        r = repair_json('```json\n{"a": [1, 2,],}\n```')
        self.assertTrue(r["ok"])
        self.assertEqual(r["value"], {"a": [1, 2]})
        self.assertIn("TRAILING_COMMA", r["repairs"])


if __name__ == "__main__":
    unittest.main()
