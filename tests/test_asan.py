import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path("./wasmchk_asan").resolve()


class TestAsan(unittest.TestCase):
    def test_valid_empty_module_asan(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "empty.wasm"
            p.write_bytes(b"\x00asm\x01\x00\x00\x00")
            r = subprocess.run([str(BIN), "verify", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
            self.assertTrue(json.loads(r.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
