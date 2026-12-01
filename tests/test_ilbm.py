import pathlib
import unittest

from ilbmkit.ilbm import IlbmError, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class IlbmTests(unittest.TestCase):
    def test_uncompressed_indexed_example(self):
        res = parse((EX / "checker_uncomp.ilbm").read_bytes())
        self.assertEqual(res["width"], 16)
        self.assertEqual(res["height"], 4)
        self.assertEqual(res["mode"], "indexed")
        self.assertEqual(res["pixels"], 64)
        self.assertIn("picture_crc32", res)

    def test_reject_bad_header(self):
        with self.assertRaises(IlbmError):
            parse(b"NOT_IFF_DATA")


if __name__ == "__main__":
    unittest.main()
