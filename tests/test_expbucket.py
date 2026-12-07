import json
import unittest
from pathlib import Path

from expbucket import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    def test_assignment_is_stable(self):
        first = load("basic_expbucket.json")
        second = load("basic_expbucket.json")
        self.assertEqual(first["assignments"], second["assignments"])
        users = [row["user"] for row in first["assignments"]]
        self.assertEqual(users, sorted(users))
        for row in first["assignments"]:
            self.assertEqual(row["domain"], "main")
            self.assertEqual([a["layer"] for a in row["arms"]], ["dialog", "prompt"])

    def test_name_required(self):
        with self.assertRaises(CaseError):
            evaluate_case({"salt": "s", "domains": [], "users": [], "observations": []})


if __name__ == "__main__":
    unittest.main()
