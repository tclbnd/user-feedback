import unittest

from cssselect import select, specificity

DOC = {"tag": "ul", "children": [{"tag": "li", "attrs": {"class": "a"}}, {"tag": "li", "attrs": {"id": "x"}}]}


class SelectorTests(unittest.TestCase):
    def test_specificity(self):
        self.assertEqual(specificity("#a .b p"), [(1, 1, 1)])

    def test_select_class(self):
        self.assertEqual(select("li.a", DOC), [1])

    def test_nth_child(self):
        self.assertEqual(select("li:nth-child(2n)", DOC), [2])


if __name__ == "__main__":
    unittest.main()
