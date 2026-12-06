import json
import unittest
from pathlib import Path

from purlspec import evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicBatchTest(unittest.TestCase):
    def test_plain_coordinates(self):
        items = load("basic_purlspec.json")["items"]
        self.assertEqual(items[0]["purl"], "pkg:maven/org.apache.commons/commons-lang3@3.12.0")
        self.assertEqual(items[0]["namespace"], "org.apache.commons")
        self.assertEqual(items[1]["purl"], "pkg:pypi/requests@2.31.0")
        self.assertEqual(items[2]["version"], "4.17.21")

    def test_identical_inputs_grouped(self):
        rep = evaluate_case({"name": "t", "purls": ["pkg:npm/lodash@4.17.21", "pkg:gem/rails@7.1.2", "pkg:npm/lodash@4.17.21"]})
        self.assertEqual(rep["groups"], [{"purl": "pkg:gem/rails@7.1.2", "indexes": [1]},
                                         {"purl": "pkg:npm/lodash@4.17.21", "indexes": [0, 2]}])

    def test_missing_scheme(self):
        row = evaluate_case({"name": "t", "purls": ["npm/lodash@4.17.21"]})["items"][0]
        self.assertEqual((row["ok"], row["error"], row["purl"]), (False, "INVALID_SCHEME", None))


if __name__ == "__main__":
    unittest.main()
