import unittest
from dkimcanon import canon_body, parse_tag_list


class BasicDKIMTests(unittest.TestCase):
    def test_parse_tag_list(self):
        r = parse_tag_list("v=1; a=rsa-sha256; d=example.com")
        self.assertTrue(r["ok"])
        self.assertEqual(r["tags"]["d"], "example.com")

    def test_simple_non_empty_body(self):
        r = canon_body("hello\r\n\r\n", "simple")
        self.assertTrue(r["ok"])
        self.assertEqual(r["canonical_body"], "hello\r\n")


if __name__ == "__main__":
    unittest.main()
