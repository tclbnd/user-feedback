#!/usr/bin/env python3
"""Exhaustive correctness / malformed-input / fuzz tests for colscan."""
import json
import os
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / ("colscan_asan" if os.environ.get("ASAN_BIN") else "colscan")
FNV_OFF = 14695981039346656037
FNV_PRIME = 1099511628211
MASK64 = (1 << 64) - 1


def run(args, expect_rc=None, timeout=30):
    r = subprocess.run([str(BIN)] + args, capture_output=True, text=True, timeout=timeout)
    if "Sanitizer" in r.stderr or "runtime error" in r.stderr:
        raise AssertionError(f"sanitizer issue: {r.stderr}")
    if expect_rc is not None:
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} {r.stdout} {r.stderr}"
    out = r.stdout.strip().splitlines()
    return r.returncode, (json.loads(out[-1]) if out else None), r.stderr


def write_tsv(td, name, header, rows):
    p = Path(td) / name
    lines = ["\t".join(header)]
    for r in rows:
        lines.append("\t".join(r))
    p.write_text("\n".join(lines) + "\n", encoding="ascii")
    return p


def fnv_hash(header, rows):
    types = [h.split(":")[1] for h in header]
    h = FNV_OFF

    def step(b):
        nonlocal h
        h = ((h ^ b) * FNV_PRIME) & MASK64

    for r in rows:
        for f, ty in zip(r, types):
            text = "<NULL>" if f == "\\N" else f
            for ch in text:
                step(ord(ch))
            step(0x1F)
        step(0x0A)
    return "%016x" % h


