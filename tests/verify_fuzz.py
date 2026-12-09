import json
import os
import random
import struct
import subprocess

BIN = os.path.join(os.getcwd(), "wsstream_asan")


def fnv64(data):
    h = 0xCBF29CE484222325
    for b in data:
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def mux(c, d):
    return struct.pack(">2sHH", b"WS", c, len(d)) + d


def build(rng):
    """Build a stream of valid masked frames with occasional fragmentation."""
    out = b""
    open_frag = {}  # chan -> (text, accumulated)
    words = ["abc", "αβγ", "hello world", "z", "数据🚀", "0123456789"]
    for _ in range(400):
        c = rng.randrange(64)
        if c in open_frag:
            # A channel with an open fragment may only get continuations
            # or interleaved control frames; close it or add another part.
            is_text, acc = open_frag[c]
            if rng.random() < 0.3:
                # interleaved control frame does not touch fragment state
                ctl = 9 if rng.random() < 0.5 else 10
                cbody = rng.choice([b"", b"q", b"ping-payload"])
                cframe = encode_frame(0x80 | ctl, cbody, rng)
                out += mux(c, cframe)
                continue
            piece = rng.choice(words).encode()
            fin = rng.random() < 0.6
            b0 = 0x80 if fin else 0x00
            frame = encode_frame(b0, piece, rng)
            acc += piece
            if fin:
                del open_frag[c]
            else:
                open_frag[c] = (is_text, acc)
        else:
            is_text = rng.random() < 0.6
            op = 1 if is_text else 2
            piece = rng.choice(words).encode()
            fin = rng.random() < 0.75
            b0 = (0x80 if fin else 0x00) | op
            frame = encode_frame(b0, piece, rng)
            if not fin:
                open_frag[c] = (is_text, piece)
        # split the frame across 1..3 mux chunks
        cuts = sorted(rng.sample(range(1, len(frame) + 1),
                                 min(rng.randrange(1, 4), len(frame))))
        pos = 0
        for cut in cuts + [len(frame)]:
            out += mux(c, frame[pos:cut])
            pos = cut
    # close any dangling fragments
    for c, (is_text, acc) in list(open_frag.items()):
        piece = b"end"
        frame = encode_frame(0x80, piece, rng)
        out += mux(c, frame)
    return out


def encode_frame(b0, payload, rng):
    n = len(payload)
    mask = bytes(rng.randrange(256) for _ in range(4))
    if n < 126:
        h = bytes([b0, 0x80 | n])
    elif n < 65536:
        h = struct.pack(">BBH", b0, 0xFE, n)
    else:
        h = struct.pack(">BBQ", b0, 0xFF, n)
    return h + mask + bytes(payload[i] ^ mask[i & 3] for i in range(n))


def run(stream, *args):
    r = subprocess.run([BIN, "parse", "-", *args], input=stream,
                       capture_output=True)
    return r.returncode, r.stdout, r.stderr.decode()


def main():
    rng = random.Random(2026)
    for trial in range(30):
        stream = build(rng)
        rc0, out0, err0 = run(stream)
        rc1, out1, err1 = run(stream, "--chunk-size", "1")
        rc2, out2, err2 = run(stream, "--rand-chunk", str(trial + 1), "17")
        rc3, out3, err3 = run(stream, "--chunk-size", "16384")
        same = out0 == out1 == out2 == out3 and rc0 == rc1 == rc2 == rc3
        if not same or rc0 != 0:
            print("FAIL trial", trial, "rc", rc0, rc1, rc2, rc3)
            print("stderr:", err0[:300])
            return 1
        ev = [json.loads(l) for l in out0.decode().splitlines()]
        if any(e.get("type") == "error" for e in ev):
            print("FAIL trial", trial, "unexpected errors",
                  [e for e in ev if e["type"] == "error"][:3])
            return 1
    print("FUZZ ALL PASSED (30 trials x 4 chunkings, zero errors, identical)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
