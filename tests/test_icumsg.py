import unittest

from icumsg import evaluate


class PreviewTests(unittest.TestCase):
    def render(self, pattern, args):
        return evaluate({"pattern": pattern, "args": args}, "en")

    def test_named_argument(self):
        self.assertEqual(self.render("Hello {name}.", {"name": "Mei"}), "Hello Mei.")

    def test_position_argument(self):
        self.assertEqual(self.render("{1} / {0}", ["Daily", "Inbox"]), "Inbox / Daily")

    def test_plain_choice(self):
        pattern = "{tier,select,preview{Preview} other{Live}}"
        self.assertEqual(self.render(pattern, {"tier": "team"}), "Live")


if __name__ == "__main__":
    unittest.main()
