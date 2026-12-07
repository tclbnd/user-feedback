import unittest

from hessianbin import solve


class FrameTests(unittest.TestCase):
    def test_encode_boolean(self):
        self.assertEqual(solve({"op": "encode", "value": False}), {"hex": "46"})

    def test_decode_short_ascii(self):
        self.assertEqual(solve({"op": "decode", "hex": "026f6b"}), {"value": "ok"})
