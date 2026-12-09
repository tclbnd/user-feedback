import json, os, random, subprocess

ROOT = "/private/tmp/zq-single-pilot-9uegrdqb/N43/work"
TMP = os.path.join(ROOT, ".tmp")

def run(binname, data, chunk):
    p = os.path.join(TMP, "fz.sse")
    with open(p, "wb") as f:
        f.write(data)
    env = dict(os.environ)
    env["ASAN_OPTIONS"] = "detect_leaks=0:abort_on_error=1"
    r = subprocess.run([os.path.join(ROOT, binname), "parse", p, str(chunk)],
                       capture_output=True, env=env)
    assert r.returncode == 0, (binname, r.stderr)
    assert b"Sanitizer" not in r.stderr and b"runtime error" not in r.stderr, r.stderr
    return json.loads(r.stdout)

TOKENS = [
    'data: {"ch":0,"delta":"',
    'data:{"ch":31,"delta":"',
    'data: {"ch": 5, "delta": "',
    '<think>', '</think>', '<tool_call id=\\"i\\" name=\\"n\\">',
    '<tool_call id=\\"a > b\\" name=\\"x\\">', '</tool_call>',
    'plain text ', '   spaces', '<tool', '</think', '<', '>', '\\n', '\\t',
    '\\u00e9', '\\ud83d\\ude00', '\\\\', '\\"', '{"k":1}', '[1,2]',
    '}\n\n', '"\n\n', '\r\n', '\r', '\n', ': comment\n',
    'data: [DONE]\n\n', 'data: ' + 'Q' * 100,
]

rnd = random.Random(123)
fails = 0
for it in range(120):
    n = rnd.randrange(1, 60)
    data = b""
    if it % 4 == 0:
        data += b'\xef\xbb\xbf'
    for _ in range(n):
        data += rnd.choice(TOKENS).encode()
    # occasionally inject raw arbitrary bytes
    if it % 7 == 0:
        data += bytes(rnd.randrange(256) for _ in range(rnd.randrange(20)))
        data += b'\n\n'
    ref = run("ssejson", data, 0)
    for c in [1, 2, 3, 7, 13, 64, 257, 4096]:
        got = run("ssejson", data, c)
        if got != ref:
            fails += 1
            print("MISMATCH it=%d chunk=%d\n ref=%s\n got=%s" % (it, c, ref, got))
            break
    # ASAN on a subset
    if it % 3 == 0:
        agot = run("ssejson_asan", data, rnd.choice([1, 2, 5, 13, 4096]))
        if agot != ref:
            fails += 1
            print("ASAN MISMATCH it=%d\n ref=%s\n got=%s" % (it, ref, agot))
print("fuzz done, fails =", fails)
assert fails == 0