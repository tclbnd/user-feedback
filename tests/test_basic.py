#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "cborsec"


def run_bin(args, expect_rc=0):
    r = subprocess.run([str(BIN)] + args, cwd=str(ROOT), capture_output=True, text=True, timeout=30)
    assert r.returncode == expect_rc, f"{args}: rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_canonical_roundtrip_and_order():
    with tempfile.TemporaryDirectory() as td:
        jp = Path(td) / "in.json"
        cp = Path(td) / "out.cbor"
        # RFC 8949 bytewise key order: "a" (61 61) < "b" (61 62) < "aa" (62 61 61)
        jp.write_text('{"aa":1,"b":1.5,"a":-42}\n', encoding="utf-8")
        enc = run_bin(["encode", str(jp), str(cp)])
        assert enc["ok"] is True and enc["bytes"] > 0, enc
        dec = run_bin(["decode", str(cp)])
        assert dec["ok"] is True and dec["sha_fnv"] == enc["sha_fnv"], dec
        assert dec["json"] == '{"a":-42,"b":1.5,"aa":1}', dec


def test_adversarial_reject():
    with tempfile.TemporaryDirectory() as td:
        # Non-canonical uint 5 with 1-byte arg
        p1 = Path(td) / "nc.cbor"
        p1.write_bytes(bytes([0x18, 0x05]))
        r1 = run_bin(["decode", str(p1)], expect_rc=1)
        assert r1["error"] == "NON_CANONICAL", r1

        # Overlong UTF-8
        p2 = Path(td) / "utf8.cbor"
        p2.write_bytes(bytes([0x62, 0xC0, 0xAF]))
        r2 = run_bin(["decode", str(p2)], expect_rc=1)
        assert r2["error"] == "BAD_UTF8", r2

        # Duplicate key
        p3 = Path(td) / "dup.cbor"
        p3.write_bytes(bytes([0xA2, 0x61, ord("a"), 0x01, 0x61, ord("a"), 0x02]))
        r3 = run_bin(["decode", str(p3)], expect_rc=1)
        assert r3["error"] == "DUPLICATE_KEY", r3


if __name__ == "__main__":
    test_canonical_roundtrip_and_order()
    test_adversarial_reject()
    print("basic tests passed")
