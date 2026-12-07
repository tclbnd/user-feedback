import unittest

from liquidtpl import render


class PreviewTests(unittest.TestCase):
    def test_plain_and_nested(self):
        self.assertEqual(render("Shop {{ store.name }}", {"store": {"name": "木"}}), "Shop 木")

    def test_case_filter(self):
        self.assertEqual(render("{{ brand | upcase }}", {"brand": "Acme"}), "ACME")
