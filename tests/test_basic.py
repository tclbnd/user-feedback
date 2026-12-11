import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rv32trace"


def I(imm, rs1, f3, rd, op=0x13):
    return ((imm & 0xFFF) << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op


def R(f7, rs2, rs1, f3, rd, op=0x33):
    return (f7 << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op


def U(imm, rd, op=0x37):
    return (imm & 0xFFFFF000) | (rd << 7) | op


def S(imm, rs2, rs1, f3, op=0x23):
    u = imm & 0xFFF
    return ((u >> 5) << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | ((u & 0x1F) << 7) | op


def J(imm, rd, op=0x6F):
    u = imm & 0x1FFFFF
    return (((u >> 20) & 1) << 31) | (((u >> 1) & 0x3FF) << 21) | \
           (((u >> 11) & 1) << 20) | (((u >> 12) & 0xFF) << 12) | (rd << 7) | op


def make_image(words, entry=0x1000, max_steps=1000, extra_pages=(), regs=(), data=()):
    lines = [f"ENTRY 0x{entry:x}", f"MAX_STEPS {max_steps}", "PAGE 0x1000 RX"]
    lines += [f"PAGE 0x{b:x} {p}" for b, p in extra_pages]
    lines += [f"WORD 0x{entry + 4 * i:x} 0x{w:08x}" for i, w in enumerate(words)]
    lines += [f"REG {i} 0x{v:x}" for i, v in regs]
    lines += [f"WORD 0x{a:x} 0x{v:08x}" for a, v in data]
    return "\n".join(lines) + "\n"


def run_image(text):
    fd, path = tempfile.mkstemp(suffix=".img", dir=str(ROOT))
    with os.fdopen(fd, "w") as f:
        f.write(text)
    try:
        r = subprocess.run([str(BIN), "run", path], capture_output=True, text=True, timeout=15)
    finally:
        os.unlink(path)
    return r


def run_json(text):
    r = run_image(text)
    assert r.returncode == 0, r.stdout
    return json.loads(r.stdout)


def test_invalid_command():
    r = subprocess.run([str(BIN), "unknown"], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert r.returncode == 1 and json.loads(r.stdout.strip()) == {"ok": False, "error": "INVALID"}


def test_halt_and_regs():
    words = [I(40, 0, 0, 10), I(2, 10, 0, 10), I(93, 0, 0, 17), 0x00000073]
    j = run_json(make_image(words))
    assert j["op"] == "run" and j["ok"] and j["trap"] == "HALT"
    assert j["exit_code"] == 42 and j["steps"] == 4 and j["a0"] == 42
    assert j["regs"][10] == 42 and j["regs"][0] == 0 and j["regs"][17] == 93
    assert j["stdout_hex"] == "" and len(j["trace_hash"]) == 16
    assert len(j["regs"]) == 32


def test_stdout_and_x0_zero():
    words = [I(5, 0, 0, 0), I(65, 0, 0, 10), I(1, 0, 0, 17), 0x73,
             I(0, 0, 0, 10), I(93, 0, 0, 17), 0x73]
    j = run_json(make_image(words))
    assert j["trap"] == "HALT" and j["regs"][0] == 0
    assert j["stdout_hex"] == "41" and j["exit_code"] == 0


def test_div_rem_edges():
    words = [
        U(0x80000000, 10),          # a0 = 0x80000000
        I(-1, 0, 0, 11),            # a1 = -1
        R(1, 11, 10, 4, 10),        # div  a0 = 0x80000000 (溢出特例)
        R(1, 11, 10, 6, 12),        # rem  a2 = 0
        R(1, 0, 10, 4, 13),         # div  a3 = a0 / 0 = 0xFFFFFFFF
        R(1, 0, 10, 6, 14),         # rem  a4 = a0 % 0 = a0
        R(1, 0, 10, 5, 15),         # divu a5 = 0xFFFFFFFF
        R(1, 0, 10, 7, 16),         # remu a6 = a0
        I(93, 0, 0, 17), 0x73,
    ]
    j = run_json(make_image(words))
    assert j["trap"] == "HALT"
    assert j["regs"][10] == 0x80000000 and j["regs"][12] == 0
    assert j["regs"][13] == 0xFFFFFFFF and j["regs"][14] == 0x80000000
    assert j["regs"][15] == 0xFFFFFFFF and j["regs"][16] == 0x80000000
    assert j["exit_code"] == -2147483648


def test_mulh_variants():
    words = [
        I(-1, 0, 0, 10),            # a0 = -1
        I(-1, 0, 0, 11),            # a1 = -1
        R(1, 11, 10, 1, 12),        # mulh   a2 = 0
        R(1, 11, 10, 2, 13),        # mulhsu a3 = 0xFFFFFFFF
        R(1, 11, 10, 3, 14),        # mulhu  a4 = 0xFFFFFFFE
        R(1, 11, 10, 0, 15),        # mul    a5 = 1
        I(93, 0, 0, 17), 0x73,
    ]
    j = run_json(make_image(words))
    assert j["regs"][12] == 0 and j["regs"][13] == 0xFFFFFFFF
    assert j["regs"][14] == 0xFFFFFFFE and j["regs"][15] == 1


def test_load_store_roundtrip():
    words = [
        U(0x2000, 5),               # t0 = 0x2000
        I(-1, 0, 0, 6),             # t1 = -1
        S(0, 6, 5, 2),              # sw t1, 0(t0)
        I(0, 5, 2, 7, 0x03),        # lw  t2 -> 0xFFFFFFFF
        I(0, 5, 0, 28, 0x03),       # lb  t3 -> 0xFFFFFFFF
        I(1, 5, 4, 29, 0x03),       # lbu t4 -> 255
        I(0, 5, 5, 30, 0x03),       # lhu t5 -> 65535
        I(0, 5, 1, 31, 0x03),       # lh  t6 -> 0xFFFFFFFF
        I(93, 0, 0, 17), 0x73,
    ]
    j = run_json(make_image(words, extra_pages=[(0x2000, "RW")]))
    assert j["trap"] == "HALT"
    assert j["regs"][7] == 0xFFFFFFFF and j["regs"][28] == 0xFFFFFFFF
    assert j["regs"][29] == 255 and j["regs"][30] == 65535 and j["regs"][31] == 0xFFFFFFFF


def test_write_fault():
    words = [U(0x1000, 5), S(0, 0, 5, 2)]  # sw x0, 0(t0) 写 RX 代码页
    j = run_json(make_image(words))
    assert j["trap"] == "WRITE_FAULT" and j["steps"] == 1


def test_read_fault():
    words = [U(0x4000, 5), I(0, 5, 2, 6, 0x03)]  # lw 自未映射页
    j = run_json(make_image(words))
    assert j["trap"] == "READ_FAULT" and j["steps"] == 1 and j["regs"][6] == 0


def test_exec_fault():
    words = [U(0x2000, 5), I(0, 5, 0, 0, 0x67)]  # jalr 跳入 RW 数据页
    j = run_json(make_image(words, extra_pages=[(0x2000, "RW")]))
    assert j["trap"] == "EXEC_FAULT" and j["steps"] == 2


def test_misaligned_fetch():
    words = [U(0x1000, 5), I(2, 5, 0, 5), I(0, 5, 0, 0, 0x67)]  # jalr -> 0x1002
    j = run_json(make_image(words))
    assert j["trap"] == "MISALIGNED" and j["steps"] == 3


def test_misaligned_load():
    words = [U(0x2000, 5), I(2, 5, 0, 5), I(0, 5, 2, 6, 0x03)]
    j = run_json(make_image(words, extra_pages=[(0x2000, "RW")]))
    assert j["trap"] == "MISALIGNED" and j["steps"] == 2 and j["regs"][6] == 0


def test_illegal_insn():
    j = run_json(make_image([0xFFFFFFFF]))
    assert j["trap"] == "ILLEGAL_INSN" and j["steps"] == 0


def test_illegal_ecall():
    j = run_json(make_image([I(7, 0, 0, 17), 0x73]))
    assert j["trap"] == "ILLEGAL_ECALL"


def test_step_limit():
    j = run_json(make_image([J(0, 0)], max_steps=10))  # jal x0, 0 死循环熔断
    assert j["trap"] == "STEP_LIMIT" and j["steps"] == 10


def test_reg_init():
    j = run_json(make_image([I(93, 0, 0, 17), 0x73], regs=[(10, 7)]))
    assert j["exit_code"] == 7 and j["regs"][10] == 7


def test_invalid_images():
    cases = [
        "ENTRY 0x1000\nPAGE 0x1000 RX\n",                                    # 缺 MAX_STEPS
        "MAX_STEPS 10\nPAGE 0x1000 RX\n",                                    # 缺 ENTRY
        "ENTRY 0x1000\nMAX_STEPS 0\nPAGE 0x1000 RX\n",                       # MAX_STEPS 越界
        "ENTRY 0x1000\nMAX_STEPS 5000001\nPAGE 0x1000 RX\n",                 # MAX_STEPS 越界
        "ENTRY 0x1000\nMAX_STEPS 10\nPAGE 0x1001 RX\n",                      # 页未对齐
        "ENTRY 0x1000\nMAX_STEPS 10\nPAGE 0x1000 RX\nPAGE 0x1000 RX\n",      # 重复页
        "ENTRY 0x1000\nMAX_STEPS 10\nPAGE 0x1000 RX\nWORD 0x2000 0x0\n",     # 写未映射
        "ENTRY 0x1000\nMAX_STEPS 10\nPAGE 0x1000 RX\nWORD 0x1001 0x0\n",     # WORD 未对齐
        "ENTRY 0x1000\nMAX_STEPS 10\nPAGE 0x1000 RX\nBYTE 0x1000 256\n",     # BYTE 越界
        "ENTRY 0x1000\nMAX_STEPS 10\nPAGE 0x1000 RQ\n",                      # 非法权限
        "ENTRY 0x1000\nMAX_STEPS 10\nPAGE 0x1000 RX\nFOO 1\n",               # 非法关键字
        "ENTRY 0x1000 0x2000\nMAX_STEPS 10\nPAGE 0x1000 RX\n",               # 多余参数
        "ENTRY 0x1002\nMAX_STEPS 10\nPAGE 0x1000 RX\n",                      # ENTRY 未对齐
        "ENTRY 0x2000\nMAX_STEPS 10\nPAGE 0x1000 RX\n",                      # ENTRY 未映射
        "ENTRY 0x1000\nMAX_STEPS 10\nPAGE 0x1000 RX\nREG 0 0x1\n",           # x0
        "ENTRY 0x1000\nMAX_STEPS 10\nPAGE 0x1000 RX\nREG 32 0x1\n",          # 寄存器越界
        "ENTRY 0x1000\nMAX_STEPS 10\nPAGE 0x1000 RX\nWORD 0x1000 -1\n",      # 负数
    ]
    for c in cases:
        r = run_image(c)
        assert r.returncode == 1 and json.loads(r.stdout.strip()) == {"ok": False, "error": "INVALID"}, c
    r = subprocess.run([str(BIN), "run", "/nonexistent/path.img"], capture_output=True, text=True, timeout=15)
    assert r.returncode == 1 and json.loads(r.stdout.strip()) == {"ok": False, "error": "INVALID"}


def test_bench():
    r = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout
    j = json.loads(r.stdout)
    assert j["op"] == "bench" and j["ok"] and j["payloads"] == 6
    assert j["total_steps"] >= 500000 and j["invariants_ok"]
    assert j["seconds"] <= 0.45 and j["peak_rss_bytes"] <= 48 * 1024 * 1024
    r2 = subprocess.run([str(BIN), "bench"], capture_output=True, text=True, timeout=30)
    j2 = json.loads(r2.stdout)
    assert j["checksum"] == j2["checksum"] and j["total_steps"] == j2["total_steps"]


def main():
    test_invalid_command()
    test_halt_and_regs()
    test_stdout_and_x0_zero()
    test_div_rem_edges()
    test_mulh_variants()
    test_load_store_roundtrip()
    test_write_fault()
    test_read_fault()
    test_exec_fault()
    test_misaligned_fetch()
    test_misaligned_load()
    test_illegal_insn()
    test_illegal_ecall()
    test_step_limit()
    test_reg_init()
    test_invalid_images()
    test_bench()
    print("test_basic OK")


if __name__ == "__main__":
    main()
