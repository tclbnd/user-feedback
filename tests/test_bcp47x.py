import unittest
from bcp47x import parse_tag, basic_filter


class BasicBcp47Test(unittest.TestCase):
    def test_parse_simple_tag(self):
        r = parse_tag("zh-hans-cn")
        self.assertTrue(r["valid_tag"])
        self.assertEqual(r["formatted"], "zh-Hans-CN")

    def test_basic_filter_simple(self):
        self.assertEqual(basic_filter(["en"], ["en-US", "fr-FR"]), ["en-US"])


if __name__ == "__main__":
    unittest.main()
