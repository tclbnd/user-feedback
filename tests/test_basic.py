import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

BIN = Path("./wasmchk").resolve()


def uleb(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            return bytes(out)


def sec(sid, body):
    return bytes([sid]) + uleb(len(body)) + body


class TestBasic(unittest.TestCase):
    def test_valid_minimal_module(self):
        # 1 type () -> i32, 1 func using type 0, 1 mem (min 1, max 2), 1 export "run" -> func 0, 1 code body
        t_sec = sec(1, uleb(1) + b"\x60\x00\x01\x7f")
        f_sec = sec(3, uleb(1) + uleb(0))
        m_sec = sec(5, uleb(1) + b"\x01" + uleb(1) + uleb(2))
        e_sec = sec(7, uleb(1) + uleb(3) + b"run\x00" + uleb(0))
        body = b"\x00\x41\x2a\x0b"  # 0 locals, i32.const 42, end
        c_sec = sec(10, uleb(1) + uleb(len(body)) + body)
        raw = b"hellohello"
        comp = bytes([4]) + b"hello" + bytes([0x82, 0, 5])
        z_payload = uleb(5) + b"zdata" + struct.pack("<III", len(raw), len(comp), zlib.crc32(raw) & 0xFFFFFFFF) + comp
        z_sec = sec(0, z_payload)
        mod = b"\x00asm\x01\x00\x00\x00" + t_sec + f_sec + m_sec + e_sec + c_sec + z_sec
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.wasm"
            p.write_bytes(mod)
            r = subprocess.run([str(BIN), "verify", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            d = json.loads(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual((d["types"], d["funcs"], d["exports"], d["zdata_bytes"]), (1, 1, 1, 10))

    def test_bad_magic(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.wasm"
            p.write_bytes(b"NOPE\x01\x00\x00\x00")
            r = subprocess.run([str(BIN), "verify", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")


if __name__ == "__main__":
    unittest.main()
