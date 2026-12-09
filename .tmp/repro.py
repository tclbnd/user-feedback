import json, os, subprocess
ROOT = "/private/tmp/zq-single-pilot-9uegrdqb/N43/work"
TMP = os.path.join(ROOT, ".tmp")

p = os.path.join(TMP, "big.sse")
with open(p, "wb") as f:
    f.write(b'data: ' + b'x' * 70000 + b'\n\n')
    f.write(b'data: {"ch":0,"delta":"ok"}\n\n')
r = subprocess.run([os.path.join(ROOT, "ssejson"), "parse", p, "4096"],
                   capture_output=True, text=True)
print(r.stdout, r.stderr)

# also test a data line that overflows MAX_EVENT_DATA but stays under LINE_CAP
p2 = os.path.join(TMP, "big2.sse")
with open(p2, "wb") as f:
    f.write(b'data: ' + b'y' * 65537 + b'\n\n')
r2 = subprocess.run([os.path.join(ROOT, "ssejson"), "parse", p2, "1"],
                    capture_output=True, text=True)
print(r2.stdout, r2.stderr)

