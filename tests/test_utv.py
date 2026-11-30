import pathlib, unittest
from utvkit.utv import parse, UtvError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class UtvTests(unittest.TestCase):
    def test_examples(self):
        r = parse((EX / "ulrg_median.utvf").read_bytes())
        self.assertEqual(r["fourcc"], "ULRG")
        self.assertEqual(len(r["frames"]), 2)
        self.assertTrue(r["frames"][0]["ok"])

    def test_bad_magic(self):
        with self.assertRaises(UtvError):
            parse(b"NOPE" + b"\x00" * 20)


if __name__ == "__main__":
    unittest.main()
