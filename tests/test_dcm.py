import pathlib, unittest
from dcmkit.dcm import parse, DcmError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class DcmTests(unittest.TestCase):
    def test_examples(self):
        r = parse((EX / "ct_window_le.dcm").read_bytes())
        self.assertEqual(r["width"], 10)
        self.assertEqual(r["height"], 6)
        self.assertEqual(r["photometric"], "MONOCHROME2")

    def test_bad_magic(self):
        with self.assertRaises(DcmError):
            parse(b"\x00" * 132)


if __name__ == "__main__":
    unittest.main()
