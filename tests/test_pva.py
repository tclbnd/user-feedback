import pathlib, unittest
from pvakit.pva import parse, PvaError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class PvaTests(unittest.TestCase):
    def test_video_pts(self):
        r = parse((EX / "video_pts.pva").read_bytes())
        self.assertGreaterEqual(r["frames"], 2)
        self.assertEqual(r["streams"][0]["kind"], "video")

    def test_bad_stream(self):
        with self.assertRaises(PvaError):
            parse(b"NOT_PVA_STREAM_DATA")


if __name__ == "__main__":
    unittest.main()
