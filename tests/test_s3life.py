import json
import unittest
from pathlib import Path

from s3life import LifecycleError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicLifecycleTest(unittest.TestCase):
    def test_basic_actions(self):
        rep = load("basic_s3life.json")
        got = [(v["version_id"], v["action"], v["storage_class"], v["rule"]) for v in rep["versions"]]
        self.assertEqual(got, [
            ("a1", "transition", "GLACIER", "archive-cold"), ("a2", "none", None, None),
            ("g3", "none", None, None), ("g2", "delete", None, "trim-history"), ("g1", "delete", None, "trim-history"),
            ("l1", "add_marker", None, "expire-logs"), ("l2", "none", None, None)])
        self.assertEqual(rep["counts"], {"delete": 2, "add_marker": 1, "transition": 1, "abort": 1})

    def test_basic_uploads(self):
        rep = load("basic_s3life.json")
        self.assertEqual([(u["upload_id"], u["action"], u["rule"]) for u in rep["uploads"]],
                         [("u-1", "abort", "abort-stale"), ("u-2", "none", None)])

    def test_rejects_missing_rules(self):
        with self.assertRaises(LifecycleError):
            evaluate_case({"name": "t", "eval_day": 1, "rules": [], "objects": []})


if __name__ == "__main__":
    unittest.main()
