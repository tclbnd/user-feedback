import json
import unittest
from pathlib import Path

from patchapply import evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def apply(files, patch, **options):
    return evaluate_case({"name": "t", "files": files, "patch": patch, "options": options})


class BasicPatchTest(unittest.TestCase):
    def test_modify_and_create(self):
        rep = load("basic_patchapply.json")
        self.assertTrue(rep["applied"])
        self.assertIn('    return {"status": 200, "body": body}\n', rep["files"]["src/app.py"])
        self.assertEqual(rep["files"]["docs/notes.md"], "# Notes\nhandler returns a response object\n")
        self.assertEqual([h["offset"] for h in rep["hunks"]], [0, 0])

    def test_delete_file(self):
        patch = "--- a/a.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n"
        rep = apply({"a.txt": "old\n"}, patch)
        self.assertTrue(rep["applied"])
        self.assertEqual(rep["files"], {})


if __name__ == "__main__":
    unittest.main()
