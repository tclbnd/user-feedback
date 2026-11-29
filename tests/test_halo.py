import pathlib, unittest
from halokit.halo import parse, HaloError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class HaloTests(unittest.TestCase):
    def test_gray(self):
        r = parse((EX / "gray_cut.halo").read_bytes())
        self.assertEqual(r["width"], 12)
        self.assertEqual(r["height"], 4)
        self.assertFalse(r["has_palette"])

    def test_bad_magic(self):
        with self.assertRaises(HaloError):
            parse(b"NOPE" + b"\x00" * 20)


if __name__ == "__main__":
    unittest.main()
