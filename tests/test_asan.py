import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rv32trace_asan"


def I(imm, rs1, f3, rd, op=0x13):
    return ((imm & 0xFFF) << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op


def R(f7, rs2, rs1, f3, rd, op=0x33):
    return (f7 << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op


def U(imm, rd, op=0x37):
    return (imm & 0xFFFFF000) | (rd << 7) | op


def S(imm, rs2, rs1, f3, op=0x23):
    u = imm & 0xFFF
    return ((u >> 5) << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | ((u & 0x1F) << 7) | op


def run_image(text):
    fd, path = tempfile.mkstemp(suffix=".img", dir=str(ROOT))
    with os.fdopen(fd, "w") as f:
        f.write(text)
    try:
        r = subprocess.run([str(BIN), "run", path], capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(path)
    assert "runtime error" not in r.stderr, r.stderr
    assert "ERROR: AddressSanitizer" not in r.stderr, r.stderr
    return r


def make_image(words, extra_pages=(), max_steps=1000):
    lines = ["ENTRY 0x1000", f"MAX_STEPS {max_steps}", "PAGE 0x1000 RX"]
    lines += [f"PAGE 0x{b:x} {p}" for b, p in extra_pages]
    lines += [f"WORD 0x{0x1000 + 4 * i:x} 0x{w:08x}" for i, w in enumerate(words)]
    return "\n".join(lines) + "\n"


def main():
    r = subprocess.run([str(BIN), "unknown"], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
    assert r.returncode == 1 and json.loads(r.stdout.strip()) == {"ok": False, "error": "INVALID"}

    # 消毒构建下执行含访存、乘除边界与系统调用的程序
    words = [
        U(0x2000, 5), I(-1, 0, 0, 6), S(0, 6, 5, 2), I(0, 5, 2, 7, 0x03),
        U(0x80000000, 10), I(-1, 0, 0, 11),
        R(1, 11, 10, 4, 12), R(1, 0, 10, 5, 13), R(1, 11, 10, 1, 14),
        I(65, 0, 0, 10), I(1, 0, 0, 17), 0x73,
        I(0, 0, 0, 10), I(93, 0, 0, 17), 0x73,
    ]
    r = run_image(make_image(words, extra_pages=[(0x2000, "RW")]))
    j = json.loads(r.stdout)
    assert r.returncode == 0 and j["trap"] == "HALT" and j["stdout_hex"] == "41"
    assert j["regs"][7] == 0xFFFFFFFF and j["regs"][12] == 0x80000000

    # 消毒构建下触发各类陷阱路径
    r = run_image(make_image([U(0x1000, 5), S(0, 0, 5, 2)]))
    assert json.loads(r.stdout)["trap"] == "WRITE_FAULT"
    r = run_image(make_image([0xFFFFFFFF]))
    assert json.loads(r.stdout)["trap"] == "ILLEGAL_INSN"

    # 消毒构建下完整跑一遍内置基准
    r = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=120)
    assert "runtime error" not in r.stderr, r.stderr
    assert "ERROR: AddressSanitizer" not in r.stderr, r.stderr
    j = json.loads(r.stdout)
    assert r.returncode == 0 and j["ok"] and j["invariants_ok"] and j["total_steps"] >= 500000
    print("test_asan OK")


if __name__ == "__main__":
    main()
