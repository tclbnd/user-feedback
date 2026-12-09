import subprocess
import unittest
from pathlib import Path


class CockpitTests(unittest.TestCase):
    def test_node_suite(self):
        repo = Path(__file__).resolve().parents[1]
        subprocess.run(["node", "--test", "tests/test_basic.mjs"], cwd=repo, check=True)