def main():
    random.seed(12345)
    tmp_base = os.environ.get("COLSCAN_TMP")
    if not tmp_base or not os.path.isdir(tmp_base):
        tmp_base = str(ROOT.parent / "tmp")
    os.makedirs(tmp_base, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tmp_base) as td:
        # ---------- 1. round-trip with all encodings / nulls / negatives
        header = ["a:INT", "b:STR", "c:INT", "d:STR"]
        rows = []
        nulls = 0
        for i in range(20000):
            a = str(-(i * 7) - 3) if i % 3 else str(i)
            b = "\\N" if i % 11 == 0 else f"grp_{i % 6}"
            c = "\\N" if i % 5 == 0 else str((i * 13 - 99999) * (-1 if i % 2 else 1))
            d = f"s{i % 50}"
            if b == "\\N":
                nulls += 1
            if c == "\\N":
                nulls += 1
            rows.append([a, b, c, d])
        tsv = write_tsv(td, "big.tsv", header, rows)
        cb = Path(td) / "big.colbin"
        rc, enc, _ = run(["encode", str(tsv), str(cb)], 0)
        assert enc["rows"] == 20000 and enc["cols"] == 4
        assert enc["compression_ratio"] >= 2.0, enc
        rc, dec, _ = run(["decode", str(cb)], 0)
        assert dec["valid"] and dec["rows"] == 20000
        assert dec["null_cells"] == nulls, (dec["null_cells"], nulls)
        assert dec["row_hash"] == fnv_hash(header, rows), (dec["row_hash"], fnv_hash(header, rows))
        print("1 round-trip + FNV hash OK")

        # ---------- 2. min/max int64 boundary values
        h2 = ["x:INT"]
        r2 = [["-9223372036854775808"], ["9223372036854775807"], ["0"], ["-1"]]
        t2 = write_tsv(td, "b.tsv", h2, r2)
        c2 = Path(td) / "b.colbin"
        run(["encode", str(t2), str(c2)], 0)
        rc, d2, _ = run(["decode", str(c2)], 0)
        assert d2["row_hash"] == fnv_hash(h2, r2)
        print("2 int64 boundary OK")

        # ---------- 3. malformed TSV inputs -> rc 1
        bad_tsv_cases = {
            "nohdr.tsv": "",
            "badtype.tsv": "x:FLOAT\n1\n",
            "fieldcount.tsv": "a:INT\tb:INT\n1\n",
            "badint.tsv": "a:INT\nabc\n",
            "overflow.tsv": "a:INT\n99999999999999999999999\n",
            "badname.tsv": "a-b:INT\n1\n",
            "nonascii.tsv": "s:STR\ncafé\n",
            "tabstr.tsv": "s:STR\nx\ty\n",
            "blankrow.tsv": "a:INT\n1\n\n2\n",
        }
        for fn, content in bad_tsv_cases.items():
            p = Path(td) / fn
            p.write_text(content, encoding="utf-8")
            rc, out, _ = run(["encode", str(p), str(Path(td) / "o.colbin")], 1)
            assert out == {"error": "INVALID"}, (fn, out)
        print("3 malformed TSV rejected OK")

        # ---------- 4. truncated files at every cut point
        raw = cb.read_bytes()
        for cut in range(0, len(raw), max(1, len(raw) // 40)):
            p = Path(td) / "trunc.colbin"
            p.write_bytes(raw[:cut])
            rc, out, _ = run(["decode", str(p)], 1)
            assert out == {"error": "INVALID"}, cut
        # one-byte truncations of the tail too
        for cut in (len(raw) - 1, len(raw) - 4, len(raw) - 5, len(raw) - 8):
            p = Path(td) / "trunc2.colbin"
            p.write_bytes(raw[:cut])
            rc, out, _ = run(["decode", str(p)], 1)
            assert out == {"error": "INVALID"}
        print("4 truncation rejection OK")

        # ---------- 5. random byte flips -> always safe rejection
        for trial in range(120):
            buf = bytearray(raw)
            # flip 1-3 random bytes (avoid guaranteed-identical no-op)
            for _ in range(random.randint(1, 3)):
                idx = random.randrange(len(buf))
                buf[idx] ^= random.randint(1, 255)
            p = Path(td) / "flip.colbin"
            p.write_bytes(bytes(buf))
            rc, out, err = run(["decode", str(p)], 1)
            assert out == {"error": "INVALID"}, (trial, out)
        print("5 byte-flip fuzz (120 cases) OK")

        # ---------- 6. header / magic / version corruption
        for idx in range(4):
            buf = bytearray(raw)
            buf[idx] ^= 0xFF
            p = Path(td) / "magic.colbin"
            p.write_bytes(bytes(buf))
            rc, out, _ = run(["decode", str(p)], 1)
            assert out == {"error": "INVALID"}
        buf = bytearray(raw)
        buf[5] = 0x02  # version bump
        Path(td, "ver.colbin").write_bytes(bytes(buf))
        rc, out, _ = run(["decode", str(Path(td, "ver.colbin"))], 1)
        assert out == {"error": "INVALID"}
        print("6 magic/version corruption OK")

        # ---------- 7. trailing garbage rejected
        Path(td, "garbage.colbin").write_bytes(raw + b"\x00\x01\x02\x03")
        rc, out, _ = run(["decode", str(Path(td, "garbage.colbin"))], 1)
        assert out == {"error": "INVALID"}
        print("7 trailing garbage OK")

        # ---------- 8. empty / tiny / random files
        for content in (b"", b"CLS", b"CLSB", os.urandom(64), os.urandom(1000)):
            p = Path(td, "rand.colbin")
            p.write_bytes(content)
            rc, out, _ = run(["decode", str(p)], 1)
            assert out == {"error": "INVALID"}
        print("8 empty/random files OK")

        # ---------- 9. query semantics + pruning counters
        q = Path(td) / "q.txt"
        q.write_text("WHERE c GE 0\nGROUP_BY b\nAGG COUNT *\n")
        rc, qr, _ = run(["query", str(cb), str(q)], 0)
        assert qr["op"] == "query"
        assert qr["groups_skipped"] + qr["groups_scanned"] == qr["groups_total"]
        # every group has c values spanning negatives..positives so GE 0 may
        # not prune; instead build a highly selective query
        q.write_text("WHERE a GT 100000000\nAGG COUNT *\n")
        rc, qr2, _ = run(["query", str(cb), str(q)], 0)
        # a is always small magnitude, so no row matches a huge bound
        assert qr2["matched_rows"] == 0 and qr2["result"] == 0
        assert qr2["groups_skipped"] == qr2["groups_total"]
        # SUM with no match must yield null, not a tampered zero
        q.write_text("WHERE a GT 100000000\nAGG SUM c\n")
        rc, qr2b, _ = run(["query", str(cb), str(q)], 0)
        assert qr2b["matched_rows"] == 0 and qr2b["result"] is None
        print("9 query pruning + counters OK")

        # ---------- 10. group-by sorted keys, NULL key, MIN/MAX null handling
        h3 = ["g:STR", "v:INT"]
        r3 = []
        for i in range(500):
            g = "\\N" if i % 13 == 0 else f"k{i % 4}"
            v = "\\N" if i % 7 == 0 else str(i - 250)
            r3.append([g, v])
        t3 = write_tsv(td, "g.tsv", h3, r3)
        c3 = Path(td) / "g.colbin"
        run(["encode", str(t3), str(c3)], 0)
        q3 = Path(td) / "q3.txt"
        q3.write_text("GROUP_BY g\nAGG MIN v\n")
        rc, qres, _ = run(["query", str(c3), str(q3)], 0)
        keys = list(qres["result"].keys())
        assert keys == sorted(keys), "group keys must be sorted"
        assert "<NULL>" in keys
        # brute-force expected MIN per key (NULL group key allowed; NULL v skipped)
        exp = {}
        for g, v in r3:
            if v != "\\N":
                exp.setdefault(g, []).append(int(v))
        for k, vals in exp.items():
            key = "<NULL>" if k == "\\N" else k
            assert qres["result"][key] == min(vals), key
        assert set(qres["result"].keys()) == {("<NULL>" if k == "\\N" else k) for k in exp}
        # MAX with no non-null match anywhere -> null
        q3.write_text("WHERE v GT 999999999\nAGG MAX v\n")
        rc, qm, _ = run(["query", str(c3), str(q3)], 0)
        assert qm["result"] is None and qm["matched_rows"] == 0
        print("10 group-by / NULL / MIN-MAX OK")

        # ---------- 11. invalid query files rejected
        bad_queries = {
            "q_badcol.txt": "WHERE nope EQ 1\nAGG COUNT *\n",
            "q_noagg.txt": "WHERE a EQ 1\n",
            "q_badop.txt": "WHERE a XX 1\nAGG COUNT *\n",
            "q_2agg.txt": "AGG COUNT *\nAGG SUM c\n",
            "q_sumstr.txt": "AGG SUM b\n",
            "q_intstr.txt": "WHERE a EQ hello\nAGG COUNT *\n",
            "q_2group.txt": "GROUP_BY b\nGROUP_BY d\nAGG COUNT *\n",
        }
        for fn, content in bad_queries.items():
            p = Path(td) / fn
            p.write_text(content)
            rc, out, _ = run(["query", str(cb), str(p)], 1)
            assert out == {"error": "INVALID"}, (fn, out)
        print("11 invalid queries rejected OK")

        # ---------- 12. crafted over-wide bit width / out-of-range dict index
        # (a) Every mutation strictly inside a CRC-covered payload byte range
        #     must be rejected by the row-group CRC.
        # Parse the wrapper to recover each payload's covered byte span.
        # Layout: magic(4) ver(2) cols(4) groups(4) rows(8) raw(8), then
        # column defs, then a trailing header CRC(4), then row groups.
        payload_spans = []
        assert raw[:4] == b"CLSB"
        ncol = struct.unpack_from("<I", raw, 6)[0]
        ngroups = struct.unpack_from("<I", raw, 10)[0]
        p = 30  # fixed header fields end here; column defs follow
        for _ in range(ncol):
            nlen = struct.unpack_from("<H", raw, p)[0]
            p += 2 + nlen + 1
        p += 4  # skip trailing header CRC -> first row group length prefix
        for _ in range(ngroups):
            plen = struct.unpack_from("<I", raw, p)[0]
            # p points at the u32 length prefix; payload bytes begin at p+4
            payload_spans.append((p + 4, p + 4 + plen))
            p = p + 4 + plen + 4  # length field + payload + crc field
        crafted_ok = 0
        for trial in range(120):
            buf = bytearray(raw)
            lo, hi = random.choice(payload_spans)
            idx = random.randrange(lo, hi)
            buf[idx] ^= random.randint(1, 255)  # guarantees a real bit change
            pf = Path(td) / "craft.colbin"
            pf.write_bytes(bytes(buf))
            rc, out, _ = run(["decode", str(pf)], 1)
            if out == {"error": "INVALID"}:
                crafted_ok += 1
        assert crafted_ok == 120, crafted_ok

        # (b) Even when an attacker recomputes a self-consistent CRC after
        #     tampering, structural / semantic validation must still reject
        #     any value that breaks encoding invariants.
        def crc32_ieee(data):
            import zlib
            return zlib.crc32(data) & 0xFFFFFFFF
        semantic_rejects = 0
        semantic_trials = 0
        for _ in range(120):
            buf = bytearray(raw)
            lo, hi = random.choice(payload_spans)
            idx = random.randrange(lo, hi)
            buf[idx] = random.randrange(256)
            # recompute the group CRC so CRC alone cannot catch it
            glen = hi - lo
            new_crc = crc32_ieee(bytes(buf[lo:lo + glen]))
            struct.pack_into("<I", buf, lo + glen, new_crc)
            pf = Path(td) / "craft2.colbin"
            pf.write_bytes(bytes(buf))
            rc, out, _err = run(["decode", str(pf)], None)
            semantic_trials += 1
            # Either rejected as invalid, or accepted only if the tamper
            # happened to produce an equivalent-but-valid stream. When it
            # decodes, the output must still be internally consistent.
            if rc == 1:
                assert out == {"error": "INVALID"}
                semantic_rejects += 1
            else:
                assert out["valid"] is True
        # A large majority of random payload edits break structural
        # invariants even after a forged-valid CRC; none may crash.
        assert semantic_rejects >= 90, semantic_rejects
        print("12 crafted payload corruption + forged-CRC OK")

        # ---------- 13. single-column all-null and all-equal tables
        h4 = ["n:INT"]
        r4 = [["\\N"]] * 100
        t4 = write_tsv(td, "null.tsv", h4, r4)
        c4 = Path(td) / "null.colbin"
        run(["encode", str(t4), str(c4)], 0)
        rc, d4, _ = run(["decode", str(c4)], 0)
        assert d4["null_cells"] == 100 and d4["row_hash"] == fnv_hash(h4, r4)
        q4 = Path(td) / "q4.txt"
        q4.write_text("WHERE n EQ 5\nAGG COUNT *\n")
        rc, qr4, _ = run(["query", str(c4), str(q4)], 0)
        assert qr4["matched_rows"] == 0 and qr4["groups_skipped"] == qr4["groups_total"]
        print("13 all-null column OK")

        # ---------- 14. CLI argument errors -> rc 2
        r = subprocess.run([str(BIN)], capture_output=True, text=True)
        assert r.returncode == 2
        r = subprocess.run([str(BIN), "frobnicate"], capture_output=True, text=True)
        assert r.returncode == 2
        r = subprocess.run([str(BIN), "encode", str(tsv)], capture_output=True, text=True)
        assert r.returncode == 2
        print("14 CLI exit codes OK")

        # ---------- 15. missing input file -> INVALID rc 1
        rc, out, _ = run(["decode", str(Path(td) / "does_not_exist.colbin")], 1)
        assert out == {"error": "INVALID"}
        print("15 missing file OK")

    print("test_robust: ALL OK")


if __name__ == "__main__":
    main()
