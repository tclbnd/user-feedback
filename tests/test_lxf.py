import pathlib, unittest
from lxfkit.lxf import parse, LxfError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class LxfTests(unittest.TestCase):
    def test_examples(self):
        r = parse((EX / "pal_v1.lxf").read_bytes())
        for k in ("version", "record_date", "duration", "streams", "frames", "packets"):
            self.assertIn(k, r)

    def test_bad_magic(self):
        with self.assertRaises(LxfError):
            parse(b"NOT_LXF_STREAM" + b"\x00" * 80)


if __name__ == "__main__":
    unittest.main()
