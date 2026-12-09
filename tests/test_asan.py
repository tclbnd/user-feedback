import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path


class AsanAsnPackTests(unittest.TestCase):
    def test_malformed_lz_backref_no_crash(self):
        # codec=1 with dist=500 > out_pos=0 (must return BAD_BITSTREAM cleanly under ASan)
        bad_comp = b"\x80\x01\xf4"
        pkg = struct.pack("<8sII", b"ASNP01\x00\x00", 1, 0) + struct.pack("<BBIII", 1, 0, 10, len(bad_comp), 0) + bad_comp
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "mal.asnp"
            p.write_bytes(pkg)
            r = subprocess.run(["./asnpack_asan", "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_BITSTREAM")


if __name__ == "__main__":
    unittest.main()
