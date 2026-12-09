import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from test_basic import build, ent

BIN = Path("./ziphard_asan").resolve()


class TestAsan(unittest.TestCase):
    def decode(self, blob):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "t.zph"
            p.write_bytes(blob)
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.stderr, "")
            return r.returncode, json.loads(r.stdout)

    def test_valid_small_asan(self):
        raw = b"abcdef"
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        nb = b"a.txt"
        out = bytearray(b"ZPHD01\x00\x00")
        out += struct.pack("<4sBBHIIII", b"LFH1", 0, 0, len(nb), len(raw), len(raw), crc, 0) + nb + raw
        cd_off = len(out)
        cd = struct.pack("<4sBBHIIIQI", b"CDH1", 0, 0, len(nb), len(raw), len(raw), crc, 8, 0) + nb
        out += cd + struct.pack("<4sIQII", b"ZPEO", 1, cd_off, len(cd), 0)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.zph"
            p.write_bytes(bytes(out))
            r = subprocess.run([str(BIN), "decode", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
            self.assertTrue(json.loads(r.stdout)["ok"])

    def test_adversarial_bitstreams_asan(self):
        # malformed LZ77 streams must be rejected without any UB/OOB access
        cases = [
            bytes([0x80, 0, 0]),                 # dist == 0
            bytes([0x80]),                       # truncated match header
            bytes([0x80, 0xFF, 0xFF]),           # dist = 65535 > 32768
            bytes([0x80, 0, 1]),                 # dist > out_pos
            bytes([127]),                        # literal run with no data
            bytes([3]) + b"ab",                  # literal run short
            bytes([0xFF, 0, 1]),                 # match len 130, no output yet
            bytes([0]) + b"a" + bytes([0x80]),   # dangling match tag
        ]
        for comp in cases:
            rc, d = self.decode(build([ent("a", 1, b"aaaa", comp)]))
            self.assertEqual(rc, 1, (comp, d))
            self.assertEqual(d["error"], "BAD_BITSTREAM", (comp, d))

    def test_adversarial_structure_asan(self):
        # truncated / overlapping / dual-table-confused archives
        self.decode(b"")
        self.decode(b"ZPHD01")
        self.decode(b"ZPHD01\x00\x00" + b"\xff" * 24)
        blob = bytearray(build([ent("a", raw=b"zzzz"), ent("b", raw=b"y")]))
        cd_off = struct.unpack("<Q", blob[-24 + 8:-24 + 16])[0]
        blob[cd_off + 33 + 20:cd_off + 33 + 28] = struct.pack("<Q", 8)
        rc, d = self.decode(bytes(blob))
        self.assertEqual((rc, d["error"]), (1, "OVERLAP_BOMB"))
        # huge claimed lengths / offsets must not cause OOB reads
        rc, d = self.decode(build([ent("a", cdh={"loff": 0xFFFFFFFFFFFFFFF0})]))
        self.assertEqual((rc, d["error"]), (1, "BAD_OFFSET"))
        rc, d = self.decode(build([ent("a"), ent("b")], eocd={"cd_off": 0xFFFFFFFFFFFFFFFF}))
        self.assertEqual((rc, d["error"]), (1, "BAD_OFFSET"))

    def test_many_entries_asan(self):
        # max-size directory with duplicate detection and overlap sorting active
        entries = [ent("dir%04d/f%04d" % (i // 256, i), raw=b"x") for i in range(2048)]
        rc, d = self.decode(build(entries))
        self.assertEqual(rc, 0, d)
        self.assertEqual(d["entries"], 2048)

    def test_bench_archive_asan(self):
        # generate a mixed-codec archive the same way the bench does and decode it
        entries = []
        for i in range(8):
            raw = bytes(((i * 31 + j * 17 + (j >> 5)) & 0xFF) for j in range(4096))
            if i & 1:
                comp = bytearray()
                for j in range(0, len(raw), 128):
                    lit = raw[j:j + 128]
                    comp.append(len(lit) - 1)
                    comp += lit
                entries.append(ent("p%02d" % i, 1, raw, bytes(comp)))
            else:
                entries.append(ent("p%02d" % i, 0, raw))
        rc, d = self.decode(build(entries))
        self.assertEqual(rc, 0, d)
        self.assertEqual(d["raw_bytes"], 8 * 4096)


if __name__ == "__main__":
    unittest.main()
