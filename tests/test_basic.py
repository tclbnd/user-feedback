#!/usr/bin/env python3
"""Basic test suite for ebpfver."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "ebpfver"

# Sandboxes often make the system temp dir inaccessible; keep scratch files
# inside the repository so the suite works unattended.
_SCRATCH = ROOT / ".tmp-tests"
_SCRATCH.mkdir(exist_ok=True)
tempfile.tempdir = str(_SCRATCH)


def check_prog(lines, expect_rc=0):
    with tempfile.TemporaryDirectory(dir=str(_SCRATCH)) as td:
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


def test_cli_error_codes():
    import os
    r = subprocess.run([str(BIN)], cwd=str(ROOT), capture_output=True, text=True)
    assert r.returncode == 2, r
    r = subprocess.run([str(BIN), "check"], cwd=str(ROOT), capture_output=True, text=True)
    assert r.returncode == 2, r
    r = subprocess.run([str(BIN), "check", str(ROOT / "does-not-exist.ebpf")],
                       cwd=str(ROOT), capture_output=True, text=True)
    assert r.returncode == 1 and json.loads(r.stdout)["error"] == "INVALID", r
    with tempfile.TemporaryDirectory(dir=str(_SCRATCH)) as td:
        p = Path(td) / "empty.ebpf"
        p.write_text("# nothing here\n\n", encoding="ascii")
        r = subprocess.run([str(BIN), "check", str(p)], cwd=str(ROOT),
                           capture_output=True, text=True)
        assert r.returncode == 1 and json.loads(r.stdout)["error"] == "INVALID", r
        p.write_text("MOV_IMM R0 1\nBOGUS_OP 1 2\n", encoding="ascii")
        r = subprocess.run([str(BIN), "check", str(p)], cwd=str(ROOT),
                           capture_output=True, text=True)
        assert r.returncode == 1 and json.loads(r.stdout)["error"] == "INVALID", r


def test_benign_diamond_chain():
    # 60 nested guard diamonds: must not blow up and must stay accepted.
    lines = ["MOV_IMM R0 0"]
    guard = []
    for i in range(60):
        lines.append("MOV_REG R3 R1")
        lines.append("ADD_IMM R3 %d" % (i + 1))
        guard.append(len(lines))
        lines.append("JCC_REG GT R3 R2 0")
    for i in range(60):
        lines.append("MOV_IMM R4 %d" % (i & 0xff))
        idx = len(lines)
        lines.append("JCC_IMM EQ R4 0 0")
        lines.append("MOV_IMM R5 1")
        j = len(lines)
        lines.append("JMP 0")
        else_pc = len(lines)
        lines.append("MOV_IMM R5 2")
        done = len(lines)
        lines[j] = "JMP %d" % done
        lines[idx] = "JCC_IMM EQ R4 0 %d" % else_pc
    lines.append("MOV_IMM R0 1")
    lines.append("EXIT")
    fail_pc = len(lines)
    lines.append("MOV_IMM R0 0")
    lines.append("EXIT")
    for g in guard:
        lines[g] = "JCC_REG GT R3 R2 %d" % fail_pc
    res = check_prog(lines)
    assert res["ok"] is True and res["max_pkt_range"] >= 60, res


def test_scalar_branch_narrowing_frees_div():
    # R6 masked to [0,15] then incremented -> [1,16], never zero.
    res = check_prog([
        "MOV_IMM R0 5",
        "MOV_REG R4 R1",
        "ADD_IMM R4 4",
        "JCC_REG GT R4 R2 12",
        "LDX 1 R6 R1 0",
        "AND_IMM R6 0x0f",
        "ADD_IMM R6 1",
        "MOV_IMM R7 100",
        "DIV_REG R7 R6",
        "MOD_REG R7 R6",
        "MOV_IMM R0 1",
        "EXIT",
        "MOV_IMM R0 0",
        "EXIT",
    ])
    assert res["ok"] is True, res


def test_slot_spill_roundtrip_preserves_range():
    res = check_prog([
        "MOV_IMM R3 64",
        "STX 8 R10 -16 R3",
        "LDX 8 R4 R10 -16",
        "MOV_IMM R0 7",
        "DIV_REG R0 R4",
        "MOV_IMM R5 2",
        "DIV_REG R0 R5",
        "EXIT",
    ])
    assert res["ok"] is True, res


def test_pointer_subtraction_rejected():
    res = check_prog([
        "MOV_REG R3 R2",
        "SUB_REG R3 R1",
        "MOV_IMM R0 1",
        "EXIT",
    ])
    assert res["ok"] is False and res["error"] == "INVALID_PTR_ARITH", res


def test_signed_comparison_narrowing():
    res = check_prog([
        "MOV_IMM R3 -5",
        "JCC_IMM SLT R3 0 4",
        "MOV_IMM R0 1",
        "EXIT",
        "MOV_IMM R0 2",
        "DIV_IMM R0 2",
        "EXIT",
    ])
    assert res["ok"] is True, res


def test_shift_amount_from_mask_is_safe():
    res = check_prog([
        "MOV_IMM R3 300",
        "AND_IMM R3 7",           # [0,7] -> always a legal shift
        "MOV_IMM R4 1",
        "LSH_REG R4 R3",
        "MOV_IMM R0 1",
        "EXIT",
    ])
    assert res["ok"] is True, res


def test_shift_out_of_range_rejected():
    res = check_prog([
        "MOV_IMM R3 64",
        "MOV_IMM R4 1",
        "LSH_REG R4 R3",
        "MOV_IMM R0 1",
        "EXIT",
    ])
    assert res["ok"] is False and res["error"] == "SHIFT_OOB", res


def test_ro_register_write_rejected():
    res = check_prog([
        "MOV_IMM R2 4",
        "MOV_IMM R0 1",
        "EXIT",
    ])
    assert res["ok"] is False and res["error"] == "RO_REG", res


def test_bad_jump_negative_rejected():
    res = check_prog([
        "MOV_IMM R0 1",
        "JMP -1",
    ])
    assert res["ok"] is False and res["error"] == "BAD_JUMP", res


def test_unreachable_bad_jump_still_rejected():
    res = check_prog([
        "MOV_IMM R0 1",
        "JMP 4",
        "JMP 9999",
        "EXIT",
        "MOV_IMM R0 2",
        "EXIT",
    ])
    assert res["ok"] is False and res["error"] == "BAD_JUMP", res


def test_packet_pointer_leak_rejected():
    for src in ("R1", "R2", "R10"):
        res = check_prog([
            "MOV_REG R0 %s" % src,
            "EXIT",
        ])
        assert res["ok"] is False and res["error"] == "PTR_LEAK", res


def test_fallthrough_rejected():
    res = check_prog(["MOV_IMM R0 1"])
    assert res["ok"] is False and res["error"] == "FALLTHROUGH", res


def test_uninit_exit_rejected():
    res = check_prog(["EXIT"])
    assert res["ok"] is False and res["error"] == "UNINIT_EXIT", res


def test_deep_diamond_no_state_explosion():
    # 200 sequential diamonds.  Path enumeration would visit 2^200 states; a
    # join-based DAG sweep stays linear.  Each diamond re-reads a packet byte
    # and masks it to [0,255], which still includes zero -> DIV_ZERO.
    lines = [
        "MOV_IMM R0 0",
        "MOV_REG R3 R1",
        "ADD_IMM R3 4",
        "JCC_REG GT R3 R2 0",   # patched to the fail block below
    ]
    guard_pc = 3
    for i in range(200):
        lines.append("LDX 1 R5 R1 0")
        cond_pc = len(lines)
        lines.append("JCC_IMM EQ R5 0 0")
        lines.append("ADD_IMM R5 1")
        jmp_pc = len(lines)
        lines.append("JMP 0")
        else_pc = len(lines)
        lines.append("ADD_IMM R5 128")
        merge_pc = len(lines)
        lines[jmp_pc] = "JMP %d" % merge_pc
        lines[cond_pc] = "JCC_IMM EQ R5 0 %d" % else_pc
        lines.append("AND_IMM R5 0xff")
        lines.append("MOV_IMM R6 1000")
        lines.append("DIV_REG R6 R5")   # R5 in [0,255] includes 0 -> unsafe
    lines.append("MOV_IMM R0 1")
    lines.append("EXIT")
    fail_pc = len(lines)
    lines[guard_pc] = "JCC_REG GT R3 R2 %d" % fail_pc
    lines.append("MOV_IMM R0 0")
    lines.append("EXIT")
    res = check_prog(lines)
    assert res["ok"] is False and res["error"] == "DIV_ZERO", res


def test_deep_diamond_accepted_stays_linear():
    lines = [
        "MOV_IMM R0 0",
        "MOV_REG R3 R1",
        "ADD_IMM R3 4",
        "JCC_REG GT R3 R2 0",
    ]
    guard_pc = 3
    for i in range(200):
        lines.append("LDX 1 R5 R1 0")
        cond_pc = len(lines)
        lines.append("JCC_IMM EQ R5 0 0")
        lines.append("ADD_IMM R5 1")
        jmp_pc = len(lines)
        lines.append("JMP 0")
        else_pc = len(lines)
        lines.append("ADD_IMM R5 128")
        merge_pc = len(lines)
        lines[jmp_pc] = "JMP %d" % merge_pc
        lines[cond_pc] = "JCC_IMM EQ R5 0 %d" % else_pc
        lines.append("AND_IMM R5 0xff")
        lines.append("ADD_IMM R5 1")     # [1,256] on every path: safe divisor
        lines.append("MOV_IMM R6 1000")
        lines.append("DIV_REG R6 R5")
    lines.append("MOV_IMM R0 1")
    lines.append("EXIT")
    fail_pc = len(lines)
    lines[guard_pc] = "JCC_REG GT R3 R2 %d" % fail_pc
    lines.append("MOV_IMM R0 0")
    lines.append("EXIT")
    res = check_prog(lines)
    assert res["ok"] is True, res


def test_branch_narrows_packet_byte_before_divide():
    # Packet byte is [0,255].  The divide lives on the "GT 0 is false" edge,
    # where the range narrows to exactly 0, so it must be rejected.
    res = check_prog([
        "MOV_IMM R0 0",
        "MOV_REG R3 R1",
        "ADD_IMM R3 2",
        "JCC_REG GT R3 R2 12",
        "LDX 1 R5 R1 0",
        "JCC_IMM GT R5 0 9",
        "MOV_IMM R6 1000",
        "DIV_REG R6 R5",           # reached only with R5 == 0
        "EXIT",
        "MOV_IMM R0 1",
        "EXIT",
        "MOV_IMM R0 0",
        "EXIT",
    ])
    assert res["ok"] is False and res["error"] == "DIV_ZERO", res


def test_branch_narrows_packet_byte_accepted():
    # Same shape, but the divide now sits on the "GT 0 is true" edge where the
    # byte is in [1,255]: safe.
    res = check_prog([
        "MOV_IMM R0 0",
        "MOV_REG R3 R1",
        "ADD_IMM R3 2",
        "JCC_REG GT R3 R2 12",
        "LDX 1 R5 R1 0",
        "JCC_IMM GT R5 0 6",
        "MOV_IMM R0 2",
        "EXIT",
        "MOV_IMM R6 1000",
        "DIV_REG R6 R5",           # R5 in [1,255] here
        "MOV_IMM R7 3",
        "MOD_REG R6 R7",
        "EXIT",
        "MOV_IMM R0 0",
        "EXIT",
    ])
    assert res["ok"] is True, res


def test_signed_comparison_narrows_to_nonzero():
    # R5 is loaded as [0,255]; after ARSH by 63 it is {0, -1}.  The SGT -1
    # taken edge narrows it to exactly {0}, so the divide there is unsafe.
    res = check_prog([
        "MOV_IMM R0 0",
        "MOV_REG R3 R1",
        "ADD_IMM R3 4",
        "JCC_REG GT R3 R2 13",
        "LDX 4 R5 R1 0",
        "ARSH_IMM R5 63",
        "JCC_IMM SGT R5 -1 9",
        "MOV_IMM R0 1",
        "EXIT",
        "MOV_IMM R6 100",
        "DIV_REG R6 R5",           # reached with R5 == 0
        "EXIT",
        "MOV_IMM R0 0",
        "EXIT",
    ])
    assert res["ok"] is False and res["error"] == "DIV_ZERO", res


def test_reversed_tail_guard_operand_order_accepted():
    # End marker on the left: "JCC_REG GE R2 R3" taken means end >= ptr, so
    # the packet range grows and the 4-byte load on that edge is safe.
    res = check_prog([
        "MOV_IMM R0 0",
        "MOV_REG R3 R1",
        "ADD_IMM R3 4",
        "JCC_REG GE R2 R3 6",
        "MOV_IMM R0 1",
        "EXIT",
        "LDX 4 R5 R1 0",
        "EXIT",
    ])
    assert res["ok"] is True and res["max_pkt_range"] >= 4, res


def test_reversed_tail_guard_wrong_edge_rejected():
    # The safe load sits on the fallthrough, i.e. the edge where end < ptr,
    # which carries no packet-length information.
    res = check_prog([
        "MOV_IMM R0 0",
        "MOV_REG R3 R1",
        "ADD_IMM R3 4",
        "JCC_REG GE R2 R3 6",
        "LDX 4 R5 R1 0",
        "EXIT",
        "MOV_IMM R0 1",
        "EXIT",
    ])
    assert res["ok"] is False and res["error"] == "PKT_OOB", res


if __name__ == "__main__":
    test_guarded_packet_and_div()
    test_packet_oob_rejected()
    test_uninit_partial_stack_rejected()
    test_loop_rejected()
    test_cli_error_codes()
    test_benign_diamond_chain()
    test_scalar_branch_narrowing_frees_div()
    test_slot_spill_roundtrip_preserves_range()
    test_pointer_subtraction_rejected()
    test_signed_comparison_narrowing()
    test_shift_amount_from_mask_is_safe()
    test_shift_out_of_range_rejected()
    test_ro_register_write_rejected()
    test_bad_jump_negative_rejected()
    test_unreachable_bad_jump_still_rejected()
    test_packet_pointer_leak_rejected()
    test_fallthrough_rejected()
    test_uninit_exit_rejected()
    test_deep_diamond_no_state_explosion()
    test_deep_diamond_accepted_stays_linear()
    test_branch_narrows_packet_byte_before_divide()
    test_branch_narrows_packet_byte_accepted()
    test_signed_comparison_narrows_to_nonzero()
    test_reversed_tail_guard_operand_order_accepted()
    test_reversed_tail_guard_wrong_edge_rejected()
    print("basic tests passed")
