#!/usr/bin/env python3
"""Basic tests for http2frame."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "http2frame"


def run_bin(args, expect_rc=0):
    r = subprocess.run([str(BIN)] + args, capture_output=True, text=True, timeout=20)
    assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc} out={r.stdout} err={r.stderr}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_encode_and_multi_chunk_parse():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        sc = td / "s.txt"
        hb = td / "s.h2bin"
        sc.write_text("\n".join([
            "SETTINGS 1 4096",
            "HEADERS 1 0 10 :method=GET;:scheme=https;:path=/hello;x-custom=abc123",
            "DATA 1 1 4 payload_body",
            "HEADERS 3 1 8 :method=POST;:scheme=https;:path=/hello;x-custom=abc123",
            "WINDOW_UPDATE 0 17",
            "PING 0 12345678",
        ]) + "\n", encoding="ascii")
        enc = run_bin(["encode", str(sc), str(hb)])
        assert enc["frames"] >= 6
        r_full = run_bin(["parse", str(hb), "full"])
        r_1b = run_bin(["parse", str(hb), "1"])
        r_mix = run_bin(["parse", str(hb), "1,2,5,11"])
        assert r_full == r_1b == r_mix, (r_full, r_1b, r_mix)
        assert r_full["streams"] == 2 and r_full["headers_decoded"] == 8 and r_full["data_bytes"] == 12


if __name__ == "__main__":
    test_encode_and_multi_chunk_parse()
    print("test_basic: OK")
