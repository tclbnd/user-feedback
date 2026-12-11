#!/usr/bin/env python3
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "vlgparse"
FIX = ROOT / "tests" / "fixtures"


def run(args, expect_rc=0):
    r = subprocess.run([str(BIN)] + args, cwd=str(ROOT), capture_output=True, text=True, timeout=30)
    assert r.returncode == expect_rc, (args, r.returncode, r.stdout, r.stderr)
    return json.loads(r.stdout.strip().splitlines()[-1])


def lint_text(src, expect_error=None):
    with tempfile.TemporaryDirectory(dir=str(ROOT)) as td:
        path = Path(td) / "case.v"
        path.write_text(src)
        j = run(["lint", str(path)], expect_rc=0 if expect_error is None else 1)
    if expect_error is None:
        assert j.get("ok") is True, j
    else:
        assert j.get("ok") is False and j.get("error") == expect_error, (expect_error, j)
    return j


def main():
    # Unknown subcommand.
    j = run(["unknown_subcmd"], expect_rc=1)
    assert j.get("ok") is False and j.get("error") == "INVALID", j

    # Missing / extra arguments.
    assert run([], expect_rc=1)["error"] == "INVALID"
    assert run(["lint"], expect_rc=1)["error"] == "INVALID"
    assert run(["lint", "a", "b"], expect_rc=1)["error"] == "INVALID"
    assert run(["bench", "x"], expect_rc=1)["error"] == "INVALID"
    assert run(["lint", "/nonexistent/file.v"], expect_rc=1)["error"] == "INVALID"

    # Lint counters.
    j = run(["lint", str(FIX / "shift.v")])
    assert j["op"] == "lint" and j["module"] == "sh", j
    assert j["inputs"] == 3 and j["outputs"] == 1 and j["regs"] == 3, j

    j = run(["lint", str(FIX / "alu.v")])
    assert j["inputs"] == 6 and j["outputs"] == 3 and j["regs"] == 1 and j["wires"] == 4, j

    j = run(["lint", str(FIX / "parts.v")])
    assert j["inputs"] == 3 and j["outputs"] == 3 and j["regs"] == 3 and j["wires"] == 1, j

    j = run(["lint", str(FIX / "fsm.v")])
    assert j["inputs"] == 4 and j["outputs"] == 2 and j["regs"] == 2 and j["wires"] == 1, j

    # Non-blocking concurrent semantics in a shift register.
    j = run(["sim", str(FIX / "shift.v"), str(FIX / "shift.stim")])
    assert j["outputs"] == ["q"], j
    assert j["trace"] == [[3], [5], [10], [4]], j
    assert j["final"] == {"q": 4}, j
    assert len(j["checksum"]) == 16, j

    # ALU combinational and slice/concat semantics.
    j = run(["sim", str(FIX / "alu.v"), str(FIX / "alu.stim")])
    assert j["outputs"] == ["flags", "mixed", "y"], j
    assert j["trace"][1] == [57, 3840, 18], j
    assert j["trace"][3] == [145, 2640, 160], j
    assert j["trace"][5] == [189, 256, 8], j
    assert j["trace"][8] == [111, 3968, 65535], j

    # Partial-bit and slice-target writes in a clocked block.
    j = run(["sim", str(FIX / "parts.v"), str(FIX / "parts.stim")])
    assert j["outputs"] == ["bit", "q", "swapped"], j
    assert j["trace"] == [[0, 0, 90], [0, 15, 4005], [1, 244, 1114], [0, 64, 165], [1, 11, 2906]], j

    # Mealy/Moore state machine control.
    j = run(["sim", str(FIX / "fsm.v"), str(FIX / "fsm.stim")])
    assert j["outputs"] == ["busy", "state"], j
    assert j["trace"] == [[0, 0], [0, 0], [1, 1], [1, 2], [0, 3], [0, 0], [1, 1], [1, 2]], j

    # Static diagnostics.
    lint_text(
        "module m(a, b, y); input a; input b; output y; wire x;"
        " assign x = a & b; assign x = a | b; assign y = x; endmodule",
        "MULTI_DRIVER")
    lint_text(
        "module m(clk, rst, a, y); input clk; input rst; input a; output reg y; reg q;"
        " always @(posedge clk or posedge rst) begin if (rst) q <= 0; else q <= a; end"
        " always @(posedge clk) begin y <= q; end"
        " always @(posedge clk) begin y <= ~q; end endmodule",
        "MULTI_DRIVER")
    lint_text(
        "module m(a, b, y); input a; input b; output y; wire u; wire v;"
        " assign u = v & a; assign v = u | b; assign y = u; endmodule",
        "COMB_LOOP")
    lint_text(
        "module m(a, y); input a; output reg y; reg x;"
        " always @(*) begin x = ~x; y = x; end endmodule",
        "COMB_LOOP")
    lint_text(
        "module m(a, b, y); input a; input b; output reg y;"
        " always @(*) begin if (a) y = b; end endmodule",
        "INFERRED_LATCH")
    lint_text(
        "module m(a, b, c, y); input a; input b; input c; output reg y;"
        " always @(*) begin case (a) 1'd0: y = b; 1'd1: y = c; endcase end endmodule",
        "INFERRED_LATCH")
    lint_text(
        "module m(a, y); input a; output y; assign y = undeclared; endmodule", "INVALID")
    lint_text(
        "module m(a, y); input a; output [3:0] y; assign y = a[4]; endmodule", "INVALID")
    lint_text(
        "module m(a, y); input a; output y; assign a = y; endmodule", "INVALID")
    lint_text(
        "module m(a, y); input a; output reg y; always @(*) begin y <= a; end endmodule",
        "INVALID")
    lint_text(
        "module m(clk, a, y); input clk; input a; output reg y;"
        " always @(posedge clk) begin y = a; end endmodule",
        "INVALID")
    lint_text(
        "module m(clk, a, y); input clk; input a; output reg y; wire z;"
        " always @(posedge clk) begin z <= a; end endmodule", "INVALID")
    lint_text("module m(a, y); input a; output y;", "INVALID")
    lint_text(
        "module m(a, y); input [7:0] a; output [7:0] y;"
        " assign y = {a[3:0], a[7:4]}; endmodule")
    lint_text(
        "module m(a, y); input [7:0] a; output [7:0] y;"
        " assign y = a[3:2]; endmodule")

    # Valid statically-clean examples.
    lint_text(
        "module m(clk, a, y); input clk; input a; output y; reg q;"
        " always @(posedge clk) q <= a; assign y = q; endmodule")
    lint_text(
        "module m(a, b, y); input a; input b; output reg y;"
        " always @(*) begin y = 0; case (a) 1'd0: y = b; endcase end endmodule")
    lint_text(
        "module m(a, b, y); input [3:0] a; input b; output reg [3:0] y;"
        " always @(*) begin y = a; y[1] = b; end endmodule")
    lint_text(
        "module m(a, b, y); input [3:0] a, b; output reg [3:0] y;"
        " localparam ONE = 4'd1;"
        " always @(*) begin if (a > b) y = a - b; else y = b - a; end endmodule")
    lint_text(
        "module m(a, y); input [7:0] a; output [7:0] y;"
        " assign y = {a[3:0], a[7:4]} ^ 8'hff; endmodule")
    lint_text(
        "module m(a, y); input [7:0] a; output [7:0] y;"
        " assign y = (a << 3) >> 1; endmodule")
    lint_text(
        "module m(a, y); input [7:0] a; output y;"
        " assign y = (&a) | (|a) | (^a); endmodule")
    lint_text(
        "module m(a, y); input [7:0] a; output y;"
        " assign y = a[3:0] ? 1'b1 : 1'b0; endmodule")

    # Clocked block samples a combinational always block's settled value.
    j = run(["sim", str(FIX / "net.v"), str(FIX / "net.stim")])
    assert j["trace"] == [[0], [15], [10]], j

    # No cycles -> empty trace and zeroed final outputs.
    with tempfile.TemporaryDirectory(dir=str(ROOT)) as td:
        stim = Path(td) / "empty.stim"
        stim.write_text("# nothing but a header\nPORTS rst\n")
        j = run(["sim", str(FIX / "shift.v"), str(stim)])
        assert j["cycles"] == 0 and j["trace"] == [] and j["final"] == {"q": 0}, j

    # Bench.
    j = run(["bench"])
    assert j["ok"] is True, j
    assert j["cycles"] == 20000 and j["mismatches"] == 0 and j["rules_caught"] == 6, j
    assert j["seconds"] <= 0.40, j
    assert j["peak_rss_bytes"] <= 48 * 1024 * 1024, j
    assert len(j["checksum"]) == 16, j

    print("test_basic OK")


if __name__ == "__main__":
    main()
