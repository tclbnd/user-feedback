import pathlib, unittest
from ctadpcmkit.ctadpcm import parse, CtAdpcmError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class CtAdpcmTests(unittest.TestCase):
    def test_header_smoke(self):
        r = parse((EX / "ct_mono.ctad").read_bytes())
        self.assertEqual(r["channels"], 1)
        self.assertEqual(r["sample_rate"], 22050)

    def test_bad_magic(self):
        with self.assertRaises(CtAdpcmError):
            parse(b"NOPE" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
