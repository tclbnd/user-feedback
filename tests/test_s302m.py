import pathlib, unittest
from s302mkit.s302m import parse, S302mError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class S302mTests(unittest.TestCase):
    def test_header_smoke(self):
        r = parse((EX / "stereo_16b.s302").read_bytes())
        self.assertEqual(r["sample_rate"], 48000)
        self.assertEqual(r["channels"], 2)

    def test_bad_magic(self):
        with self.assertRaises(S302mError):
            parse(b"NOPE" + b"\x00" * 12)


if __name__ == "__main__":
    unittest.main()
