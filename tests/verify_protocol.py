import json
import os
import struct
import subprocess
import sys

WS = os.path.join(os.getcwd(), "wsstream")


def fnv64(data: bytes) -> str:
    h = 0xCBF29CE484222325
    for b in data:
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def ws_frame(opcode, payload, *, fin=True, mask=None, rsv=0):
    b0 = (0x80 if fin else 0) | (rsv << 4) | (opcode & 0x0F)
    mbit = 0x80 if mask is not None else 0
    n = len(payload)
    if n < 126:
        hdr = bytes([b0, mbit | n])
    elif n < 65536:
        hdr = struct.pack(">BBH", b0, mbit | 126, n)
    else:
        hdr = struct.pack(">BBQ", b0, mbit | 127, n)
    if mask is not None:
        masked = bytes(payload[i] ^ mask[i & 3] for i in range(n))
        return hdr + mask + masked
    return hdr + payload


def mux(chan, data):
    return struct.pack(">2sHH", b"WS", chan, len(data)) + data


def mux_split(chan, data, sizes):
    out, i = b"", 0
    for s in sizes:
        out += mux(chan, data[i:i + s])
        i += s
    if i < len(data):
        out += mux(chan, data[i:])
    return out


def run(stream, *args):
    r = subprocess.run([WS, "parse", "-", *args], input=stream,
                       capture_output=True)
    ev = [json.loads(l) for l in r.stdout.decode().splitlines()] if r.stdout else []
    return r.returncode, ev, r.stderr.decode()


FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("PASS", name)
    else:
        print("FAIL", name, detail)
        FAILS.append(name)


# ---------- 1. chunk-size invariance on a complex interleaved stream ----------
txt = ("你好，世界🚀" * 20).encode()
parts = [txt[:37], txt[37:100], txt[100:]]
frag = ws_frame(1, parts[0], fin=False, mask=b"\x01\x02\x03\x04")
frag += ws_frame(0, parts[1], fin=False, mask=b"\x99\x88\x77\x66")
frag += ws_frame(0, parts[2], fin=True, mask=b"\xde\xad\xbe\xef")
stream = mux_split(7, frag, [1, 2, 3, 1, 7, 5, 2, 100, 4, 1, 1])
binbody = bytes(range(256)) * 4
stream += mux(63, ws_frame(2, binbody))
f2 = ws_frame(2, b"AAAA", fin=False, mask=b"\x10\x20\x30\x40")
f2 += ws_frame(9, b"ping-data", mask=b"\x55\x66\x77\x88")
f2 += ws_frame(0, b"BBBB", fin=True, mask=b"\x40\x30\x20\x10")
stream += mux_split(3, f2, [3, 1, 2, 50, 2])
reason = "bye".encode()
stream += mux(20, ws_frame(8, struct.pack(">H", 1000) + reason,
                           mask=b"\x0a\x0b\x0c\x0d"))
stream += mux(21, ws_frame(8, b""))
stream += mux(22, ws_frame(9, b"", mask=b"\x00\x00\x00\x01"))
stream += mux(23, ws_frame(10, b"po"))
stream += mux(24, ws_frame(2, b"x" * 200, mask=b"\x01\x01\x01\x01"))
stream += mux(25, ws_frame(1, "αβγ".encode(), mask=b"\xff\xee\xdd\xcc"))

ref_rc, ref_ev, _ = run(stream)
check("baseline rc0", ref_rc == 0, str(ref_rc))
for cs in [1, 2, 3, 5, 7, 13, 64, 100, 4096]:
    rc, ev, err = run(stream, "--chunk-size", str(cs))
    check(f"chunk {cs} invariant", rc == ref_rc and ev == ref_ev, err)
for seed in [1, 2, 777]:
    rc, ev, err = run(stream, "--rand-chunk", str(seed), "11")
    check(f"rand seed {seed} invariant", rc == ref_rc and ev == ref_ev, err)


