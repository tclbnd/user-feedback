import pathlib, unittest
from eaadpcmkit.eaadpcm import parse, EaAdpcmError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class EaAdpcmTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "stereo_ea.eadp").read_bytes())
        for k in ("channels", "sample_rate", "packets", "samples", "peak", "crc32"):
            self.assertIn(k, r)

    def test_bad_magic(self):
        with self.assertRaises(EaAdpcmError):
            parse(b"NOPE" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
