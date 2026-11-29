import pathlib, unittest
from v210kit.v210 import parse, V210Error

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class V210Tests(unittest.TestCase):
    def test_aligned_48(self):
        r = parse((EX / "aligned_48.v210").read_bytes())
        self.assertEqual(r["width"], 48)
        self.assertEqual(r["height"], 2)
        self.assertEqual(r["frames"], 1)

    def test_bad_magic(self):
        with self.assertRaises(V210Error):
            parse(b"BAD!" + b"\x00" * 20)


if __name__ == "__main__":
    unittest.main()
