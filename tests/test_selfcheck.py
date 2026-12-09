import subprocess
import unittest
from pathlib import Path


class NodeChecks(unittest.TestCase):
    def test_repository(self):
        top = Path(__file__).resolve().parents[1]
        subprocess.run(["node", "--test", "tests/test_basic.mjs"], cwd=top, check=True)
