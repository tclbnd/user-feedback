import unittest
from pathlib import Path

from apmkit.apm import ApmError, parse


class TestApm(unittest.TestCase):
    def test_examples_metadata(self):
        ex_dir = Path(__file__).resolve().parent.parent / "examples"
        for path in sorted(ex_dir.glob("*.apm")):
            res = parse(path.read_bytes())
            self.assertIn(res["channels"], (1, 2))
            self.assertIn("crc32", res)

    def test_reject_invalid_header(self):
        with self.assertRaises(ApmError):
            parse(b"\x00" * 100)


if __name__ == "__main__":
    unittest.main()
