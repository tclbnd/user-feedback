import json
import unittest
from pathlib import Path

from vfsguard import evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicOverlayTest(unittest.TestCase):
    def test_layers_and_listing(self):
        res = load("basic_vfsguard.json")["results"]
        self.assertEqual([res[0]["layer"], res[2]["layer"]], ["lower", "upper"])
        self.assertEqual([e["name"] for e in res[4]["entries"]], ["main.py", "new.py"])
        self.assertEqual(res[8]["content"], "n = 2")
        self.assertEqual(res[16]["error_code"], "EXISTS")

    def test_commit_and_rollback(self):
        res = load("basic_vfsguard.json")["results"]
        self.assertEqual([(c["path"], c["change"]) for c in res[10]["changes"]], [
            ("/build", "added"), ("/build/out", "added"), ("/etc/app.conf", "modified"),
            ("/src/new.py", "added"), ("/src/util.py", "deleted")])
        self.assertEqual(res[12]["changes"], [{"path": "/docs/a.md", "change": "added", "type": "file"}])
        self.assertEqual(res[13]["entries"], [])
