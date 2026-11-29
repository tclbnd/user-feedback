import unittest
from kvagkit.kvag import KvagError, parse


class TestKvag(unittest.TestCase):
    def test_reject_invalid(self):
        with self.assertRaises(KvagError):
            parse(b"INVALID")


if __name__ == "__main__":
    unittest.main()
