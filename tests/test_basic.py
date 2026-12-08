import json, struct, subprocess, tempfile, unittest, zlib
from pathlib import Path

MAGIC = b"BMD2\x7f\x01\r\n"


def make_minimal_valid():
    shstr = b"\x00.shstrtab\x00.text\x00.strtab\x00.symtab\x00.rela\x00"
    text = b"\x90" * 32
    strtab = b"\x00main\x00helper\x00"
    symtab = struct.pack("<IIII", 1, 1, 0, 16) + struct.pack("<IIII", 6, 1, 16, 16)
    rela = struct.pack("<IIII", 1, 4, 0, 1)
    secs = [
        (1, 2, 0, 0, shstr, len(shstr), 8),
        (11, 1, 2, 0, text, len(text), 8),
        (17, 2, 0, 0, strtab, len(strtab), 8),
        (25, 3, 0, 2, symtab, len(symtab), 8),
        (33, 4, 0, 3, rela, len(rela), 8),
    ]
    body = bytearray(40)
    sh = bytearray()
    for noff, stype, flags, link, data, ulen, align in secs:
        while len(body) % align:
            body.append(0)
        foff = len(body)
        body += data
        sh += struct.pack("<IIIIQIIII", noff, stype, flags, link, foff, len(data), ulen, align, zlib.crc32(data) & 0xFFFFFFFF)
    while len(body) % 8:
        body.append(0)
    sh_off = len(body)
    body += sh + struct.pack("<I", zlib.crc32(sh) & 0xFFFFFFFF)
    body[:40] = struct.pack("<8sHHIIIQII", MAGIC, 1, 0, len(secs), 0, 0, sh_off, 1, 0)
    return bytes(body)


class BasicBinModTest(unittest.TestCase):
    def test_valid_image(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.bmd"
            p.write_bytes(make_minimal_valid())
            r = subprocess.run(["./binmod", "inspect", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            j = json.loads(r.stdout)
            self.assertTrue(j["ok"])
            self.assertEqual(j["sections"], 5)
            self.assertEqual(j["symbols"], 2)
            self.assertEqual(j["relocs"], 1)

    def test_bad_magic(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.bmd"
            p.write_bytes(b"NOPE0000")
            r = subprocess.run(["./binmod", "inspect", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout)["error"], "BAD_MAGIC")

    def test_short_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.bmd"
            p.write_bytes(b"BMD")
            r = subprocess.run(["./binmod", "inspect", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)

    def test_deterministic_digest(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ok.bmd"
            p.write_bytes(make_minimal_valid())
            r1 = json.loads(subprocess.run(["./binmod", "inspect", str(p)], capture_output=True, text=True).stdout)
            r2 = json.loads(subprocess.run(["./binmod", "inspect", str(p)], capture_output=True, text=True).stdout)
            self.assertEqual(r1["digest"], r2["digest"])


if __name__ == "__main__":
    unittest.main()
