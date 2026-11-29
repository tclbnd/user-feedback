import pathlib, unittest
from flashsvkit.flashsv import parse, FlashsvError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class FlashsvTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "partial_tiles.fsv1").read_bytes())
        for k in ("width", "height", "frames", "frame_crcs", "crc32"):
            self.assertIn(k, r)

    def test_bad_magic(self):
        with self.assertRaises(FlashsvError):
            parse(b"NOPE" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
