#!/usr/bin/env python3
"""ASan + UBSan check for ebpfver."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "ebpfver_asan"

_SCRATCH = ROOT / ".tmp-tests"
_SCRATCH.mkdir(exist_ok=True)
tempfile.tempdir = str(_SCRATCH)

# A spread of programs covering every abstract-domain feature and every error
# class, run against the sanitizer build to prove there is no UB / OOB access
# inside the verifier itself.
PROGRAMS = [
    ["MOV_IMM R0 1", "EXIT"],
    [
        "MOV_REG R3 R1",
        "ADD_IMM R3 8",
        "JCC_REG GT R3 R2 5",
        "LDX 4 R0 R1 4",
        "EXIT",
        "MOV_IMM R0 0",
        "EXIT",
    ],
    [
        "MOV_IMM R3 1",
        "STX 4 R10 -8 R3",
        "LDX 8 R0 R10 -8",
        "EXIT",
    ],
    ["MOV_IMM R0 0", "ADD_IMM R0 1", "JCC_IMM LT R0 4 1", "EXIT"],
    [
        "MOV_IMM R3 -1",
        "MOV_REG R4 R1",
        "ADD_REG R4 R3",
        "ADD_IMM R4 0",
        "MOV_IMM R0 1",
        "EXIT",
    ],
    ["MOV_IMM R3 -1", "MOV_IMM R4 1", "LSH_REG R4 R3", "MOV_IMM R0 1", "EXIT"],
    ["MOV_IMM R0 5", "MOD_IMM R0 0", "EXIT"],
    [
        "MOV_IMM R3 1",
        "MOV_IMM R4 2",
        "JCC_REG NE R3 R4 4",
        "MOV_IMM R0 0",
        "EXIT",
        "MOV_IMM R0 1",
        "EXIT",
    ],
    [
        "MOV_REG R3 R1",
        "STX 8 R10 -8 R3",
        "LDX 8 R4 R10 -8",
        "LDX 4 R5 R4 0",
        "MOV_IMM R0 1",
        "EXIT",
    ],
    [
        "MOV_IMM R3 64",
        "STX 8 R10 -16 R3",
        "LDX 8 R4 R10 -16",
        "MOV_IMM R0 7",
        "DIV_REG R0 R4",
        "EXIT",
    ],
    [
        # Dynamic stack offsets, mixed scalar/pointer spills and joins.
        "MOV_IMM R3 -5",
        "MOV_REG R7 R10",
        "ADD_IMM R7 -64",
        "MOV_REG R8 R7",
        "ADD_IMM R8 8",
        "STX 8 R8 0 R3",
        "LDX 8 R9 R8 0",
        "MOV_REG R4 R1",
        "STX 8 R7 0 R4",
        "LDX 8 R5 R7 0",
        "MOV_IMM R0 1",
        "EXIT",
    ],
    [
        # Signed narrowing, mask-driven shifts and modulo chains.
        "MOV_IMM R3 300",
        "AND_IMM R3 7",
        "LSH_IMM R3 2",
        "ARSH_IMM R3 1",
        "MOV_IMM R0 11",
        "XOR_IMM R0 0x5a5a",
        "MOD_IMM R0 7",
        "DIV_IMM R3 3",
        "MOV_IMM R4 1",
        "OR_REG R4 R3",
        "EXIT",
    ],
]


def run_program(lines):
    with tempfile.TemporaryDirectory(dir=str(_SCRATCH)) as td:
        p = Path(td) / "prog.ebpf"
        p.write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([str(BIN), "check", str(p)], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=30)
    assert "AddressSanitizer" not in r.stderr, r.stderr
    assert "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
    assert "runtime error" not in r.stderr, r.stderr
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    json.loads(r.stdout.strip().splitlines()[-1])


def main():
    for prog in PROGRAMS:
        run_program(prog)
    r = subprocess.run([str(BIN), "bench"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"rc={r.returncode}\nout={r.stdout}\nerr={r.stderr}"
    assert "AddressSanitizer" not in r.stderr and "UndefinedBehaviorSanitizer" not in r.stderr, r.stderr
    data = json.loads(r.stdout.strip().splitlines()[-1])
    assert data["ok"] is True and data["accepted"] == 25 and data["rejected"] == 15, data
    print("asan tests passed")


if __name__ == "__main__":
    main()
