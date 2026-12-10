#!/usr/bin/env python3
"""Basic test suite for ebpfver."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "ebpfver"


def check_prog(lines, expect_rc=0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "prog.ebpf"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "check", str(p)], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        assert r.returncode == expect_rc, f"rc={r.returncode} want={expect_rc}\nout={r.stdout}\nerr={r.stderr}"
        return json.loads(r.stdout.strip().splitlines()[-1])


def test_guarded_packet_and_div():
    res = check_prog([
        "MOV_REG R3 R1",
        "ADD_IMM R3 16",
        "JCC_REG GT R3 R2 9",
        "LDX 4 R4 R1 0",
        "AND_IMM R4 0x0f",
        "ADD_IMM R4 1",
        "MOV_IMM R0 100",
        "DIV_REG R0 R4",
        "EXIT",
        "MOV_IMM R0 0",
        "EXIT",
    ])
    assert res["ok"] is True and res["max_pkt_range"] >= 16, res


def test_packet_oob_rejected():
    res = check_prog([
        "MOV_REG R3 R1",
        "ADD_IMM R3 8",
        "JCC_REG GT R3 R2 5",
        "LDX 4 R0 R1 6",
        "EXIT",
        "MOV_IMM R0 0",
        "EXIT",
    ])
    assert res["ok"] is False and res["error"] == "PKT_OOB", res


def test_uninit_partial_stack_rejected():
    res = check_prog([
        "MOV_IMM R3 42",
        "STX 4 R10 -8 R3",
        "LDX 8 R0 R10 -8",
        "EXIT",
    ])
    assert res["ok"] is False and res["error"] == "UNINIT_STACK", res


def test_loop_rejected():
    res = check_prog([
        "MOV_IMM R0 0",
        "ADD_IMM R0 1",
        "JMP 1",
    ])
    assert res["ok"] is False and res["error"] == "LOOP_DETECTED", res


if __name__ == "__main__":
    test_guarded_packet_and_div()
    test_packet_oob_rejected()
    test_uninit_partial_stack_rejected()
    test_loop_rejected()
    print("basic tests passed")
