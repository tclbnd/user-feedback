import pathlib, unittest
from yadpcmkit.yadpcm import parse, YadpcmError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class YadpcmTests(unittest.TestCase):
    def test_header_smoke(self):
        r = parse((EX / "yamaha_stereo.yadp").read_bytes())
        self.assertEqual(r["channels"], 2)
        self.assertEqual(r["sample_rate"], 22050)

    def test_bad_magic(self):
        with self.assertRaises(YadpcmError):
            parse(b"NOPE" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
