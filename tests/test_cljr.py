import pathlib, unittest
from cljrkit.cljr import parse, CljrError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class CljrTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "bars_8x4.cljr").read_bytes())
        for k in ("width", "height", "chroma_width", "frames", "crc32"):
            self.assertIn(k, r)

    def test_bad_magic(self):
        with self.assertRaises(CljrError):
            parse(b"NOPE" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
