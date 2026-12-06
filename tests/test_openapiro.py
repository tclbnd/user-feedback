import json
import unittest
from pathlib import Path

from openapiro import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicCaseTest(unittest.TestCase):
    def test_routing(self):
        reqs = {r["id"]: r for r in load("basic_openapiro.json")["requests"]}
        self.assertEqual(reqs["r1"]["operation"], "listPets")
        self.assertEqual(reqs["r1"]["params"], {"query.limit": 10, "query.tags": ["cat", "dog"]})
        self.assertEqual(reqs["r7"]["params"], {"path.storeId": "s1", "path.petId": 7})
        self.assertEqual([reqs[k]["error"] for k in ("r4", "r5", "r6")], ["NOT_FOUND", "METHOD_NOT_ALLOWED", "PARAM_INVALID"])

    def test_media_type(self):
        reqs = {r["id"]: r for r in load("basic_openapiro.json")["requests"]}
        self.assertEqual(reqs["r2"]["media_type"], "application/xml")
        self.assertEqual(reqs["r3"]["media_type"], "application/json")
        self.assertEqual(reqs["r8"]["error"], "NOT_ACCEPTABLE")

    def test_serialize(self):
        out = [s["result"] for s in load("basic_openapiro.json")["serialized"]]
        self.assertEqual(out, ["3,4,5", "tags=cat&tags=dog", "limit=20", "true"])

    def test_paths_required(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "paths": {}, "requests": []})


if __name__ == "__main__":
    unittest.main()
