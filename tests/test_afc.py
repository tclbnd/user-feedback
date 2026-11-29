import pathlib, unittest
from afckit.afc import parse, AfcError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class AfcTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "stereo_std.afc").read_bytes())
        for k in ("sample_rate", "channels", "samples", "loop", "peak", "crc32"):
            self.assertIn(k, r)

    def test_short_file(self):
        with self.assertRaises(AfcError):
            parse(b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
