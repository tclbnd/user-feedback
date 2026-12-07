import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class CommandLineTest(unittest.TestCase):
    def test_ordinary_request(self):
        result = subprocess.run(
            [sys.executable, "-B", "orderbook.py", "examples/cross.json"],
            cwd=ROOT, check=True, capture_output=True, text=True,
        )
        expected = json.loads("{\"results\":[{\"id\":\"m\",\"status\":\"resting\",\"filled\":0,\"resting\":5,\"canceled\":0,\"trades\":[],\"stp\":[]},{\"id\":\"t\",\"status\":\"filled\",\"filled\":3,\"resting\":0,\"canceled\":0,\"trades\":[{\"maker\":\"m\",\"price\":100,\"qty\":3}],\"stp\":[]}],\"book\":{\"bids\":[],\"asks\":[{\"id\":\"m\",\"owner\":\"north\",\"price\":100,\"qty\":2,\"visible\":2}]}}")
        self.assertEqual(json.loads(result.stdout), expected)

    def test_missing_argument(self):
        result = subprocess.run(
            [sys.executable, "-B", "orderbook.py"], cwd=ROOT, capture_output=True,
        )
        self.assertEqual(result.returncode, 2)
