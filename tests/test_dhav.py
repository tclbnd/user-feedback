import unittest
from pathlib import Path

from dhavkit.dhav import DhavError, parse


class TestDhav(unittest.TestCase):
    def test_camera_example_schema(self):
        ex = Path(__file__).resolve().parent.parent / "examples" / "camera_av.dav"
        res = parse(ex.read_bytes())
        self.assertEqual(res["frames"], 3)
        self.assertEqual(res["audio_packets"], 1)
        self.assertIn("video_crc32", res)

    def test_reject_short_input(self):
        with self.assertRaises(DhavError):
            parse(b"DHAV\xfd")


if __name__ == "__main__":
    unittest.main()
