import json, os, random, subprocess

ROOT = "/private/tmp/zq-single-pilot-9uegrdqb/N43/work"
TMP = os.path.join(ROOT, ".tmp")

def run(binname, data, chunk):
    p = os.path.join(TMP, "fz2.sse")
    with open(p, "wb") as f:
        f.write(data)
    env = dict(os.environ)
    env["ASAN_OPTIONS"] = "detect_leaks=0:abort_on_error=1"
    r = subprocess.run([os.path.join(ROOT, binname), "parse", p, str(chunk)],
                       capture_output=True, env=env)
    assert r.returncode == 0, (binname, r.stderr)
    assert b"Sanitizer" not in r.stderr and b"runtime error" not in r.stderr, r.stderr
    return json.loads(r.stdout)

# richer token alphabet incl. every state transition and framing edge
TOK = [
    'data: {"ch":%d,"delta":"' % random.randrange(32),
    'data:{"ch":%d,"delta":"' % random.randrange(32),
    '<think>', '</think>', '<tool_call id=\\"i\\" name=\\"n\\">',
    '<tool_call>', '<tool_call id=\\"x > y\\"  name=\\"z\\" >',
    '</tool_call>', '</tool_call', '<tool_call',
    'txt ', '   ', '<', '>', '/', '\\', '"', '\\\\', '\\"',
    '\\n', '\\r', '\\t', '\\b', '\\f', '\\/', '\\u0041',
    '\\ud83d', '\\ude00', '\\uZZZZ', '\\q',
    '{"a":1}', '[]', 'true', 'null', '12',
    '}\n\n', '"\n\n', '\r\n', '\r', '\n\n', '\n', ': c\n',
    'data: [DONE]\n\n', 'event: x\n', 'id: 7\n', 'retry: 1\n',
    'data: ' + 'P' * 500 + '\n',
]

rnd = random.Random(2024)
fails = 0
for it in range(250):
    parts = []
    if it % 5 == 0:
        parts.append('\xef\xbb\xbf')
    for _ in range(rnd.randrange(1, 80)):
        parts.append(rnd.choice(TOK))
    if it % 6 == 0:
        parts.append(bytes(rnd.randrange(256) for _ in range(rnd.randrange(40))).decode("latin1"))
        parts.append('\n\n')
    data = "".join(parts).encode("latin1")
    ref = run("ssejson", data, 0)
    for c in (1, 2, 3, 5, 11, 17, 53, 257, 4096):
        if run("ssejson", data, c) != ref:
            fails += 1
            print("MISMATCH", it, c, ref)
            break
    if it % 2 == 0:
        if run("ssejson_asan", data, rnd.choice((1, 2, 7, 13, 100, 4096))) != ref:
            fails += 1
            print("ASAN MISMATCH", it)
print("heavy fuzz done, fails =", fails)
assert fails == 0