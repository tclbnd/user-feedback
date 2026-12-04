import unittest

from vcard4 import canonicalize_vcards, parse_vcards


class TestVCard4Basic(unittest.TestCase):
    def test_parse_simple_card(self):
        text = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Alice\r\nEND:VCARD\r\n"
        res = parse_vcards(text)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["cards"]), 1)
        self.assertEqual(res["cards"][0]["fn"], "Alice")

    def test_canonicalize_simple(self):
        text = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Bob\r\nEND:VCARD\r\n"
        res = canonicalize_vcards(text)
        self.assertTrue(res["ok"])
        self.assertEqual(res["card_count"], 1)


if __name__ == "__main__":
    unittest.main()
