import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Commands(unittest.TestCase):
    def test_three_live_nodes(self):
        rows = """CONFIG 3 2 8 1 0 1200
NODE 0
NODE 2
NODE 7
LINK 0 2
LINK 0 7
LINK 2 7
FIND_NODE 0 3
STORE 0 3 wave
FIND_VALUE 7 3
"""
        with tempfile.TemporaryDirectory() as folder:
            case = Path(folder) / "network.case"
            case.write_text(rows, encoding="utf-8")
            result = subprocess.run([str(ROOT / "kademlia"), "run", str(case)],
                                    capture_output=True, text=True, check=True, timeout=15)
        find, store, fetch = map(json.loads, result.stdout.splitlines())
        self.assertEqual(find["ids"], [2, 0, 7])
        self.assertEqual(store["ids"], find["ids"])
        self.assertEqual(fetch["value"], "wave")
        self.assertEqual(fetch["version"], store["version"])


if __name__ == "__main__":
    unittest.main()
