import unittest

from xfacekit.xface import XfaceError, parse


class BasicTests(unittest.TestCase):
    def test_empty_rejected(self):
        with self.assertRaises(XfaceError):
            parse(b"")

    def test_single_digit_dimensions(self):
        out = parse(b"!")
        self.assertEqual((out["width"], out["height"]), (48, 48))
        self.assertEqual(out["black"] + out["white"], 48 * 48)


if __name__ == "__main__":
    unittest.main()
