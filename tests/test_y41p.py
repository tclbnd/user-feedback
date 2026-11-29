import pathlib, unittest
from y41pkit.y41p import parse, Y41pError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class Y41pTests(unittest.TestCase):
    def test_header_smoke(self):
        r = parse((EX / "capture_16x4.y41p").read_bytes())
        self.assertEqual(r["width"], 16)
        self.assertEqual(r["height"], 4)
        self.assertEqual(r["frames"], 1)

    def test_bad_magic(self):
        with self.assertRaises(Y41pError):
            parse(b"NOPE" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
