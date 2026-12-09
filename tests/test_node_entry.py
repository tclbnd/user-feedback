import subprocess
import unittest
from pathlib import Path


class NodeEntryTest(unittest.TestCase):
    def test_basic_suite(self):
        subprocess.run(
            ["node", "--test", "tests/test_basic.mjs"],
            cwd=Path(__file__).resolve().parents[1],
            check=True,
            capture_output=True,
        )
