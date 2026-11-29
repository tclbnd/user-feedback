import pathlib, unittest
from spickit.spic import parse, SpicError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class SpicTests(unittest.TestCase):
    def test_rgb_raw(self):
        r = parse((EX / "rgb_raw.pic").read_bytes())
        self.assertEqual(r["width"], 8)
        self.assertEqual(r["height"], 4)
        self.assertFalse(r["has_alpha"])

    def test_bad_magic(self):
        with self.assertRaises(SpicError):
            parse(b"\x00" * 120)


if __name__ == "__main__":
    unittest.main()
