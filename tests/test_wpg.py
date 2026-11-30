import pathlib, unittest
from wpgkit.wpg import parse, WpgError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class WpgTests(unittest.TestCase):
    def test_examples(self):
        r = parse((EX / "bmp1_4bit.wpg").read_bytes())
        self.assertEqual(r["width"], 16)
        self.assertEqual(r["height"], 8)
        self.assertEqual(r["bpp"], 4)

    def test_bad_magic(self):
        with self.assertRaises(WpgError):
            parse(b"NOT_WPG_HEADER_0")


if __name__ == "__main__":
    unittest.main()
