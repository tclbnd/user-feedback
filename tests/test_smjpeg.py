import pathlib, unittest
from smjpegkit.smjpeg import parse, SmjpegError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class SmjpegTests(unittest.TestCase):
    def test_schema_smoke(self):
        r = parse((EX / "av_apcm.mjpg").read_bytes())
        for k in ("version", "duration", "comment", "frames", "streams", "packets"):
            self.assertIn(k, r)

    def test_bad_magic(self):
        with self.assertRaises(SmjpegError):
            parse(b"NOT_SMJPEG_STREAM")


if __name__ == "__main__":
    unittest.main()
