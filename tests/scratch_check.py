"""Exhaustive equivalence / protocol validation harness (scratch)."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "chunkstream"
os.environ["TMPDIR"] = str(ROOT.parent / "tmp")
(ROOT.parent / "tmp").mkdir(parents=True, exist_ok=True)
TD = Path(tempfile.mkdtemp(prefix="cs_"))

SPECS = ["1", "2", "3", "7", "13", "4096", "65536", "rand:1:5", "rand:2:17",
         "rand:3:64", "rand:99:4096", "16777216"]

FAILS = []


def run(spec, data, stats=False):
    p = TD / "in.http"
    p.write_bytes(data)
    args = [str(BIN), "--chunk-spec", spec, str(p)]
    if stats:
        args.insert(1, "--stats")
    r = subprocess.run(args, capture_output=True)
    return r.returncode, r.stdout, r.stderr


def check(name, data, expect_rc=0, expect_events=None, decode_stderr=False):
    outputs = {}
    for spec in SPECS:
        rc, out, err = run(spec, data)
        if rc != expect_rc:
            FAILS.append(f"{name} spec={spec}: rc={rc} want={expect_rc} out={out[:200]!r} err={err[:200]!r}")
            return
        outputs[spec] = out
    base = outputs[SPECS[0]]
    for spec, out in outputs.items():
        if out != base:
            FAILS.append(f"{name}: spec {spec} differs from {SPECS[0]}\n base={base[:300]!r}\n got ={out[:300]!r}")
            return
    if expect_events is not None:
        ev = [json.loads(l) for l in base.decode().splitlines() if l.strip()]
        if ev != expect_events:
            FAILS.append(f"{name}: events mismatch\n got={ev}\n want={expect_events}")
    print(f"OK  {name} ({len(base)} bytes out, {len(SPECS)} specs identical)")


def chunked(parts, ext=False, term=b"0\r\n\r\n"):
    out = bytearray()
    for part in parts:
        hdr = (f"{len(part):X};ext=1\r\n" if ext else f"{len(part):x}\r\n").encode()
        out += hdr + part + b"\r\n"
    out += term
    return bytes(out)


# 1. basic SSE
check("basic",
      chunked([b"event: ping\r\nid: 1\r\ndata: hello\r\n\r\n"]),
      expect_events=[{"type": "sse", "event": "ping", "id": "1", "data": "hello"}])

# 2. multi-byte UTF-8 split at every possible position
txt = "data: 中文🚀 emoji\r\n\r\n".encode()
check("utf8-split", chunked([txt]),
      expect_events=[{"type": "sse", "event": "message", "id": "", "data": "中文🚀 emoji"}])

# 3. invalid UTF-8 maximal-subsequence replacement (matches python)
bad = b"data: a\x80\xb0\xc3\x28\xe0\xa0\xa1\xf4\x90\x80\x80z\r\n\r\n"
check("utf8-bad", chunked([bad]),
      expect_events=[{"type": "sse", "event": "message", "id": "",
                      "data": bad[6:-4].decode("utf-8", "replace")}])

# 4. line endings: LF, CR, CRLF across every byte boundary
body = b"data: a\ndata: b\rdata: c\r\ndata: d\r\r\r\n"
check("line-endings", chunked([body]))

# 5. CRLF split so CR is last byte of a chunk and LF first of next
parts = [b"event: e\r\ndata: x\r", b"\n\r\n"]
check("crlf-split-outer", chunked(parts))

# 6. leading-space rule: strip exactly one 0x20, keep the rest and tabs
body = b"data:    two-spaces-plus\r\ndata:\ttab\r\ndata:nospace\r\n\r\n"
check("leading-space", chunked([body]),
      expect_events=[{"type": "sse", "event": "message", "id": "",
                      "data": "   two-spaces-plus\n\ttab\nnospace"}])

# 7. id persistence across events and blank lines; event reset
body = (b"id: 42\r\nevent: alpha\r\ndata: one\r\n\r\n"
        b"data: two\r\n\r\n"
        b": comment\r\nevent: beta\r\ndata: three\r\n\r\n")
check("id-persist", chunked([body]),
      expect_events=[
          {"type": "sse", "event": "alpha", "id": "42", "data": "one"},
          {"type": "sse", "event": "message", "id": "42", "data": "two"},
          {"type": "sse", "event": "beta", "id": "42", "data": "three"},
      ])

# 8. id with NUL is ignored; multi data lines joined with LF
body = b"id: bad\x00id\r\nid: good\r\ndata: x\r\ndata: y\r\n\r\n"
check("id-nul", chunked([body]),
      expect_events=[{"type": "sse", "event": "message", "id": "good", "data": "x\ny"}])

# 9. field with no colon -> empty value; comment line ignored
body = b"junkfield\r\ndata\r\n\r\n"
check("no-colon", chunked([body]),
      expect_events=[{"type": "sse", "event": "message", "id": "", "data": ""}])

# 10. uppercase hex, extensions, multi chunks, trailers with trimming/lowercase
body1 = b"event: big\r\nid: e1\r\ndata: " + b"x" * 4096 + b"\r\n\r\n"
body2 = b"binary: Z9\r\nABC\r\n--Z9-fake\r\n--Z9--\r\n"
data = chunked([body1[:17], body1[17:], body2[:13], body2[13:]], ext=True,
               term=b"000;foo=bar\r\nX-Check:  ok \r\nX-LOWER:Va\r\n\r\n")
r0, out0, _ = run("1", data)
r1, out1, _ = run("4096", data)
ev = [json.loads(l) for l in out0.decode().splitlines()]
blob = [e for e in ev if e["type"] == "blob"]
assert r0 == 0 and r1 == 0 and out0 == out1, (r0, r1, out0[:200])
assert blob and blob[0]["bytes"] == len(b"ABC\r\n--Z9-fake\r\n--Z9--\r\n") - len(b"\r\n--Z9--\r\n"), blob
assert {"type": "trailer", "name": "x-check", "value": "ok"} in ev
assert {"type": "trailer", "name": "x-lower", "value": "Va"} in ev
print("OK  ext/uppercase/trailers/blob-fake-prefix")

# 11. zero-length blob (no CRLF before marker); marker CRLF is the chunk trailer
zbody = b"binary: E\r\n--E--\r\n"
stream = (f"{len(zbody):x}\r\n").encode() + zbody + b"0\r\n\r\n"
rc, out, _ = run("1", stream)
ev = [json.loads(l) for l in out.decode().splitlines()]
assert rc == 0, out
assert ev[0] == {"type": "blob", "boundary": "E", "bytes": 0,
                 "hash": "cbf29ce484222325"}, ev
# equivalence across every spec
outs = {sp: run(sp, stream)[1] for sp in SPECS}
assert len(set(outs.values())) == 1
print("OK  zero-length-blob")

# 11b. zero-length blob followed by a normal SSE chunk (marker is chunk trailer)
stream = (f"{len(zbody):x}\r\n").encode() + zbody + chunked([b"data: after\r\n\r\n"])
outs = {sp: run(sp, stream) for sp in SPECS}
assert all(v[0] == 0 for v in outs.values()), outs
assert len(set(v[1] for v in outs.values())) == 1
print("OK  zero-blob-then-sse")

# 12. blob whose body contains partial marker overlaps at every split point.
# Layout mirrors cmd_gen: the chunk includes body + marker, whose trailing
# CRLF doubles as the chunk trailer.
marker = b"\r\n--BND--\r\n"
for prefix in (b"", b"\r", b"\r\n", b"\r\n-", b"\r\n--", b"\r\n--BND",
               b"\r\n--BND-", b"\r\n--BND--", b"\r\n--BND--\r", b"x\r\n--BND--\r"):
    body = b"binary: BND\r\n" + prefix + b"payload"
    chunk = body + marker
    stream = (f"{len(chunk):x}\r\n").encode() + chunk + b"0\r\n\r\n"
    outs = {}
    for sp in SPECS:
        r, o, e = run(sp, stream)
        assert r == 0, (sp, o, e)
        outs[sp] = o
    assert len(set(outs.values())) == 1, prefix
    ev = [json.loads(x) for x in outs["1"].decode().splitlines()]
    want_body = prefix + b"payload"
    assert ev[0]["type"] == "blob" and ev[0]["bytes"] == len(want_body), (prefix, ev)
print("OK  blob partial-marker overlaps")

# 13. hash correctness vs python FNV-1a
body_bytes = bytes((i * 31 + 17) & 0xFF for i in range(10000))
chunk = b"binary: H\r\n" + body_bytes + b"\r\n--H--\r\n"
stream = (f"{len(chunk):x}\r\n").encode() + chunk + b"0\r\n\r\n"
rc, out, _ = run("3", stream)
h = 0xcbf29ce484222325
for b in body_bytes:
    h ^= b
    h = (h * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
ev = json.loads(out.decode().splitlines()[0])
assert rc == 0 and ev["hash"] == f"{h:016x}" and ev["bytes"] == len(body_bytes), ev
print("OK  fnv-hash")

# 14. error cases: each must be rc=1 with an error event and identical output
err_cases = {
    "bad-header": b"ZZ\r\n",
    "truncated": b"10\r\nabc",
    "bad-crlf": b"3\r\nabcxx",
    "trailing": chunked([b"x"]) + b"EXTRA",
    "unclosed-blob": chunked([b"binary: Q\r\nstuff\r\n--Q--\r"]),
    "bad-trailer": b"0\r\nBad Name: v\r\n\r\n",
    "no-colon-trailer": b"0\r\nHead\r\n\r\n",
    "8-hex-limit": b"123456789\r\n",
    "0x-prefix": b"0x5\r\n",
    "leading-space-hdr": b" 5\r\n",
    "bare-lf-hdr": b"5\n",
    "data-too-large": chunked([b"data: " + b"y" * (1024 * 1024 + 1) + b"\r\n\r\n"]),
    "bad-boundary-empty": chunked([b"binary: \r\n"]),
}
for name, d in err_cases.items():
    outs = {}
    for sp in SPECS:
        r, o, e = run(sp, d)
        if r != 1:
            FAILS.append(f"{name}: rc={r} want 1 ({sp}) {o[:120]!r}")
            break
        outs[sp] = o
    else:
        if len(set(outs.values())) != 1:
            FAILS.append(f"{name}: error output differs across specs")
        else:
            ev = json.loads(outs["1"].decode().splitlines()[0])
            if ev.get("type") != "error":
                FAILS.append(f"{name}: not an error event: {ev}")
            else:
                print(f"OK  error:{name} -> {ev['code']}")

# 15. empty input / immediate EOF
for name, d in [("empty", b""), ("zero-only", b"0\r\n\r\n")]:
    outs = {sp: run(sp, d) for sp in SPECS}
    rcs = {v[0] for v in outs.values()}
    if name == "empty":
        if rcs != {1}: FAILS.append(f"{name}: expected rc 1")
        else: print(f"OK  {name} rc=1")
    else:
        if rcs != {0} or any(v[1] for v in outs.values()): FAILS.append(f"{name}: {outs}")
        else: print(f"OK  {name} rc=0 no output")

# 16. long single line (formerly 512B stack overflow)
data = chunked([b"event: big\r\ndata: " + b"z" * 200000 + b"\r\n\r\n"])
rc, out, _ = run("1", data)
ev = json.loads(out.decode().strip())
assert rc == 0 and len(ev["data"]) == 200000, (rc, out[:100])
print("OK  long-line 200KB")

# 17. JSON escaping of control chars
data = chunked([b'data: a"b\\c\t\r\ndata: x\x01y\r\n\r\n'])
rc, out, _ = run("1", data)
ev = json.loads(out.decode().strip())
assert ev["data"] == 'a"b\\c\t\nx\x01y', ev
print("OK  json-escaping")

# 18. chunk-spec CLI validation
for bad in ["0", "16777217", "rand:1:0", "rand:1:99999999", "x", "rand:x:3", "file:/no/such/file"]:
    r = subprocess.run([str(BIN), "--chunk-spec", bad], input=b"", capture_output=True)
    if r.returncode != 2:
        FAILS.append(f"spec {bad!r}: rc={r.returncode} want 2")
print("OK  cli validation" if not any(f.startswith("spec") for f in FAILS) else "")

print()
if FAILS:
    print("FAILURES:")
    for f in FAILS: print(" -", f)
    sys.exit(1)
print("ALL SCRATCH CHECKS PASSED")
