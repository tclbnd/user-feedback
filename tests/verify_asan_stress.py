import json
import os
import struct
import subprocess

BIN = os.path.join(os.getcwd(), "wsstream_asan")


def fnv64(data):
    h = 0xCBF29CE484222325
    for b in data:
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def ws(op, pl, fin=True, mask=b"\x01\x02\x03\x04", rsv=0):
    b0 = (0x80 if fin else 0) | (rsv << 4) | op
    n = len(pl)
    if n < 126:
        h = bytes([b0, 0x80 | n])
    elif n < 65536:
        h = struct.pack(">BBH", b0, 0xFE, n)
    else:
        h = struct.pack(">BBQ", b0, 0xFF, n)
    return h + mask + bytes(pl[i] ^ mask[i & 3] for i in range(n))


def mux(c, d):
    return struct.pack(">2sHH", b"WS", c, len(d)) + d


def mux_pieces(c, blob, piece):
    out, i = b"", 0
    while i < len(blob):
        out += mux(c, blob[i:i + piece])
        i += piece
    return out


def run(stream, *args):
    r = subprocess.run([BIN, "parse", "-", *args], input=stream,
                       capture_output=True)
    ev = [json.loads(l) for l in r.stdout.decode().splitlines()] if r.stdout else []
    return r.returncode, ev, r.stderr.decode()


fails = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        fails.append(name)


# all 64 channels, one frame each, byte-at-a-time delivery, high channels first
stream = b""
for c in list(range(63, -1, -1)):
    body = f"ch{c}".encode() * 5
    stream += mux(c, ws(1, body))
ref_rc, ref_ev, err = run(stream)
check("64chan baseline clean", ref_rc == 0 and len(ref_ev) == 64, err)
rc, ev, err = run(stream, "--chunk-size", "1")
check("64chan byte-at-a-time equal", rc == 0 and ev == ref_ev, err)
check("64chan chan63 present", any(e.get("chan") == 63 for e in ev))

# 4 MiB exact boundary frame split into many small mux pieces, channel 63
big = bytes((i * 31 + 7) & 0xFF for i in range(4 * 1024 * 1024))
blob = ws(2, big)
stream = mux_pieces(63, blob, 33333)
rc, ev, err = run(stream, "--chunk-size", "1")
check("4MiB frame ok", rc == 0 and ev == [
    {"chan": 63, "type": "binary", "bytes": len(big), "fnv64": fnv64(big)}],
    f"{rc} {err} {ev[:1]}")

# 4 MiB + 1 rejected at header, channel isolated, neighbor survives
over = struct.pack(">BBQ", 0x82, 0x7F, 4 * 1024 * 1024 + 1)
stream = mux(10, over) + mux(11, ws(1, b"alive")) + mux(10, ws(1, b"dead-later"))
rc, ev, err = run(stream, "--chunk-size", "1")
check("frame too large isolation",
      [(e.get("chan"), e.get("code") or e.get("type")) for e in ev]
      == [(10, "FRAME_TOO_LARGE"), (11, "text")], str(ev))

# heavy interleaving: 8 channels, fragmented messages + control, byte delivery
stream = b""
for c in range(8):
    p = (f"message-{c}-" * 100).encode()
    half = len(p) // 2
    stream += mux(c, ws(1, p[:half], fin=False))
for c in range(8):  # pings interleave before any fragment closes
    stream += mux(c, ws(9, b"p"))
for c in range(8):  # close all fragments
    p = (f"message-{c}-" * 100).encode()
    half = len(p) // 2
    stream += mux(c, ws(0, p[half:], fin=True))
ref_rc, ref_ev, _ = run(stream)
rc, ev, err = run(stream, "--chunk-size", "1")
check("interleaved fragment byte delivery", rc == 0 and ev == ref_ev, err)
order = [(e["chan"], e["type"]) for e in ref_ev]
# each channel must emit ping before its text, and text bytes are full length
for c in range(8):
    pi = next(i for i, x in enumerate(order) if x == (c, "ping"))
    ti = next(i for i, x in enumerate(order) if x == (c, "text"))
    check(f"chan{c} ping before text", pi < ti)
    full = (f"message-{c}-" * 100).encode()
    check(f"chan{c} full reassembly",
          ref_ev[ti] == {"chan": c, "type": "text", "bytes": len(full),
                         "fnv64": fnv64(full)})

# every malformed UTF-8 shape, byte-at-a-time, isolated from good channel
bad_utf8 = [b"\xc0\xaf", b"\xe0\x80\x80", b"\xed\xa0\x80", b"\xed\xbf\xbf",
            b"\xf4\x90\x80\x80", b"\x80", b"\xf8\x80", b"\xe4\xb8",
            b"\xc2", b"\xe0", b"\xf0", b"\xff"]
for j, bad in enumerate(bad_utf8):
    ch = 20 + (j % 40)
    s = mux(ch, ws(1, bad)) + mux(0, ws(1, b"good"))
    rc, ev, err = run(s, "--chunk-size", "1")
    codes = [e.get("code") for e in ev if e.get("chan") == ch]
    check(f"badutf8 {bad.hex()}", codes == ["BAD_UTF8"]
          and any(e.get("chan") == 0 and e.get("type") == "text" for e in ev),
          str(ev))

# close code matrix
good_codes = [1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 3000, 4999]
for code in good_codes:
    rc, ev, _ = run(mux(3, ws(8, struct.pack(">H", code))))
    check(f"close {code} accepted", rc == 0 and ev[0]["status"] == code, str(ev))
for code in [0, 999, 1004, 1005, 1006, 1012, 2999, 5000, 65535]:
    rc, ev, _ = run(mux(3, ws(8, struct.pack(">H", code))), "--chunk-size", "1")
    check(f"close {code} rejected",
          any(e.get("code") == "BAD_CLOSE" for e in ev), str(ev))

print()
if fails:
    print(f"{len(fails)} FAILURES", fails)
    raise SystemExit(1)
print("ASAN STRESS ALL PASSED")
