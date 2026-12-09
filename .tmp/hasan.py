import json, os, random, subprocess

ROOT = "/private/tmp/zq-single-pilot-9uegrdqb/N43/work"
BIN = os.path.join(ROOT, "ssejson_asan")
TMP = os.path.join(ROOT, ".tmp")
ENV = dict(os.environ)
ENV["ASAN_OPTIONS"] = "detect_leaks=0:abort_on_error=1"

def parse(data, chunk):
    p = os.path.join(TMP, "t_%d_%d.sse" % (chunk, random.randrange(1 << 30)))
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(p, mode) as f:
        f.write(data)
    r = subprocess.run([BIN, "parse", p, str(chunk)], capture_output=True, env=ENV)
    os.unlink(p)
    assert r.returncode == 0, r.stderr
    assert b"Sanitizer" not in r.stderr, r.stderr
    assert b"runtime error" not in r.stderr, r.stderr
    return json.loads(r.stdout)

def J(ch, delta_text):
    return (b'data: ' + json.dumps({"ch": ch, "delta": delta_text}).encode()
            + b'\n\n')

rnd = random.Random(7)
rs = b""
for i in range(300):
    c = rnd.randrange(32)
    kind = rnd.randrange(8)
    if kind == 0:
        d = "text %d " % i
    elif kind == 1:
        d = "<think>r %d </think>" % i
    elif kind == 2:
        d = '<tool_call id="i%d" name="fn">{"a":"</tool_call>\\""}</tool_call>' % i
    elif kind == 3:
        d = 'a<tool_call id="x" name="y">{"k":[1,2,{}]}</tool_call>b'
    elif kind == 4:
        d = "tabs\there\r\nweird"
    elif kind == 5:
        d = "é中\U0001f600"
    elif kind == 6:
        d = "<think>nested <tool_call id=\"q\">x</tool_call> ok</think>"
    else:
        d = "plain"
    rs += J(c, d)

# add BOM, comments, CRLF, corruption and oversized events
rs = b'\xef\xbb\xbf' + b': hi\r\n' + rs
rs += b'data: {broken}\n\n'
rs += b'data: ' + b'z' * 70000 + b'\n\n'
rs += J(5, "after corruption")
rs += b'data: [DONE]\n\n'
rs += J(6, "after done")

ref = parse(rs, 0)
chunks = [1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 256, 1000, 4096, 60000]
for c in chunks:
    got = parse(rs, c)
    assert got == ref, (c, got, ref)
print("ASAN/UBSAN stream OK across", len(chunks), "chunk sizes")
print(ref)