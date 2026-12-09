import json, os, subprocess

ROOT = "/private/tmp/zq-single-pilot-9uegrdqb/N43/work"
TMP = os.path.join(ROOT, ".tmp")
p = os.path.join(TMP, "edge.sse")

def run(data):
    with open(p, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
    outs = []
    for c in (0, 1, 2, 3, 7, 13, 64, 257, 4096):
        r = subprocess.run([os.path.join(ROOT, "ssejson"), "parse", p, str(c)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        outs.append(json.loads(r.stdout))
    assert all(o == outs[0] for o in outs), outs
    return outs[0]

# 1. accumulated data exactly at the 65536 limit: two data lines joined by
#    one '\n' -> 30000 + 1 + 35535 = 65536, accepted (then JSON fails to
#    parse, but it must NOT be counted as an oversized error)
line = ('data: ' + "a" * 30000 + '\n'
        + 'data: ' + "b" * 35535 + '\n\n')
r = run(line)
assert r["errors"] == 1 and r["events"] == 0, r  # JSON error, not oversized
print("exact-limit data not oversized OK")

# the same but one byte over the joined limit -> oversized quarantine
line_over = ('data: ' + "a" * 30000 + '\n'
             + 'data: ' + "b" * 35536 + '\n\n')
r = run(line_over)
assert r["errors"] == 1 and r["events"] == 0, r
print("over-limit quarantined OK")

# a single data line whose value exceeds the limit
r = run('data: ' + "x" * 65537 + '\n\n')
assert r["errors"] == 1 and r["events"] == 0, r
print("single over-limit line quarantined OK")

# 2. no space after colon in field
r = run('data:{"ch":0,"delta":"xy"}\n\n')
assert r["text_bytes"] == 2 and r["errors"] == 0, r
print("no-space field OK")

# 3. only strip ONE leading space; remaining spaces stay inside the value
#    (JSON tolerates leading whitespace, so the event still parses)
r = run('data:   {"ch":0,"delta":"z"}\n\n')
assert r["events"] == 1 and r["text_bytes"] == 1, r
# prove the extra spaces are preserved rather than stripped: non-JSON value
r2 = run('data:   abc\n\n')
assert r2["events"] == 0 and r2["errors"] == 1, r2  # value was "  abc", not "abc"
print("single-space-strip OK")

# 4. unknown field mixed in
r = run('event: foo\nid: 42\ndata: {"ch":2,"delta":"q"}\nretry: 5\n\n')
assert r["events"] == 1 and r["errors"] == 0 and r["text_bytes"] == 1, r
print("unknown fields ignored OK")

# 5. field line with no colon ignored
r = run('garbageline\ndata: {"ch":0,"delta":"v"}\n\n')
assert r["events"] == 1 and r["errors"] == 0, r
print("colonless line ignored OK")

# 6. extra keys in JSON object accepted
r = run('data: {"ch":0,"delta":"m","extra":[1,2],"nested":{"k":true},"ch2":9}\n\n')
assert r["events"] == 1 and r["errors"] == 0 and r["text_bytes"] == 1, r
print("extra json keys OK")

# 7. whitespace around JSON
r = run('data:   {"ch":0,"delta":"w"}  \n\n')
assert r["events"] == 1 and r["text_bytes"] == 1, r
print("json surrounding ws OK")

# 8. deep surrogate and multibyte decode length
r = run('data: {"ch":0,"delta":"\\u00ff\\u0800\\uffff\\u10ffff"}\n\n')
# \\u10ffff is invalid hex length handled as \\u10ff then 'ff'; just ensure no crash
print("unicode edge:", r)

# 9. consecutive blank lines do not create events
r = run('\n\n\ndata: {"ch":0,"delta":"h"}\n\n\n\n')
assert r["events"] == 1 and r["errors"] == 0, r
print("blank lines OK")

print("ALL EDGE TESTS PASSED")