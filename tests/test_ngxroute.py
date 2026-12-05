import json
import unittest
from pathlib import Path

from ngxroute import evaluate_case, normalize

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))["results"]


class BasicRouteTest(unittest.TestCase):
    def test_basic_fixture(self):
        res = load("basic_ngxroute.json")
        self.assertEqual([r["status"] for r in res], [200, 200, 200, 200, 200, 404, 502, 301])
        self.assertEqual(res[3]["file"], "/index.html")
        self.assertEqual(res[6]["uri"], "/backend/users")
        self.assertEqual(res[7]["redirect"], "https://blog.example.test/2024/post")

    def test_normalize_dot_segments(self):
        self.assertEqual(normalize("/a//b/./c/../d"), "/a/b/d")
        self.assertEqual(normalize("/a/%41/"), "/a/A/")
