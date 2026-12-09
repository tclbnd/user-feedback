import json, os, random, subprocess

ROOT = "/private/tmp/zq-single-pilot-9uegrdqb/N43/work"
BIN = os.path.join(ROOT, "ssejson")
TMP = os.path.join(ROOT, ".tmp")

def parse(data, chunk):
    p = os.path.join(TMP, "t_%d_%d.sse" % (chunk, random.randrange(1 << 30)))
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(p, mode) as f:
        f.write(data)
    r = subprocess.run([BIN, "parse", p, str(chunk)], capture_output=True)
    os.unlink(p)
    assert r.returncode == 0, r.stderr
    assert b"Sanitizer" not in r.stderr
    return json.loads(r.stdout)

CHUNKS = [0, 1, 2, 3, 5, 7, 13, 64, 257, 4096, 65536]

def check(name, data, expect=None, chunks=None):
    chunks = chunks or CHUNKS
    ref = parse(data, 0)
    for c in chunks:
        got = parse(data, c)
        assert got == ref, name + ": chunk " + str(c) + " mismatch\n ref=" + str(ref) + "\n got=" + str(got)
    if expect is not None:
        for k, v in expect.items():
            assert ref[k] == v, name + ": " + k + "=" + str(ref[k]) + " expected " + str(v) + " full=" + str(ref)
    print("OK  %-38s %s" % (name, ref))

def S(ch, delta):
    return ('data: {"ch":%d,"delta":"%s"}\n\n' % (ch, delta)).encode()

check("basic think+tool",
      b'data: {"ch":0,"delta":"Hello <think>plan</think><tool_call id=\\"t1\\" name=\\"calc\\">{\\"x\\":1}</tool_call> world"}\n\n',
      {"events": 1, "tool_calls": 1, "think_bytes": 4, "text_bytes": 12, "errors": 0})

check("crlf line endings",
      b'data: {"ch":1,"delta":"ab"}\r\n\r\ndata: {"ch":1,"delta":"cd"}\r\n\r\n',
      {"events": 2, "errors": 0})

check("lone cr endings",
      b'data: {"ch":2,"delta":"xy"}\r\rdata: {"ch":2,"delta":"z"}\r\r',
      {"events": 2, "errors": 0})

check("crlf no phantom dispatch",
      b'data: {"ch":0,"delta":"a"}\r\n\r\ndata: {"ch":0,"delta":"b"}\r\n\r\n',
      {"events": 2, "errors": 0})

check("leading spaces in data",
      b'data:{"ch":0,"delta":"   three spaces"}\n\n',
      {"events": 1, "text_bytes": 15})
check("one space stripped only",
      b'data: {"ch":0,"delta":"  x"}\n\n',
      {"events": 1, "text_bytes": 3})

check("multiline data join",
      b'data: {"ch":0,"delta":"line1\\nline2"}\n\n',
      {"events": 1, "text_bytes": 11})
check("multiline data fields",
      b'data: abc\ndata: def\n\n',
      {"events": 0, "errors": 1})

check("comment ignored",
      b': this is a comment\ndata: {"ch":0,"delta":"ok"}\n\n',
      {"events": 1, "text_bytes": 2})

check("bom skipped",
      b'\xef\xbb\xbfdata: {"ch":0,"delta":"ok"}\n\n',
      {"events": 1, "text_bytes": 2})
check("bom partial prefix only",
      b'\xef\xbb\n data: {"ch":0,"delta":"ok"}\n\n',
      None)
check("bom split across chunks",
      b'\xef\xbb\xbfdata: {"ch":0,"delta":"ok"}\n\n',
      {"events": 1, "text_bytes": 2}, chunks=[1, 2, 3, 4, 5, 7, 13])

check("invalid json isolated",
      b'data: {not json}\n\ndata: {"ch":0,"delta":"good"}\n\n',
      {"events": 1, "errors": 1, "text_bytes": 4})
check("missing ch",
      b'data: {"delta":"x"}\n\n',
      {"events": 0, "errors": 1})
check("missing delta",
      b'data: {"ch":3}\n\n',
      {"events": 0, "errors": 1})
check("ch out of range",
      b'data: {"ch":32,"delta":"x"}\n\ndata: {"ch":31,"delta":"y"}\n\n',
      {"events": 1, "errors": 1})