def evs_of(c):
    return [e for e in ref_ev if e.get("chan") == c]


check("fragmented text content",
      evs_of(7) == [{"chan": 7, "type": "text", "bytes": len(txt),
                     "fnv64": fnv64(txt)}], str(evs_of(7)))
check("binary 1024",
      evs_of(63) == [{"chan": 63, "type": "binary", "bytes": 1024,
                      "fnv64": fnv64(binbody)}], str(evs_of(63)))
e3 = evs_of(3)
check("interleaved control order", [e["type"] for e in e3] == ["ping", "binary"],
      str(e3))
check("binary reassembled across control",
      e3[1] == {"chan": 3, "type": "binary", "bytes": 8,
                "fnv64": fnv64(b"AAAABBBB")}, str(e3))
check("ping payload",
      e3[0] == {"chan": 3, "type": "ping", "bytes": 9,
                "fnv64": fnv64(b"ping-data")}, str(e3[0]))
check("close with reason",
      evs_of(20) == [{"chan": 20, "type": "close", "status": 1000,
                      "bytes": 3, "fnv64": fnv64(reason)}], str(evs_of(20)))
check("empty close",
      evs_of(21) == [{"chan": 21, "type": "close", "status": 0,
                      "bytes": 0, "fnv64": fnv64(b"")}], str(evs_of(21)))
check("empty ping",
      evs_of(22) == [{"chan": 22, "type": "ping", "bytes": 0,
                      "fnv64": fnv64(b"")}], str(evs_of(22)))
check("16-bit len frame", evs_of(24)[0]["bytes"] == 200
      and evs_of(24)[0]["type"] == "binary")
check("multibyte utf8",
      evs_of(25) == [{"chan": 25, "type": "text", "bytes": 6,
                      "fnv64": fnv64("αβγ".encode())}], str(evs_of(25)))


# ---------- 2. UTF-8 validation ----------
def utf8_case(name, payload, expect_bad):
    s = mux(1, ws_frame(1, payload, mask=b"\x33\x22\x11\x00"))
    rc, ev, _ = run(s, "--chunk-size", "1")
    codes = [e.get("code") for e in ev]
    if expect_bad:
        check(name, "BAD_UTF8" in codes, str(ev))
    else:
        check(name, rc == 0 and all(e["type"] == "text" for e in ev), str(ev))


utf8_case("valid ascii", b"hello", False)
utf8_case("valid 2/3/4 byte", "é中😀".encode(), False)
utf8_case("overlong 2-byte", b"\xc0\xaf", True)
utf8_case("overlong 3-byte E0", b"\xe0\x80\x80", True)
utf8_case("lone continuation", b"a\x80b", True)
utf8_case("truncated 3-byte", b"\xe4\xb8", True)
utf8_case("surrogate ED A0 80", b"\xed\xa0\x80", True)
utf8_case("surrogate ED BF BF", b"\xed\xbf\xbf", True)
utf8_case("above 10ffff F4 90", b"\xf4\x90\x80\x80", True)
utf8_case("valid max 10ffff", b"\xf4\x8f\xbf\xbf", False)
utf8_case("ff byte", b"\xff\xfe", True)
mb = "🚀🚀".encode()
for cut in range(1, len(mb)):
    s = mux(5, ws_frame(1, mb[:cut], fin=False, mask=b"\x01\x02\x03\x04"))
    s += mux(5, ws_frame(0, mb[cut:], fin=True, mask=b"\x05\x06\x07\x08"))
    rc, ev, _ = run(s, "--chunk-size", "1")
    check(f"emoji split at {cut}", rc == 0 and ev == [
        {"chan": 5, "type": "text", "bytes": len(mb), "fnv64": fnv64(mb)}], str(ev))


