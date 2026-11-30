import pathlib, unittest
from ircamkit.ircam import parse, IrcamError

EX = pathlib.Path(__file__).resolve().parent.parent / "examples"


class IrcamTests(unittest.TestCase):
    def test_vax_s16le(self):
        r = parse((EX / "vax_s16le.sf").read_bytes())
        self.assertEqual(r["sample_rate"], 16000)
        self.assertEqual(r["channels"], 2)
        self.assertEqual(r["frames"], 4)

    def test_short_file(self):
        with self.assertRaises(IrcamError):
            parse(b"\x00" * 100)


if __name__ == "__main__":
    unittest.main()
