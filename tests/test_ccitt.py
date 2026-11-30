import pathlib, unittest
from ccittkit.ccitt import parse, CcittError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class CcittTests(unittest.TestCase):
    def test_g3_basic(self):
        r = parse((EX / "g3_1d.faxc").read_bytes())
        self.assertEqual(r["mode"], "G3_1D")
        self.assertEqual(r["width"], 32)
        self.assertEqual(len(r["picture_crc32"]), 8)

    def test_bad_magic(self):
        with self.assertRaises(CcittError):
            parse(b"NOPE" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
