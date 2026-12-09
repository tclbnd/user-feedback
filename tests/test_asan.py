import json
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path("./tlsrec_asan").resolve()


class TestAsan(unittest.TestCase):
    def test_basic_asan(self):
        rec = struct.pack(">BHH", 23, 0x0303, 4) + b"ping"
        frm = struct.pack(">2sBBHH", b"TL", 1, 0, 2, len(rec)) + rec
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.bin"
            p.write_bytes(frm)
            r = subprocess.run([str(BIN), "parse", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
            evs = [json.loads(l) for l in r.stdout.strip().splitlines()]
            self.assertEqual(evs[0]["type"], "app_data")


if __name__ == "__main__":
    unittest.main()
