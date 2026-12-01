import pathlib, unittest
from bonkkit.bonk import parse, BonkError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class BonkTests(unittest.TestCase):
    def test_examples(self):
        r = parse((EX / "mono_lossless.bonk").read_bytes())
        self.assertEqual(r["sample_rate"], 44100)
        self.assertTrue(r["lossless"])
        self.assertEqual(r["samples"], 64)

    def test_bad_magic(self):
        with self.assertRaises(BonkError):
            parse(b"NOPE" + b"\x00" * 24)


if __name__ == "__main__":
    unittest.main()
