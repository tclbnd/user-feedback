import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from elffuzz.analyzer import analyze, run_bench
from elffuzz.builder import build_sample_elf


class TestBasic(unittest.TestCase):
    def test_inspect_basic_and_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.elf"
            p.write_bytes(build_sample_elf(endian="<", stripped=True))
            r = subprocess.run([sys.executable, "-B", "-m", "elffuzz", "inspect", str(p)], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            j = json.loads(r.stdout.strip())
            self.assertTrue(j["ok"])
            self.assertEqual(j["endian"], "lsb")
            self.assertTrue(j["pie"])

            bad = subprocess.run([sys.executable, "-B", "-m", "elffuzz", "unknown"], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(bad.returncode, 1)
            self.assertEqual(json.loads(bad.stdout.strip()), {"ok": False, "error": "INVALID"})


class TestForensics(unittest.TestCase):
    def test_endianness_and_dependencies(self):
        for endian, name in (("<", "lsb"), (">", "msb")):
            j = analyze(build_sample_elf(endian=endian))
            self.assertEqual(j["endian"], name)
            self.assertEqual(j["needed"], ["libc.so.6", "libcrypto.so.3"])
            self.assertEqual(j["symbols"], ["main", "malloc", "printf", "verify_sig"])
            self.assertEqual(j["dynsym_count"], 5)
            self.assertEqual(j["defined_symbols"], 2)
            self.assertEqual(j["imported_symbols"], 2)

    def test_hardening_properties(self):
        j = analyze(build_sample_elf(e_type=2, relro="none", nx=False, rwx=True, stripped=True))
        self.assertFalse(j["pie"])
        self.assertFalse(j["nx"])
        self.assertEqual(j["rwx_segments"], 1)
        self.assertEqual(j["relro"], "none")
        self.assertTrue(j["stripped"])

        j = analyze(build_sample_elf(e_type=3, relro="partial", nx=True, rwx=False, stripped=False))
        self.assertTrue(j["pie"])
        self.assertTrue(j["nx"])
        self.assertEqual(j["rwx_segments"], 0)
        self.assertEqual(j["relro"], "partial")
        self.assertFalse(j["stripped"])

    def test_dt_flags_gives_full_relro(self):
        raw = bytearray(build_sample_elf(e_type=3, relro="partial"))
        dyn_off = struct.unpack_from("<Q", raw, 64 + 56 + 8)[0]
        dyn_sz = struct.unpack_from("<Q", raw, 64 + 56 + 32)[0]
        pos = dyn_off
        while pos + 16 <= dyn_off + dyn_sz:
            tag = struct.unpack_from("<Q", raw, pos)[0]
            if tag == 0x6FFFFFFB:       # DT_FLAGS_1 -> DT_FLAGS (DF_BIND_NOW)
                struct.pack_into("<QQ", raw, pos, 30, 0x8)
                break
            pos += 16
        self.assertEqual(analyze(bytes(raw))["relro"], "full")

    def test_dt_hash_and_build_id_and_payload(self):
        j = analyze(build_sample_elf(use_gnu_hash=False, build_id=b"\x01\x02\x03\x04"))
        self.assertEqual(j["dynsym_count"], 5)
        self.assertEqual(j["build_id"], "01020304")
        plain = b"forensic_marker_v1"
        self.assertEqual(
            j["recovered_payload_sha"], hashlib.sha256(plain).hexdigest()[:16])

    def test_gnu_hash_with_only_undefined_symbols(self):
        j = analyze(build_sample_elf(defined_syms=(), imported_syms=("printf",)))
        self.assertEqual(j["dynsym_count"], 2)
        self.assertEqual(j["defined_symbols"], 0)
        self.assertEqual(j["imported_symbols"], 1)

    def test_no_forensic_note(self):
        j = analyze(build_sample_elf(secret=b""))
        self.assertEqual(j["recovered_payload_sha"], "")

    def test_reloc_hash_matches_manual_simulation(self):
        j = analyze(build_sample_elf(e_type=3))
        base = 0x400000
        lines = [
            "%016x:8::%016x\n" % (base + 0x3000, base + 0x1100),
            "%016x:1:main:%016x\n" % (base + 0x3008, base + 0x1100 + 16),
            "%016x:6:printf:%016x\n" % (base + 0x3010, base),
            "%016x:7:printf:%016x\n" % (base + 0x3100, base),
            "%016x:7:malloc:%016x\n" % (base + 0x3108, base),
        ]
        h = 0xCBF29CE484222325
        for line in lines:
            for b in line.encode():
                h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
        self.assertEqual(j["reloc_count"], 5)
        self.assertEqual(j["reloc_hash"], "%016x" % h)


def _rebase_vaddrs(raw, delta):
    """Shift every virtual address by ``delta`` while keeping file offsets.

    This makes ``p_vaddr != p_offset`` so the address mapping logic is
    genuinely exercised (the default builder keeps them equal).
    """
    raw = bytearray(raw)
    e_phoff = struct.unpack_from("<Q", raw, 32)[0]
    e_phnum = struct.unpack_from("<H", raw, 56)[0]
    dyn_off = dyn_sz = None
    note_segments = []
    for i in range(e_phnum):
        base = e_phoff + i * 56
        p_type = struct.unpack_from("<I", raw, base)[0]
        if p_type == 1:                     # PT_LOAD
            struct.pack_into("<Q", raw, base + 16,
                             struct.unpack_from("<Q", raw, base + 16)[0] + delta)
        elif p_type == 2:                   # PT_DYNAMIC
            dyn_off = struct.unpack_from("<Q", raw, base + 8)[0]
            dyn_sz = struct.unpack_from("<Q", raw, base + 32)[0]
        elif p_type == 4:                   # PT_NOTE
            start = struct.unpack_from("<Q", raw, base + 8)[0]
            size = struct.unpack_from("<Q", raw, base + 32)[0]
            note_segments.append((start, size))

    pos = dyn_off
    while pos + 16 <= dyn_off + dyn_sz:
        tag = struct.unpack_from("<Q", raw, pos)[0]
        if tag in (5, 6, 4, 7, 23, 0x6FFFFEF5):
            value = struct.unpack_from("<Q", raw, pos + 8)[0]
            struct.pack_into("<Q", raw, pos + 8, value + delta)
        elif tag == 0:
            break
        pos += 16

    for seg_start, seg_size in note_segments:
        seg_off = seg_start
        while seg_off + 12 <= seg_start + seg_size:
            namesz, descsz, ntype = struct.unpack_from("<III", raw, seg_off)
            desc_off = seg_off + 12 + ((namesz + 3) & ~3)
            if ntype == 0x5151:
                payload_vaddr = struct.unpack_from("<Q", raw, desc_off)[0]
                struct.pack_into("<Q", raw, desc_off, payload_vaddr + delta)
            seg_off += 12 + ((namesz + 3) & ~3) + ((descsz + 3) & ~3)
    return bytes(raw)


class TestAddressMapping(unittest.TestCase):
    def test_nonzero_vaddr_offset_bias(self):
        baseline = analyze(build_sample_elf())
        rebased = analyze(_rebase_vaddrs(build_sample_elf(), 0x10000))
        for key in ("endian", "pie", "nx", "rwx_segments", "relro", "stripped",
                    "build_id", "needed", "dynsym_count", "defined_symbols",
                    "imported_symbols", "symbols", "reloc_count",
                    "recovered_payload_sha"):
            self.assertEqual(rebased[key], baseline[key], key)


class TestMalformed(unittest.TestCase):
    def test_all_malformed_classes_rejected(self):
        from elffuzz.analyzer import _malformed_samples
        samples = _malformed_samples()
        self.assertEqual(len(samples), 12)
        for index, raw in enumerate(samples):
            with self.assertRaises(Exception, msg="sample %d" % index):
                analyze(raw)

    def test_cli_rejects_truncated_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.elf"
            p.write_bytes(b"\x7fELF" + b"\x00" * 10)
            r = subprocess.run([sys.executable, "-B", "-m", "elffuzz", "inspect", str(p)], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(json.loads(r.stdout.strip()), {"ok": False, "error": "INVALID"})


class TestBenchmark(unittest.TestCase):
    def test_bench_deterministic_and_within_budget(self):
        first = run_bench()
        second = run_bench()
        self.assertTrue(first["ok"])
        self.assertEqual(first["samples"], 800)
        self.assertEqual(first["rejected_malformed"], 12)
        self.assertEqual(first["checksum"], second["checksum"])
        self.assertLessEqual(first["seconds"], 0.45)
        self.assertLessEqual(first["peak_rss_bytes"], 96 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()

