import pathlib
import unittest

from rgtckit.rgtc import RgtcError, parse

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class RgtcTests(unittest.TestCase):
    def test_examples_smoke(self):
        r1 = parse((EX / "grad_bc4u.rgtc").read_bytes())
        self.assertEqual(r1["format"], "BC4U")
        self.assertEqual(r1["pixels"], r1["width"] * r1["height"])
        self.assertIn("picture_crc32", r1)

        r2 = parse((EX / "normal_bc5s.rgtc").read_bytes())
        self.assertEqual(r2["format"], "BC5S")
        self.assertEqual(r2["pixels"], r2["width"] * r2["height"])
        self.assertIn("picture_crc32", r2)

    def test_reject_bad_magic(self):
        with self.assertRaises(RgtcError):
            parse(b"BADMAGIC" + b"\x00" * 20)


if __name__ == "__main__":
    unittest.main()
