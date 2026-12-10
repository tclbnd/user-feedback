import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = os.environ.get("WASMCHK_BIN", str(ROOT / "wasmchk"))


class BasicWasmTest(unittest.TestCase):
    def test_verify_and_exec_add(self):
        r1 = subprocess.run([BIN, "verify", str(ROOT / "examples/add.wat")], capture_output=True, text=True, check=True)
        self.assertEqual(r1.stdout.strip(), "VERIFY OK")
        r2 = subprocess.run([BIN, "exec", str(ROOT / "examples/add.wat"), "1000", "3", "4"], capture_output=True, text=True, check=True)
        self.assertEqual(r2.stdout.strip(), "OK 70")


if __name__ == "__main__":
    unittest.main()
