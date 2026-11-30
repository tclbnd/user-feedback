import pathlib
import unittest

from psxadpcmkit.psxadpcm import PsxAdpcmError, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class PsxAdpcmTests(unittest.TestCase):
    def test_examples_smoke(self):
        r1 = parse((EX / "spu_mono.psxa").read_bytes())
        self.assertEqual(r1["channels"], 1)
        self.assertGreater(r1["samples"], 0)
        self.assertIn("crc32", r1)

        r2 = parse((EX / "spu_stereo.psxa").read_bytes())
        self.assertEqual(r2["channels"], 2)
        self.assertGreater(r2["samples"], 0)
        self.assertIn("crc32", r2)

    def test_reject_bad_magic(self):
        with self.assertRaises(PsxAdpcmError):
            parse(b"NOPE0000" + b"\x00" * 20)


if __name__ == "__main__":
    unittest.main()