# ---------- 3. protocol errors + isolation ----------
def err_case(name, frame_bytes, code, chan=2, good_chan=9):
    good = mux(good_chan, ws_frame(1, b"ok", mask=b"\x01\x02\x03\x04"))
    s = mux(chan, frame_bytes) + good + mux(chan, ws_frame(1, b"later"))
    rc, ev, err = run(s, "--chunk-size", "1")
    pairs = [(e.get("chan"), e.get("code") or e.get("type")) for e in ev]
    isolated = all(e.get("chan") != chan or e.get("type") == "error" for e in ev)
    check(name, (chan, code) in pairs and (good_chan, "text") in pairs
          and isolated, str(pairs))


err_case("bad rsv", ws_frame(1, b"x", rsv=1, mask=b"\x00\x00\x00\x00"), "BAD_RSV")
err_case("bad opcode", ws_frame(0xF, b"x", mask=b"\x00\x00\x00\x00"), "BAD_OPCODE")
err_case("fragmented ping", ws_frame(9, b"x", fin=False, mask=b"\x00" * 4),
         "BAD_CONTROL")
err_case("oversized control",
         ws_frame(8, b"\x03\xe8" + b"r" * 124, mask=b"\x00" * 4), "BAD_CONTROL")
def raw_ws(b0, b1, ext=b"", mask=None, payload=b""):
    hdr = bytes([b0, b1]) + ext
    if mask is not None:
        hdr += mask
        payload = bytes(payload[i] ^ mask[i & 3] for i in range(len(payload)))
    return hdr + payload


err_case("non minimal 16",
         raw_ws(0x81, 0x7E, struct.pack(">H", 100), payload=b"a" * 100),
         "NON_MINIMAL_LEN")
err_case("non minimal 64",
         raw_ws(0x81, 0x7F, struct.pack(">Q", 100), payload=b"a" * 100),
         "NON_MINIMAL_LEN")
err_case("64 high bit",
         raw_ws(0x81, 0x7F, struct.pack(">Q", 1 << 63)),
         "NON_MINIMAL_LEN")
err_case("frame too large",
         raw_ws(0x82, 0x7F, struct.pack(">Q", 4 * 1024 * 1024 + 1)),
         "FRAME_TOO_LARGE")
err_case("unexpected cont", ws_frame(0, b"x", mask=b"\x00" * 4), "UNEXPECTED_CONT")
err_case("bad fragment",
         ws_frame(1, b"a", fin=False, mask=b"\x00" * 4)
         + ws_frame(2, b"b", mask=b"\x00" * 4), "BAD_FRAGMENT")
err_case("close len 1", ws_frame(8, b"\x03", mask=b"\x00" * 4), "BAD_CLOSE")
err_case("close bad code 1004", ws_frame(8, struct.pack(">H", 1004),
                                        mask=b"\x00" * 4), "BAD_CLOSE")
err_case("close code 5000", ws_frame(8, struct.pack(">H", 5000),
                                     mask=b"\x00" * 4), "BAD_CLOSE")
for code in [1000, 1001, 1002, 1003, 1007, 1011, 3000, 4999]:
    rc, ev, _ = run(mux(4, ws_frame(8, struct.pack(">H", code))))
    check(f"close code {code} ok", rc == 0 and ev[0]["status"] == code, str(ev))
err_case("close bad utf8",
         ws_frame(8, struct.pack(">H", 1000) + b"\xed\xa0\x80",
                  mask=b"\x00" * 4), "BAD_UTF8")


# ---------- 4. mux-level errors ----------
rc, ev, _ = run(b"XX" + b"\x00\x01\x00\x00")
check("bad magic", rc == 1
      and ev == [{"chan": -1, "type": "error", "code": "BAD_MUX"}], str(ev))
rc, ev, _ = run(b"WS" + struct.pack(">HH", 64, 0))
check("chan >= 64", rc == 1
      and ev == [{"chan": -1, "type": "error", "code": "BAD_MUX"}], str(ev))
