import unittest

from spdxlic import SpdxEngine


class TestSpdxLicBasic(unittest.TestCase):
    def test_basic_normalize(self):
        eng = SpdxEngine()
        res = eng.normalize("mit and apache-2.0")
        self.assertTrue(res["ok"])
        self.assertIn("MIT", res["canonical"])

    def test_basic_evaluate_denied(self):
        eng = SpdxEngine()
        res = eng.evaluate("GPL-3.0-only AND MIT", denied=["GPL-3.0-only"])
        self.assertTrue(res["ok"])
        self.assertFalse(res["compliant"])
        self.assertIn("GPL-3.0-only", res["blocking"])


if __name__ == "__main__":
    unittest.main()
