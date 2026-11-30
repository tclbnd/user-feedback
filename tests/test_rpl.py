import pathlib, unittest
from rplkit.rpl import parse, RplError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class RplTests(unittest.TestCase):
    def test_video_only(self):
        r = parse((EX / "escape130_video.rpl").read_bytes())
        self.assertEqual(r["frames_per_chunk"], 1)
        self.assertEqual(r["streams"][0]["width"], 160)
        self.assertGreaterEqual(r["chunks"], 1)

    def test_bad_sig(self):
        with self.assertRaises(RplError):
            parse(b"NOT_RPL_FILE\n")


if __name__ == "__main__":
    unittest.main()
