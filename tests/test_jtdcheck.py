import unittest
from jtdcheck import validate_instance


class BasicJTDTests(unittest.TestCase):
    def test_valid_properties(self):
        schema = {"properties": {"title": {"type": "string"}, "active": {"type": "boolean"}}}
        r = validate_instance(schema, {"title": "ok", "active": True})
        self.assertTrue(r["ok"])
        self.assertTrue(r["valid_instance"])
        self.assertEqual(r["errors"], [])

    def test_missing_required_property(self):
        schema = {"properties": {"title": {"type": "string"}}}
        r = validate_instance(schema, {})
        self.assertFalse(r["valid_instance"])
        self.assertEqual(len(r["errors"]), 1)


if __name__ == "__main__":
    unittest.main()
