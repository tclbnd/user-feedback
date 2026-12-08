#!/usr/bin/env python3
"""Encode -> decode --dump roundtrip fidelity tests for colframe."""
import json
import os
import random
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TD = tempfile.mkdtemp(prefix="colframe_rt_")
os.makedirs(TD, exist_ok=True)
BIN = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "colframe")

failures = []


def run(args):
    return subprocess.run([BIN] + args, capture_output=True, text=True)


def roundtrip(name, tsv):
    inp = os.path.join(TD, name + ".tsv")
    cfr = os.path.join(TD, name + ".cfr")
    out = os.path.join(TD, name + ".out.tsv")
    with open(inp, "w", encoding="utf-8") as f:
        f.write(tsv)
    r1 = run(["encode", inp, cfr])
    if r1.returncode != 0:
        failures.append((name, "encode failed", r1.stdout, r1.stderr))
        return None
    r2 = run(["decode", cfr, "--dump", out])
    if r2.returncode != 0:
        failures.append((name, "decode failed", r2.stdout, r2.stderr))
        return None
    got = open(out, encoding="utf-8").read()
    if got != tsv:
        failures.append((name, "dump mismatch", repr(got[:200]), repr(tsv[:200])))
    info = json.loads(r2.stdout)
    # decode again without dump: checksum must be identical
    r3 = run(["decode", cfr])
    info2 = json.loads(r3.stdout)
    if info["checksum"] != info2["checksum"]:
        failures.append((name, "checksum unstable", info, info2))
    return info


# 1. the shipped example
rt1 = roundtrip("sample", open(os.path.join(ROOT, "examples/sample.tsv"), encoding="utf-8").read())

# 2. every codec, nulls interleaved, extreme integers
hdr = "int:plain\tint:rle\tint:delta\tstr:dict\n"
rows = [
    ("0", "0", "0", ""),
    ("\\N", "\\N", "\\N", "\\N"),
    (str(2**63 - 1), str(-(2**63)), str(-(2**63)), "héllo"),
    (str(-(2**63)), str(2**63 - 1), str(2**63 - 1), "世界"),
    ("-1", "-1", "-1", "a"),
    ("1", "1", "1", "a"),
    ("\\N", "7", "-7", "\\N"),
    ("9223372036854775807", "-9223372036854775808", "42", "🙂🙃"),
]
tsv = hdr + "".join("\t".join(r) + "\n" for r in rows)
info = roundtrip("extremes", tsv)
# row 1: 4 nulls; row 6: col0 and col3 null (2) -> 6 total
assert info and info["rows"] == 8 and info["nulls"] == 6, info

# 3. zero data rows
roundtrip("zerorows", hdr)

# 4. all-null columns
tsv = hdr + "".join("\\N\t\\N\t\\N\t\\N\n" for _ in range(50))
info = roundtrip("allnull", tsv)
assert info and info["nulls"] == 200, info

# 5. single row, single column per codec
for tag, val in [("int:plain", "123"), ("int:rle", "123"),
                 ("int:delta", "123"), ("str:dict", "xy")]:
    roundtrip("single_" + tag.replace(":", "_"), tag + "\n" + val + "\n")

# 6. large randomized frame (~big), mostly unique strings, runs, nulls
rng = random.Random(42)
vocab = ["s%04d" % i for i in range(200)]
lines = ["int:plain\tint:rle\tint:delta\tstr:dict"]
N = 120000
for i in range(N):
    if i % 17 == 0:
        lines.append("\\N\t\\N\t\\N\t\\N")
    else:
        a = rng.randrange(-10**12, 10**12)
        b = rng.randrange(0, 8)                      # tiny range -> long RLE runs
        c = rng.randrange(-5, 5)                     # small deltas
        s = vocab[rng.randrange(len(vocab))]
        lines.append(f"{a}\t{b}\t{c}\t{s}")
big_tsv = "\n".join(lines) + "\n"
info = roundtrip("big", big_tsv)
assert info and info["rows"] == N, info

# 7. ASCII-only stress with tab/newline-free content, duplicate strings
lines = ["str:dict"]
for i in range(30000):
    lines.append(vocab[i % len(vocab)])
roundtrip("dict30k", "\n".join(lines) + "\n")

if failures:
    print(f"FAILURES: {len(failures)}")
    for f in failures:
        print(" ", f)
    sys.exit(1)
print("ROUNDTRIP ALL OK")
