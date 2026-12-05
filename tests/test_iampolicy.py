import json
import unittest
from pathlib import Path

from iampolicy import PolicyError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicEvaluationTest(unittest.TestCase):
    def test_identity_allow_and_deny(self):
        rep = load("basic_iampolicy.json")
        self.assertEqual([d["decision"] for d in rep["decisions"]], ["Allow", "ExplicitDeny", "ImplicitDeny", "Allow"])
        self.assertEqual(rep["decisions"][1]["matched"], [{"layer": "identity", "policy": 0, "statement": 1, "sid": "NoSecrets"}])
        self.assertEqual(rep["decisions"][2]["missing"], ["identity"])

    def test_identity_summary(self):
        rep = load("basic_iampolicy.json")
        self.assertEqual(rep["summary"], {"Allow": 2, "ExplicitDeny": 1, "ImplicitDeny": 1})
        self.assertEqual([m["layer"] for m in rep["decisions"][0]["matched"]], ["identity"])

    def test_version_is_required(self):
        with self.assertRaises(PolicyError):
            evaluate_case({"name": "t", "layers": {"identity": [{"Statement": []}]},
                           "requests": [{"id": "a", "action": "s3:GetObject", "resource": "x"}]})


if __name__ == "__main__":
    unittest.main()