check("negative ch rejected",
      b'data: {"ch":-1,"delta":"x"}\n\n',
      {"events": 0, "errors": 1})

stream = b""
for i in range(50):
    stream += S(i % 32, "chan%d-text-%d" % (i % 32, i))
check("32 channels interleaved", stream, {"events": 50, "errors": 0})

check("think hides tool_call example",
      S(0, 'a<think>see <tool_call id=\\"q\\" name=\\"w\\">{}</tool_call> inside</think>b'),
      {"tool_calls": 0, "text_bytes": 2})

check("close marker inside json string",
      S(0, 'x<tool_call id=\\"t\\" name=\\"n\\">{\\"a\\":\\"</tool_call>\\"}</tool_call>y'),
      {"tool_calls": 1, "text_bytes": 2, "errors": 0})

check("escaped quote in tool string",
      S(0, '<tool_call id=\\"t\\" name=\\"n\\">{\\"q\\":\\"a\\\\\\"b</tool_call>c\\"}</tool_call>'),
      {"tool_calls": 1, "errors": 0})

check("attr quotes tolerate gt",
      S(0, '<tool_call id=\\"a > b\\" name=\\"x y\\">payload</tool_call>z'),
      {"tool_calls": 1, "text_bytes": 1})

check("unclosed think eof",
      S(0, "text<think>never closed"),
      {"errors": 1, "text_bytes": 4})
check("unclosed tool eof",
      S(0, 't<tool_call id=\\"i\\" name=\\"m\\">body'),
      {"errors": 1, "text_bytes": 1})
check("unclosed tag open eof",
      S(0, '<tool_call id=\\"i\\" name=\\"m\\"'),
      {"errors": 1, "text_bytes": 0})

check("done resets and continues",
      S(0, "a<think>open") + b'data: [DONE]\n\n' + S(1, "fresh"),
      {"errors": 1, "events": 2})

big = b'data: ' + b'x' * 70000 + b'\n\n'
check("oversized event dropped",
      big + S(0, "ok"),
      {"events": 1, "errors": 1, "text_bytes": 2})
payload = "a" * 65500
check("boundary size handling",
      ('data: {"ch":0,"delta":"%s"}\n\n' % payload).encode(),
      None)

check("unicode escapes",
      S(0, "\\u00e9\\u4e2d\\ud83d\\ude00"),
      {"events": 1, "errors": 0})
check("lone surrogate rejected",
      S(0, "\\ud800x"),
      {"events": 0, "errors": 1})

def J(ch, delta_text):
    # build a fully valid SSE data line via json for correct escaping
    return (b'data: ' + json.dumps({"ch": ch, "delta": delta_text}).encode()
            + b'\n\n')

rnd = random.Random(42)
rs = b""
for i in range(200):
    c = rnd.randrange(32)
    kind = rnd.randrange(6)
    if kind == 0:
        d = "plain text %d " % i
    elif kind == 1:
        d = "<think>reason %d </think>" % i
    elif kind == 2:
        d = '<tool_call id="i%d" name="fn">{"v":%d,"s":"x\\"y</tool_call>z"}</tool_call>' % (i, i)
    elif kind == 3:
        d = 'mixed <think>t</think> and <tool_call id="a" name="b">[1,2]</tool_call> end'
    elif kind == 4:
        d = "cr\rlf\n tab\ttab end"
    else:
        d = "AB end"
    rs += J(c, d)
check("randomized valid stream", rs, None)

corr = b""
corr += J(0, "start0")
corr += b'data: {"ch":0,"delta":"broken"}\n\n'   # valid baseline
corr += b'data: {not json at all}\n\n'           # malformed, isolated
corr += J(1, "chan1-text")
corr += b'data: {"ch":0,"delta":"\\q bad escape"}\n\n'
corr += J(0, "end0")
check("corruption isolation", corr, {"events": 4, "errors": 2})

ref = parse(rs, 1)
primes = [1, 2, 3, 4, 5, 6, 7, 8, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47,
          53, 59, 61, 67, 71, 73, 79, 83, 89, 97]
for c in primes:
    got = parse(rs, c)
    assert got == ref, (c, got, ref)
print("OK  prime-size exhaustive consistency")

print("\nALL HARNESS TESTS PASSED")