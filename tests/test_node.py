from pathlib import Path
import shutil
import subprocess
import unittest


class MedguardTests(unittest.TestCase):
    def test_node_suite(self):
        repo = Path(__file__).resolve().parents[1]
        node = shutil.which("node") or "node"
        subprocess.run([node, "--test", "tests/test_basic.mjs"], cwd=repo, check=True, timeout=15)
