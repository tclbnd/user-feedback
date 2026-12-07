import json
import unittest
from pathlib import Path

from webdavlock import LockError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicLockTest(unittest.TestCase):
    def test_lock_put_unlock_delete(self):
        rep = load("basic_webdavlock.json")
        self.assertEqual([r["status"] for r in rep["results"]], [200, 423, 204, 201, 204, 204])
        self.assertEqual(rep["results"][0]["token"], "urn:uuid:00000000-0000-4000-8000-000000000001")
        self.assertEqual([x["path"] for x in rep["resources"]], ["/docs", "/docs/new.txt"])

    def test_lock_null_resource_keeps_token(self):
        rep = load("basic_webdavlock.json")
        self.assertEqual([(x["root"], x["owner"]) for x in rep["locks"]], [("/docs/new.txt", "bob")])

    def test_now_must_not_go_backwards(self):
        with self.assertRaises(LockError):
            evaluate_case({"name": "t", "operations": [
                {"op": "PUT", "path": "/a", "etag": "\"1\"", "now": 5},
                {"op": "PUT", "path": "/a", "etag": "\"2\"", "now": 4},
            ]})


if __name__ == "__main__":
    unittest.main()