rc, ev, _ = run(b"WS\x00\x01")
check("truncated mux hdr", rc == 1
      and ev == [{"chan": -1, "type": "error", "code": "TRUNCATED"}], str(ev))
# Declare more mux payload bytes than actually arrive; the complete inner
# frame parses first, then the outer truncation is detected at EOF.
inner = ws_frame(1, b"hello")
rc, ev, _ = run(b"WS\x00\x01" + struct.pack(">H", len(inner) + 4) + inner)
check("truncated mux payload", rc == 1
      and ev[0] == {"chan": 1, "type": "text", "bytes": 5,
                    "fnv64": fnv64(b"hello")}
      and ev[-1] == {"chan": -1, "type": "error", "code": "TRUNCATED"}, str(ev))
s = mux(1, ws_frame(1, b"good", mask=b"\x01" * 4)) + b"WS\x00\x02\x00\x10short"
rc, ev, _ = run(s)
check("mux error after good events", rc == 1
      and ev[0] == {"chan": 1, "type": "text", "bytes": 4,
                    "fnv64": fnv64(b"good")}
      and ev[-1]["code"] == "TRUNCATED", str(ev))


# ---------- 5. EOF truncated per channel, ascending order ----------
s = mux(30, b"\x81")
s += mux(10, ws_frame(1, b"part", fin=False, mask=b"\x00" * 4))
s += mux(5, ws_frame(2, b"\x01\x02", mask=b"\x00" * 4)[:-1])
s += mux(20, ws_frame(9, b"q"))
rc, ev, _ = run(s, "--chunk-size", "1")
tr = [(e["chan"], e["code"]) for e in ev if e["type"] == "error"]
check("eof truncated ascending",
      tr == [(5, "TRUNCATED"), (10, "TRUNCATED"), (30, "TRUNCATED")], str(tr))
check("eof clean channel still emits",
      any(e.get("chan") == 20 and e.get("type") == "ping" for e in ev), str(ev))
check("eof truncated rc0", rc == 0, str(rc))


# ---------- 6. 4 MiB boundary frame header is accepted, then EOF truncates ----
okframe = bytes([0x82, 0xFF]) + struct.pack(">Q", 4 * 1024 * 1024)
rc, ev, _ = run(mux(0, okframe))
check("4MiB frame header accepted",
      any(e.get("code") == "TRUNCATED" for e in ev)
      and not any(e.get("code") == "FRAME_TOO_LARGE" for e in ev), str(ev))


# ---------- 7. mask phase across mux splits ----------
body = bytes(range(120))
full = ws_frame(2, body, mask=b"\x12\x34\x56\x78")
ref_rc, ref_ev, _ = run(mux(2, full))
sizes = [1, 1, 2, 3, 5, 8, 13, 21, 34, 55]
pos, s2 = 0, b""
for sz in sizes:
    s2 += mux(2, full[pos:pos + sz])
    pos += sz
s2 += mux(2, full[pos:])
rc, ev, _ = run(s2, "--chunk-size", "1")
check("mask phase continuity", ev == ref_ev and rc == 0, str(ev))


# ---------- 8. dead channel bytes never desync the mux stream ----------
bad = ws_frame(0x3, b"zz", mask=b"\x00" * 4)  # BAD_OPCODE
good_after = ws_frame(1, b"alive", mask=b"\x09\x08\x07\x06")
s = mux(40, bad) + mux(40, ws_frame(1, b"ignored")) + mux(41, good_after)
rc, ev, _ = run(s, "--rand-chunk", "9", "7")
check("dead channel isolation", rc == 0
      and [(e.get("chan"), e.get("code") or e.get("type")) for e in ev]
      == [(40, "BAD_OPCODE"), (41, "text")], str(ev))


print()
if FAILS:
    print(f"{len(FAILS)} FAILURES:", FAILS)
    sys.exit(1)
print("ALL VERIFICATIONS PASSED")
