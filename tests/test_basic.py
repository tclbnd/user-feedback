import subprocess
import unittest
from pathlib import Path


class ScadaCliTests(unittest.TestCase):
    def test_node_suite(self):
        subprocess.run(["node", "--test", "tests/test_basic.mjs"],
                       cwd=Path(__file__).resolve().parents[1], check=True)
