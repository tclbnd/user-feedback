import unittest

from thriftbin import replay

SCHEMA = [{"id": 1, "name": "count", "type": "i32"}]


class GatewayTests(unittest.TestCase):
    def test_encode_count(self):
        fixture = {"op": "encode", "schema": SCHEMA, "value": {"count": -3}}
        self.assertEqual(replay(fixture), {"hex": "150500", "error": None})

    def test_decode_count(self):
        fixture = {"op": "decode", "schema": SCHEMA, "hex": "150500"}
        self.assertEqual(replay(fixture), {"value": {"count": -3}, "error": None})


if __name__ == "__main__":
    unittest.main()
