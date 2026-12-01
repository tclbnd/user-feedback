import unittest
from pathlib import Path

from dvaudiokit.dvaudio import DvAudioError, parse


class TestDvAudio(unittest.TestCase):
    def test_examples_parse(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        files = sorted(ex_dir.glob("*.dva"))
        self.assertGreaterEqual(len(files), 2)
        for path in files:
            res = parse(path.read_bytes())
            self.assertEqual(res["channels"], 2)
            self.assertGreater(res["samples"], 0)
            self.assertEqual(len(res["crc32"]), 8)

    def test_reject_bad_magic(self):
        with self.assertRaises(DvAudioError):
            parse(b"BADMAGIC" + b"\x00" * 16)


if __name__ == "__main__":
    unittest.main()
