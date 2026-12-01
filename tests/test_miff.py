import pathlib, unittest
from miffkit.miff import parse, MiffError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class MiffTests(unittest.TestCase):
    def test_direct_rgb(self):
        r = parse((EX / "direct_rgb.miff").read_bytes())
        self.assertEqual(r["width"], 8)
        self.assertEqual(r["height"], 4)
        self.assertEqual(r["scene_count"], 1)

    def test_bad_header(self):
        with self.assertRaises(MiffError):
            parse(b"NOT_MIFF_DATA_0000")


if __name__ == "__main__":
    unittest.main()
