import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class InstrumentedCommands(unittest.TestCase):
    def test_unsigned_ids_and_full_bucket(self):
        rows = """CONFIG 2 2 42 2 100 2000
NODE 0
NODE 0xffffffffffffffff
NODE 0x8000000000000000
NODE 0x8000000000000001
LINK 0 0xffffffffffffffff
LINK 0 0x8000000000000000
LINK 0 0x8000000000000001
SEEN 0 0x8000000000000000
SEEN 0 0xffffffffffffffff
SEEN 0 0x8000000000000001
ROUTE 0 63
STORE 0 0xffffffffffffffff wave
FIND_VALUE 0 0xffffffffffffffff
"""
        with tempfile.TemporaryDirectory() as folder:
            case = Path(folder) / "network.case"
            case.write_text(rows, encoding="utf-8")
            result = subprocess.run([str(ROOT / "kademlia_asan"), "run", str(case)],
                                    capture_output=True, text=True, check=True, timeout=15)
        self.assertEqual(result.stderr, "")
        view = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(view[3]["ids"]), 2)
        self.assertEqual(view[-1]["ids"][0], (1 << 64) - 1)
        self.assertEqual(view[-1]["value"], "wave")


if __name__ == "__main__":
    unittest.main()
