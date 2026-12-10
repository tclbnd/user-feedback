import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bptwal_asan"


class TestAsan(unittest.TestCase):
    def test_split_merge_and_crash_recovery_asan(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "db"
            lines = [f"OPEN {db} 4", "TX_BEGIN 1"]
            for i in range(40):
                lines.append(f"TX_PUT 1 {i * 3} {i}")
            lines += ["TX_COMMIT 1", "TX_BEGIN 2"]
            for i in range(0, 40, 2):
                lines.append(f"TX_DEL 2 {i * 3}")
            lines += [
                "TX_COMMIT 2",
                "CHECK",
                "TX_BEGIN 3",
                "TX_PUT 3 999 999",
                "CRASH_REOPEN 7",
                "CHECK",
                "GET 999",
            ]
            p = Path(td) / "asan.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            self.assertNotIn("AddressSanitizer", r.stderr)
            self.assertNotIn("UndefinedBehaviorSanitizer", r.stderr)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[-2]["valid"] and outs[-2]["keys"] == 20)
            self.assertFalse(outs[-1]["found"])


if __name__ == "__main__":
    unittest.main()
