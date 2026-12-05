import unittest
from ometric import parse_openmetrics


class BasicOmetricTest(unittest.TestCase):
    def test_simple_counter(self):
        txt = "# TYPE up gauge\nup 1\n# EOF\n"
        r = parse_openmetrics(txt)
        self.assertTrue(r["ok"])
        self.assertEqual(r["families"][0]["samples"][0]["value"], 1.0)

    def test_help_metadata(self):
        txt = "# TYPE jobs counter\n# HELP jobs Total jobs\njobs_total 5\n# EOF\n"
        r = parse_openmetrics(txt)
        self.assertTrue(r["ok"])
        self.assertEqual(r["families"][0]["help"], "Total jobs")


if __name__ == "__main__":
    unittest.main()
