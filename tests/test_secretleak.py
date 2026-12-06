import json
import unittest
from pathlib import Path

from secretleak import LeakError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicAuditTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_secretleak.json")
        self.assertEqual(rep["leaked"], ["db", "gh"])
        self.assertEqual([(f["chunk_index"], f["path"], f["start"], f["end"]) for f in rep["findings"]],
                         [(0, None, 26, 41), (1, "/args/1", 0, 15), (1, "/env/GH_TOKEN", 0, 20)])
        self.assertEqual(rep["chunks"][0]["content"], "connect user=app password=[REDACTED:db] ok")
        self.assertEqual(json.loads(rep["chunks"][1]["content"])["env"], {"GH_TOKEN": "[REDACTED:gh]"})

    def test_prefix_alone_is_clean(self):
        rep = load("basic_secretleak.json")
        self.assertEqual(rep["chunks"][2]["content"], "token prefix ghp_ only, done")

    def test_missing_chunks(self):
        with self.assertRaises(LeakError):
            evaluate_case({"name": "t", "secrets": [{"id": "a", "value": "abcdefgh12"}], "chunks": []})


if __name__ == "__main__":
    unittest.main()
