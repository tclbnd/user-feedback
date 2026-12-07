import json
import subprocess
import sys
import unittest


class CliTests(unittest.TestCase):
    def test_editor_count(self):
        result = subprocess.check_output(
            [sys.executable, "-B", "grapheme_check.py", "fixtures/basic_grapheme.json"],
            text=True,
        )
        self.assertEqual(json.loads(result)["results"][0], {"op": "count", "count": 2})

    def test_missing_fixture(self):
        result = subprocess.run(
            [sys.executable, "-B", "grapheme_check.py", "missing.json"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), {"error": {"code": "BAD_FIXTURE"}})
