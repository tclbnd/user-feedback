import unittest

from coercetool import coerce_arguments


class TestCoerceToolBasic(unittest.TestCase):
    def test_basic_int_string_coerce(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
        res = coerce_arguments(schema, {"n": "42"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["value"], {"n": 42})
        self.assertEqual(res["coercions"], 1)

    def test_missing_required_fails(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
        res = coerce_arguments(schema, {})
        self.assertFalse(res["ok"])


if __name__ == "__main__":
    unittest.main()
