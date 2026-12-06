import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
COMMAND = [sys.executable, "-B", str(ROOT / "json5doc_check.py")]
BASIC = ROOT / "fixtures" / "basic_json5doc.json"


class PreviewTests(unittest.TestCase):
    def test_basic_release_configuration(self):
        result = subprocess.run([*COMMAND, str(BASIC)], check=True, capture_output=True, text=True)
        output = json.loads(result.stdout)
        self.assertEqual(output["value"], {"service": "config-cache", "enabled": True,
                                           "ports": [8080, 8443]})
        self.assertEqual(output["stats"], {"keys": 3, "values": 6})

    def test_json_flag_produces_same_document(self):
        default = subprocess.check_output([*COMMAND, str(BASIC)])
        flagged = subprocess.check_output([*COMMAND, "--json", str(BASIC)])
        self.assertEqual(json.loads(default), json.loads(flagged))
