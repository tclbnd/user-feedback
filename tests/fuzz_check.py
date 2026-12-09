import struct
import subprocess

ROOT = "."


def f(t, fl, s, p):
    return struct.pack(">I", len(p))[1:] + bytes([t, fl]) + struct.pack(">I", s) + p


def m(c, d):
    return struct.pack(">2sHH", b"H2", c, len(d)) + d


stream = b""
for c in range(63):
    stream += m(c, f(0, 8, 1, b"\x09abc"))                     # bad padding
    stream += m(c, f(1, 0, 1, b"x") + f(0, 0, 1, b"y"))       # bad continuation
    stream += m(c, f(8, 0, 0, struct.pack(">I", 0x7fffffff))) # window overflow
    stream += m(c, f(4, 0, 3, b""))                            # bad control
    stream += m(c, f(0, 0, 1, b"z" * 16385))                   # too large
    stream += m(c, f(2, 0, 5, struct.pack(">I", 5) + b"\x01")) # self priority
stream += m(63, f(0, 1, 7, b"ok"))
stream += b"H2\x00\x0f\x00"                                   # truncated outer

p = subprocess.run(["./h2stream_asan", "parse", "-", "--chunk-size", "1"],
                   input=stream, capture_output=True)
err = p.stderr.decode()
lines = p.stdout.decode().splitlines()
print("returncode:", p.returncode)
print("stderr-empty:", err.strip() == "")
print("error-events:", sum(1 for l in lines if '"error"' in l))
print("conn63-survived:", any('"conn":63' in l.replace(" ", "") for l in lines))

# ---- randomized fuzz: valid mux framing, randomized inner frames ----
import random

random.seed(2026)
rstream = bytearray()
for _ in range(4000):
    cid = random.randrange(64)
    kind = random.randrange(12)
    if kind < 4:
        body = bytes(random.randrange(256) for _ in range(random.randrange(40)))
        inner = f(random.choice([0, 1, 2, 3, 4, 6, 7, 8, 9]),
                  random.randrange(32), random.choice([0, 1, 3, 9]), body)
    else:
        inner = f(kind % 10, random.randrange(32), random.choice([0, 1, 5]),
                 bytes(random.randrange(256) for _ in range(random.randrange(20))))
    if len(inner) <= 65535:
        rstream += m(cid, inner)
rstream = bytes(rstream)


def parse(args, blob):
    q = subprocess.run(["./h2stream_asan", "parse", "-"] + args,
                       input=blob, capture_output=True)
    return q.returncode, q.stdout, q.stderr


base_rc, base_out, base_err = parse([], rstream)
print("fuzz base stderr-empty:", base_err.strip() == b"")
for size in (1, 2, 3, 17, 128, 4096, 65535):
    rc, out, err = parse(["--chunk-size", str(size)], rstream)
    assert err.strip() == b"", err
    assert (rc, out) == (base_rc, base_out), size
for seed in (11, 22, 33):
    rc, out, err = parse(["--rand-chunk", str(seed), "257"], rstream)
    assert err.strip() == b"", err
    assert (rc, out) == (base_rc, base_out), seed
print("fuzz chunk-invariance: OK across", len(rstream), "bytes")

# ---- peak RSS for both operating modes ----
import resource as _res
b = subprocess.run(["./h2stream", "bench"], capture_output=True)
assert b.returncode == 0 and b"error" not in b.stdout
big = rstream * 20  # ~2.2 MiB, fed one byte at a time
q = subprocess.run(["./h2stream", "parse", "-", "--chunk-size", "1", "--report-rss"],
                   input=big, capture_output=True)
print("parse peak:", q.stderr.decode().strip(), "returncode:", q.returncode)
assert int(q.stderr.decode().strip().split("=")[1]) < 16 * 1024


