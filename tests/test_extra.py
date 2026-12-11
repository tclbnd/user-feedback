#!/usr/bin/env python3
"""Adversarial + semantic extra suite for wasminterp (not part of make test)."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "wasminterp"
TMP = Path(os.environ.get("WMIN_TEST_TMP", "/private/tmp/zq-single-pilot-1igzrivi/N280/tmp"))
TMP.mkdir(parents=True, exist_ok=True)

PASS = 0
FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def u32(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def s32(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if (v == 0 and (b & 0x40) == 0) or (v == -1 and (b & 0x40) != 0):
            out.append(b)
            return bytes(out)
        out.append(b | 0x80)


def sec(sid, body):
    return bytes([sid]) + u32(len(body)) + body


HDR = b"\x00asm\x01\x00\x00\x00"


def module(sections):
    return HDR + b"".join(sections)


def type_sec(types):
    # types: list of (params, results) with raw type bytes
    b = u32(len(types))
    for p, r in types:
        b += b"\x60" + u32(len(p)) + bytes(p) + u32(len(r)) + bytes(r)
    return sec(1, b)


def func_sec(idxs):
    return sec(3, u32(len(idxs)) + b"".join(u32(i) for i in idxs))


def mem_sec(mins, maxs=None):
    b = u32(len(mins))
    for i, mn in enumerate(mins):
        if maxs is None:
            b += b"\x00" + u32(mn)
        else:
            b += b"\x01" + u32(mn) + u32(maxs[i])
    return sec(5, b)


def export_sec(exports):
    b = u32(len(exports))
    for name, kind, idx in exports:
        nb = name.encode()
        b += u32(len(nb)) + nb + bytes([kind]) + u32(idx)
    return sec(7, b)


def code_sec(bodies):
    # bodies: list of full body bytes (locals decl + code incl final end)
    b = u32(len(bodies))
    for body in bodies:
        b += u32(len(body)) + body
    return sec(10, b)


def body(code, locals_decls=b""):
    # locals_decls: encoded decl groups (without count prefix handled here as raw)
    return u32(0 if not locals_decls else 0) + locals_decls + code if False else _body(code, locals_decls)


def _body(code, decls):
    # decls: list of (count, typebyte)
    d = u32(len(decls))
    for cnt, t in decls:
        d += u32(cnt) + bytes([t])
    return d + code


def data_sec(segs):
    b = u32(len(segs))
    for off, data in segs:
        b += u32(0) + b"\x41" + s32(off) + b"\x0b" + u32(len(data)) + data
    return sec(11, b)


def run_cli(args, expect_rc=None):
    r = subprocess.run([str(BIN)] + args, cwd=str(ROOT), capture_output=True,
                       text=True, timeout=30)
    if expect_rc is not None:
        check(r.returncode == expect_rc,
              f"rc {r.returncode} != {expect_rc} for {args}\nout={r.stdout}\nerr={r.stderr}")
    try:
        return r.returncode, json.loads(r.stdout.strip().splitlines()[-1]), r
    except Exception:
        return r.returncode, None, r


def validate_bytes(wasm):
    with tempfile.NamedTemporaryFile(dir=str(TMP), suffix=".wasm", delete=False) as f:
        f.write(wasm)
        p = f.name
    rc, j, r = run_cli(["validate", p], expect_rc=0)
    os.unlink(p)
    return j, r


def run_bytes(wasm, func, fuel, args=None, expect_rc=0):
    with tempfile.NamedTemporaryFile(dir=str(TMP), suffix=".wasm", delete=False) as f:
        f.write(wasm)
        p = f.name
    cli = ["run", p, func, str(fuel)] + [str(a) for a in (args or [])]
    rc, j, r = run_cli(cli, expect_rc=expect_rc)
    os.unlink(p)
    return j, r


def valid_div_module():
    t = type_sec([([0x7F, 0x7F], [0x7F])])
    f = func_sec([0])
    e = export_sec([("divs", 0, 0)])
    code = b"\x20\x00\x20\x01\x6d\x0b"
    c = code_sec([_body(code, [])])
    return module([t, f, e, c])


def test_encapsulation_rejects():
    good = valid_div_module()
    j, _ = validate_bytes(good)
    check(j and j.get("valid") is True and j["funcs"] == 1 and j["exports"] == 1,
          f"base module valid: {j}")

    cases = {
        "bad magic": HDR[:4] + b"XXXX\x01\x00\x00\x00" + good[8:],
        "bad version": b"\x00asm\x02\x00\x00\x00" + good[8:],
        "truncated header": b"\x00asm\x01\x00",
        "section len oob": HDR + bytes([1]) + u32(100) + b"\x60",
        "truncated leb count": HDR + sec(1, b"\x01\xff"),
        "unknown section id 9": HDR + sec(9, b"\x00"),
        "trailing section bytes": HDR + sec(1, u32(0) + b"\x00"),
        "duplicate type section": good + type_sec([([], [])]),
        "bad type form": HDR + sec(1, u32(1) + b"\x61\x00\x00"),
        "unsupported valtype": type_sec([([0x7D], [])]) and module([
            sec(1, u32(1) + b"\x60\x01\x7d\x00")]),
        "bad type index": module([type_sec([([], [])]), func_sec([5])]),
        "code count mismatch": module([type_sec([([], [0x7F])]), func_sec([0]),
                                      code_sec([_body(b"\x41\x00\x0b", [])]),
                                      code_sec([_body(b"\x41\x00\x0b", [])])]),
        "export bad func idx": module([type_sec([([], [])]), func_sec([0]),
                                       export_sec([("x", 0, 3)])]),
        "export bad kind": module([type_sec([([], [])]), func_sec([0]),
                                   export_sec([("t", 1, 0)])]),
        "body missing end": module([type_sec([([], [])]), func_sec([0]),
                                    code_sec([_body(b"\x01\x01", [])])]),
        "unknown opcode ff": module([type_sec([([], [])]), func_sec([0]),
                                      code_sec([_body(b"\xff\x0b", [])])]),
        "call_indirect unsupported": module([type_sec([([], [])]), func_sec([0]),
                                            code_sec([_body(b"\x11\x00\x00\x0b", [])])]),
        "illegal else": module([type_sec([([], [])]), func_sec([0]),
                                 code_sec([_body(b"\x05\x0b", [])])]),
        "unclosed block": module([type_sec([([], [])]), func_sec([0]),
                                  code_sec([_body(b"\x02\x40\x0b", [])])]),
        "bad block type": module([type_sec([([], [])]), func_sec([0]),
                                  code_sec([_body(b"\x02\x00\x0b\x0b", [])])]),
        "local idx oob": module([type_sec([([], [])]), func_sec([0]),
                                 code_sec([_body(b"\x20\x05\x0b", [])])]),
        "call undefined": module([type_sec([([], [])]), func_sec([0]),
                                  code_sec([_body(b"\x10\x09\x0b", [])])]),
        "stack mismatch concrete": module([type_sec([([], [0x7F])]), func_sec([0]),
                                           code_sec([_body(b"\x42\x00\x0b", [])])]),
        "stack underflow": module([type_sec([([], [])]), func_sec([0]),
                                   code_sec([_body(b"\x6a\x0b", [])])]),
        "extra end values": module([type_sec([([], [0x7F])]), func_sec([0]),
                                     code_sec([_body(b"\x41\x01\x41\x02\x0b", [])])]),
        "br depth oob": module([type_sec([([], [])]), func_sec([0]),
                                code_sec([_body(b"\x0c\x05\x0b", [])])]),
    }
    for name, wasm in cases.items():
        j, _ = validate_bytes(wasm)
        check(j is not None and j.get("valid") is False and isinstance(j.get("error"), str)
              and j["error"], f"malformed accepted: {name}: {j}")

    # run on a malformed module -> INVALID rc1
    j, r = run_bytes(cases["unknown opcode ff"], "x", 10, expect_rc=1)
    check(r.returncode == 1 and j and j.get("error") == "INVALID",
          f"run malformed should be INVALID rc1: rc={r.returncode} j={j}")


def simple_module(code, params=None, results=None, name="f", mem=False, data=None):
    params = params or []
    results = results or []
    secs = [type_sec([(params, results)]), func_sec([0])]
    if mem:
        secs.append(mem_sec([1]))
    secs.append(export_sec([(name, 0, 0)]))
    if data is not None:
        secs.append(data_sec(data))
    secs.append(code_sec([_body(code, [])]))
    return module(secs)


def test_runtime_traps_and_arith():
    # i64 division traps
    m = simple_module(b"\x20\x00\x20\x01\x7f\x0b", [0x7e, 0x7e], [0x7e], "d64")
    j, _ = run_bytes(m, "d64", 1000, ["100", "0"])
    check(j and j["ok"] is False and j["trap"] == "DIV_BY_ZERO", f"i64 div0 {j}")
    j, _ = run_bytes(m, "d64", 1000, ["-9223372036854775808", "-1"])
    check(j and j["trap"] == "INT_OVERFLOW", f"i64 overflow {j}")

    # i32 rem_s MIN/-1 => 0 (no trap)
    m = simple_module(b"\x20\x00\x20\x01\x6f\x0b", [0x7f, 0x7f], [0x7f], "r32")
    j, _ = run_bytes(m, "r32", 1000, ["-2147483648", "-1"])
    check(j and j["ok"] and j["results"] == [0], f"i32 rem min/-1 {j}")

    # i64 rem_s MIN/-1 => 0
    m = simple_module(b"\x20\x00\x20\x01\x81\x0b", [0x7e, 0x7e], [0x7e], "r64")
    j, _ = run_bytes(m, "r64", 1000, ["-9223372036854775808", "-1"])
    check(j and j["ok"] and j["results"] == [0], f"i64 rem min/-1 {j}")

    # shift count masked to 31: 1 << 33 == 2
    m = simple_module(b"\x41\x01\x41\x21\x74\x0b", [], [0x7f], "shl")
    j, _ = run_bytes(m, "shl", 100)
    check(j and j["ok"] and j["results"] == [2], f"shl mask {j}")
    # arithmetic right shift: -8 >> 2 == -2
    m = simple_module(b"\x41\x78\x41\x02\x75\x0b", [], [0x7f], "shrs")
    j, _ = run_bytes(m, "shrs", 100)
    check(j and j["ok"] and j["results"] == [-2], f"shr_s {j}")

    # conversions
    m = simple_module(b"\x20\x00\xac\x0b", [0x7f], [0x7e], "exts")
    j, _ = run_bytes(m, "exts", 100, ["-1"])
    check(j and j["results"] == [-1], f"extend_s {j}")
    m = simple_module(b"\x20\x00\xad\x0b", [0x7f], [0x7e], "extu")
    j, _ = run_bytes(m, "extu", 100, ["-1"])
    check(j and j["results"] == [4294967295], f"extend_u {j}")
    m = simple_module(b"\x20\x00\xa7\x0b", [0x7e], [0x7f], "wrap")
    j, _ = run_bytes(m, "wrap", 100, ["4294967297"])
    check(j and j["results"] == [1], f"wrap {j}")

    # select semantics
    for cond, want in [(0, 7), (1, 8)]:
        m = simple_module(b"\x41\x07\x41\x08" + bytes([0x41, cond & 0xff]) + b"\x1b\x0b",
                          [], [0x7f], "sel")
        j, _ = run_bytes(m, "sel", 100)
        check(j and j["ok"] and j["results"] == [want], f"select cond={cond} {j}")

    # unreachable: valid polymorphic module, traps at runtime
    um = simple_module(b"\x00\x0b", [], [0x7f], "u")
    j, _ = validate_bytes(um)
    check(j and j.get("valid") is True, f"unreachable polymorphic valid {j}")
    j, _ = run_bytes(um, "u", 10)
    check(j and j["ok"] is False and j["trap"] == "UNREACHABLE" and j["fuel_used"] == 1,
          f"unreachable trap {j}")

    # br_table across three result blocks
    bt = (b"\x02\x7f\x02\x7f\x02\x7f"
          b"\x20\x00\x41\x0a\x6c"
          b"\x20\x00\x0e\x03\x00\x01\x02\x00"
          b"\x0b\x0b\x0b\x0b")
    bm = simple_module(bt, [0x7f], [0x7f], "sw")
    j, _ = validate_bytes(bm)
    check(j and j.get("valid") is True, f"br_table valid {j}")
    for n, exp in [(0, 0), (1, 10), (2, 20), (5, 50)]:
        j, _ = run_bytes(bm, "sw", 1000, [str(n)])
        check(j and j["ok"] and j["results"] == [exp], f"br_table n={n} {j}")


def test_memory():
    # exact page-boundary access is allowed; one byte past is MEM_OOB
    ld = simple_module(b"\x20\x00\x28\x02\x00\x0b", [0x7f], [0x7f], "ld", mem=True)
    j, _ = run_bytes(ld, "ld", 100, ["65532"])
    check(j and j["ok"] and j["results"] == [0], f"load at page end {j}")
    j, _ = run_bytes(ld, "ld", 100, ["65533"])
    check(j and j["ok"] is False and j["trap"] == "MEM_OOB", f"load oob {j}")

    st = simple_module(b"\x20\x00\x41\x01\x36\x02\x00\x0b", [0x7f], [], "st", mem=True)
    j, _ = run_bytes(st, "st", 100, ["65532"])
    check(j and j["ok"], f"store at page end {j}")
    j, _ = run_bytes(st, "st", 100, ["65533"])
    check(j and j["ok"] is False and j["trap"] == "MEM_OOB", f"store oob {j}")

    # static offset overflow protection: addr 65532 + offset 4 crosses page
    ld2 = simple_module(b"\x20\x00\x28\x02\x04\x0b", [0x7f], [0x7f], "ld2", mem=True)
    j, _ = run_bytes(ld2, "ld2", 100, ["65532"])
    check(j and j["trap"] == "MEM_OOB", f"static offset crossing {j}")

    # memory.size
    sz = simple_module(b"\x3f\x00\x0b", [], [0x7f], "sz", mem=True)
    j, _ = run_bytes(sz, "sz", 100)
    check(j and j["ok"] and j["results"] == [1] and j["mem_pages"] == 1, f"memory.size {j}")

    # memory.grow returns previous page count, -1 on impossible growth
    gr = simple_module(b"\x20\x00\x40\x00\x0b", [0x7f], [0x7f], "gr", mem=True)
    j, _ = run_bytes(gr, "gr", 100, ["1"])
    check(j and j["ok"] and j["results"] == [1], f"grow 1 {j}")
    j, _ = run_bytes(gr, "gr", 100, ["0"])
    check(j and j["ok"] and j["results"] == [1], f"grow 0 {j}")
    j, _ = run_bytes(gr, "gr", 100, ["100000"])
    check(j and j["ok"] and j["results"] == [-1], f"grow failure {j}")

    # data segment initialized and bounds-checked at load
    dm = simple_module(b"\x20\x00\x28\x02\x00\x0b", [0x7f], [0x7f], "d", mem=True,
                       data=[(0, b"\x2a\x00\x00\x00")])
    j, _ = run_bytes(dm, "d", 100, ["0"])
    check(j and j["ok"] and j["results"] == [42], f"data init {j}")
    bad_data = module([type_sec([([], [0x7F])]), func_sec([0]), mem_sec([1]),
                       export_sec([("d", 0, 0)]),
                       data_sec([(65530, b"\x00" * 16)]),
                       code_sec([_body(b"\x41\x00\x0b", [])])])
    j, _ = validate_bytes(bad_data)
    check(j and j.get("valid") is False and "data" in j.get("error", ""),
          f"data oob rejected {j}")


def test_call_depth_and_fuel():
    depth_code = (b"\x20\x00\x45\x04\x40\x41\x00\x0f\x0b"
                  b"\x20\x00\x41\x01\x6b\x10\x00\x0b")
    dm = simple_module(depth_code, [0x7f], [0x7f], "f")
    j, _ = validate_bytes(dm)
    check(j and j.get("valid") is True, f"depth module valid {j}")
    j, _ = run_bytes(dm, "f", 200000, ["255"])
    check(j and j["ok"] and j["results"] == [0], f"depth 256 allowed {j}")
    j, _ = run_bytes(dm, "f", 200000, ["256"])
    check(j and j["ok"] is False and j["trap"] == "CALL_STACK_EXHAUSTED",
          f"depth 257 trap {j}")

    spin = simple_module(b"\x03\x40\x01\x0c\x00\x0b\x0b", [], [], "spin")
    for fuel, used in [(0, 0), (1, 1), (12345, 12345), (500000, 500000)]:
        j, _ = run_bytes(spin, "spin", fuel)
        check(j and j["ok"] is False and j["trap"] == "OUT_OF_FUEL"
              and j["fuel_used"] == used, f"fuel exact limit={fuel} {j}")


def test_cli_protocol_and_bench():
    good = valid_div_module()
    with tempfile.NamedTemporaryFile(dir=str(TMP), suffix=".wasm", delete=False) as f:
        f.write(good)
        wpath = f.name
    try:
        rc, j, _ = run_cli(["validate", str(TMP / "does_not_exist.wasm")], expect_rc=1)
        check(j == {"error": "INVALID"}, f"missing file {rc} {j}")

        rc, j, _ = run_cli([], expect_rc=2)
        check(j == {"error": "INVALID"}, f"no args rc2 {j}")
        rc, j, _ = run_cli(["bogus"], expect_rc=2)
        check(j == {"error": "INVALID"}, f"unknown cmd rc2 {j}")
        rc, j, _ = run_cli(["validate"], expect_rc=2)
        check(j == {"error": "INVALID"}, f"validate argc {j}")
        rc, j, _ = run_cli(["run", wpath, "divs"], expect_rc=2)
        check(j == {"error": "INVALID"}, f"run missing fuel {j}")
        rc, j, _ = run_cli(["run", wpath, "divs", "abc", "1", "2"], expect_rc=1)
        check(j == {"error": "INVALID"}, f"bad fuel {j}")
        rc, j, _ = run_cli(["run", wpath, "divs", "100", "1"], expect_rc=1)
        check(j == {"error": "INVALID"}, f"arg count mismatch {j}")
        rc, j, _ = run_cli(["run", wpath, "nope", "100", "1", "2"], expect_rc=1)
        check(j == {"error": "INVALID"}, f"unknown export {j}")

        rc, j, r = run_cli(["run", wpath, "divs", "100", "-20", "3"], expect_rc=0)
        check(j and j["ok"] is True and j["results"] == [-6] and j["fuel_used"] > 0,
              f"cli div {j}")
    finally:
        os.unlink(wpath)

    rc, j, r = run_cli(["bench"], expect_rc=0)
    check(j is not None and j.get("ok") is True and j.get("exact_verified") is True
          and j.get("instructions", 0) >= 5_000_000
          and j.get("seconds", 99) <= 0.45, f"bench aggregate {j}")
    mods = j.get("modules", []) if j else []
    check(len(mods) == 4, f"bench has 4 modules {len(mods)}")
    by = {m["name"]: m for m in mods}
    check(all(m.get("ok") for m in mods), f"all bench modules ok {mods}")
    check(by.get("dead_loop_fuel", {}).get("trap") == "OUT_OF_FUEL"
          and by["dead_loop_fuel"]["instructions"] == 2_000_000,
          f"spin exact fuel {by.get('dead_loop_fuel')}")


# __EXTRA_MORE2__


if __name__ == "__main__":
    test_encapsulation_rejects()
    test_runtime_traps_and_arith()
    test_memory()
    test_call_depth_and_fuel()
    test_cli_protocol_and_bench()
    print(f"extra suite: {PASS} passed, {FAIL} failed")
    if FAIL:
        raise SystemExit(1)

