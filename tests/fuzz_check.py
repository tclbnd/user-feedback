#!/usr/bin/env python3
import json
import os
import random
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def name_bytes(rng, depth=0, force_bad=False):
    kind = rng.randrange(8) if not force_bad else rng.randrange(12)
    if kind == 0:
        return b"\x00"
    if kind == 1:
        return bytes([rng.choice([0x40, 0x80, 0xBF, 0xC0])]) + bytes([rng.randrange(256)])
    if kind == 2:
        n = rng.randrange(1, 64)
        return bytes([n]) + bytes(rng.randrange(256) for _ in range(n))
    if kind == 3:
        target = rng.randrange(0, 80)
        return bytes([0xC0 | (target >> 8), target & 0xFF])
    if kind == 4:
        # A self/forward-ish pointer at an arbitrary low encoded offset.
        return bytes([0xC0, rng.randrange(256)])
    if kind == 5 and depth < 3:
        prefix = bytes([rng.randrange(1, 5)]) + b"a" * rng.randrange(0, 4)
        return prefix + name_bytes(rng, depth + 1, force_bad)
    labels = b"".join(bytes([len(x)]) + x for x in
                      (b"www", b"example", b"com", b"ns1", b"_tcp"))
    return labels + b"\x00"


def dns_packet(rng):
    qd = rng.randrange(0, 3)
    an = rng.randrange(0, 3)
    ns = rng.randrange(0, 3)
    ar = rng.randrange(0, 3)
    flags = rng.choice([0x8180, 0x0100, 0x8000, 0x0000,
                        0x8180 | 0x0040, 0x8000 | (rng.choice([3, 6, 7]) << 11)])
    msg = bytearray(struct.pack(">HHHHHH", rng.randrange(65536), flags, qd, an, ns, ar))
    for _ in range(qd):
        msg += name_bytes(rng)
        msg += struct.pack(">HH", rng.choice([1, 2, 28, 41, 33, rng.randrange(65536)]),
                           rng.randrange(65536))
    for section in range(3):
        count = (an, ns, ar)[section]
        for _ in range(count):
            msg += name_bytes(rng)
            rtype = rng.choice([1, 2, 5, 6, 12, 15, 16, 28, 33, 41,
                                rng.randrange(65536)])
            rclass = rng.choice([1, 512, 1232, rng.randrange(65536)])
            rdlen = rng.randrange(0, 80)
            rdata = bytes(rng.randrange(256) for _ in range(rdlen))
            if rtype == 1:
                rdata = bytes(rng.randrange(256) for _ in range(rng.choice([0, 3, 4, 5])))
            elif rtype == 28:
                rdata = bytes(rng.randrange(256) for _ in range(rng.choice([0, 15, 16, 17])))
            elif rtype in (2, 5, 12):
                rdata = name_bytes(rng)
            elif rtype == 15:
                rdata = struct.pack(">H", rng.randrange(65536)) + name_bytes(rng)
            elif rtype == 6:
                rdata = name_bytes(rng) + name_bytes(rng) + bytes(rng.randrange(256) for _ in range(rng.choice([0, 19, 20, 21])))
            elif rtype == 16:
                rdata = b"".join(bytes([min(rng.randrange(0, 8), rng.choice([0, 1, 3, 10]))]) +
                                  bytes(rng.randrange(256) for _ in range(min(rng.randrange(0, 8), 10)))
                                  for _ in range(rng.randrange(0, 4)))
            elif rtype == 33:
                rdata = struct.pack(">HHH", rng.randrange(65536), rng.randrange(65536),
                                    rng.randrange(65536)) + name_bytes(rng)
            elif rtype == 41:
                rdata = b"".join(struct.pack(">HH", rng.randrange(65536), rng.randrange(0, 8)) +
                                 bytes(rng.randrange(256) for _ in range(rng.randrange(0, 9)))
                                 for _ in range(rng.randrange(0, 3)))
            msg += struct.pack(">HHIH", rtype, rclass, rng.randrange(0, 100000), len(rdata)) + rdata
    # Mutate/truncate sometimes.
    mode = rng.randrange(10)
    if mode == 0 and msg:
        del msg[rng.randrange(len(msg)):]
    elif mode == 1 and msg:
        i = rng.randrange(len(msg))
        msg[i] = rng.randrange(256)
    elif mode == 2 and len(msg) > 2:
        i = rng.randrange(len(msg) - 1)
        msg[i:i + rng.randrange(1, 4)] = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 4)))
    return bytes(msg[:65535])


def make_archive(rng, messages):
    out = bytearray(struct.pack("<8sII", b"DNSW01\x00\x00", len(messages),
                                rng.choice([0, 0, 0, 1])))
    for i, m in enumerate(messages):
        if rng.randrange(5) == 0:
            m = m[:rng.randrange(len(m) + 1)]
        mlen = len(m)
        if rng.randrange(8) == 0:
            mlen = rng.choice([0, 1, 11, 12, len(m), len(m) + rng.randrange(1, 20)])
        crc = zlib.crc32(m) & 0xffffffff
        if rng.randrange(10) == 0:
            crc ^= 1 << rng.randrange(32)
        reserved = rng.choice([0, 0, 0, 1])
        out += struct.pack("<HHII", reserved, mlen, rng.randrange(1 << 32), crc)
        out += m
    if rng.randrange(4) == 0:
        out += bytes(rng.randrange(256) for _ in range(rng.randrange(0, 20)))
    if rng.randrange(10) == 0:
        return bytes(out[:rng.randrange(len(out) + 1)])
    return bytes(out)


def run(binary, data, tmpdir):
    path = tmpdir / "fuzz.dnsw"
    path.write_bytes(data)
    try:
        r = subprocess.run([str(ROOT / binary), "decode", str(path)],
                           capture_output=True, text=True, timeout=2)
    except subprocess.TimeoutExpired as e:
        return "TIMEOUT", (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or ""), (e.stderr or b"").decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
    return r.returncode, r.stdout, r.stderr


def main():
    rng = random.Random(20261209)
    binaries = ["dnswire"]
    if (ROOT / "dnswire_asan").exists():
        binaries.append("dnswire_asan")
    with tempfile.TemporaryDirectory(dir=str(ROOT / ".tmp")) as td:
        tmp = Path(td)
        for case in range(600):
            count = rng.randrange(1, 4)
            messages = [dns_packet(rng) for _ in range(count)]
            data = make_archive(rng, messages)
            results = []
            for binary in binaries:
                rc, out, err = run(binary, data, tmp)
                if "AddressSanitizer" in err or "runtime error:" in err or "UndefinedBehaviorSanitizer" in err:
                    print(f"SANITIZER FAIL case={case} binary={binary}")
                    print(err[-4000:])
                    print(data.hex())
                    return 1
                results.append((rc, out))
            if len(results) == 2 and results[0] != results[1]:
                print(f"MISMATCH case={case}")
                print("release:", results[0])
                print("asan   :", results[1])
                print(data.hex())
                return 1
            rc, out = results[0]
            if rc == 0:
                try:
                    payload = json.loads(out)
                    assert payload["ok"] is True
                except Exception as e:
                    print(f"BAD SUCCESS OUTPUT case={case}: {out!r} {e}")
                    print(data.hex())
                    return 1
            else:
                try:
                    payload = json.loads(out)
                    assert payload["ok"] is False and isinstance(payload.get("error"), str)
                except Exception:
                    print(f"BAD ERROR OUTPUT case={case} rc={rc}: {out!r}")
                    print(data.hex())
                    return 1
    print("fuzz differential OK: 600 cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
