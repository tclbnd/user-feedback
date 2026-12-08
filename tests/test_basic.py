import json, struct, subprocess, tempfile, unittest, zlib
from pathlib import Path


def make_frame(body: bytes, dict_items=()):
    flags = 1 if dict_items else 0
    dbytes = b"".join(struct.pack(">H", len(s)) + s for s in dict_items)
    meta = struct.pack(">BBHI", 1, flags, len(dict_items), len(body))
    crc = zlib.crc32(meta + dbytes + body) & 0xFFFFFFFF
    return b"MPX2" + meta + struct.pack(">I", crc) + dbytes + body


class BasicMsgPackXTest(unittest.TestCase):
    def test_valid_map_and_dict(self):
        body = (
            b"\x31" + struct.pack(">I", 2)
            + b"\x21\x00\x00" + b"\x11" + struct.pack(">Q", 42)
            + b"\x21\x00\x01" + b"\x20" + struct.pack(">I", 5) + b"hello"
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.mpx"
            p.write_bytes(make_frame(body, [b"id", b"msg"]))
            r = subprocess.run(["./msgpackx", "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            j = json.loads(r.stdout)
            self.assertTrue(j["ok"])
            self.assertEqual(j["frames"], 1)
            self.assertEqual(j["nodes"], 3)

    def test_valid_array_and_primitives(self):
        body = b"\x30" + struct.pack(">I", 3) + b"\x00\x01\x02"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "arr.mpx"
            p.write_bytes(make_frame(body))
            r = subprocess.run(["./msgpackx", "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0)
            self.assertEqual(json.loads(r.stdout)["nodes"], 4)

    def test_multi_frame_stream(self):
        f1 = make_frame(b"\x02")
        f2 = make_frame(b"\x10" + struct.pack(">q", -7))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "mf.mpx"
            p.write_bytes(f1 + f2)
            r = subprocess.run(["./msgpackx", "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0)
            self.assertEqual(json.loads(r.stdout)["frames"], 2)

    def test_bad_magic(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.mpx"
            p.write_bytes(b"NOPE0000")
            r = subprocess.run(["./msgpackx", "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")


if __name__ == "__main__":
    unittest.main()
