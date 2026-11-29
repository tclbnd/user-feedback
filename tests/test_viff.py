import pathlib, unittest
from viffkit.viff import parse, ViffError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class ViffTests(unittest.TestCase):
    def test_examples(self):
        r = parse((EX / "rgb_be.xv").read_bytes())
        self.assertEqual(r["width"], 10)
        self.assertEqual(r["height"], 6)
        self.assertEqual(r["endian"], "BE")

    def test_bad_magic(self):
        with self.assertRaises(ViffError):
            parse(b"\x00" * 1024)


if __name__ == "__main__":
    unittest.main()
