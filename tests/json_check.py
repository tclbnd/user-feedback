import json
import os
import struct
import subprocess
import sys
from pathlib import Path

_TMP = Path(__file__).resolve().parent.parent / ".tmp" / "pytmp"
_TMP.mkdir(parents=True, exist_ok=True)
os.environ["TMPDIR"] = str(_TMP)
BIN = os.environ.get("TLSREC_BIN") or str(
    Path(__file__).resolve().parent.parent /
    ("tlsrec_asan" if os.environ.get("TLSREC_ASAN") == "1" else "tlsrec"))


def frame(cid, body, flags=0):
    return struct.pack(">2sBBHH", b"TL", flags, 0, cid, len(body)) + body


def record(ctype, body, ver=0x0303):
    return struct.pack(">BHH", ctype, ver, len(body)) + body


def hs(t, b):
    return bytes([t]) + struct.pack(">I", len(b))[1:4] + b


# 覆盖所有事件种类的流
exts = struct.pack(">HH", 10, 1) + b"\x00" + struct.pack(">HH", 43, 0)
ch = hs(1, (b"\x03\x03" + bytes(32) + b"\x00"
            + struct.pack(">H", 2) + b"\x13\x01" + b"\x01\x00"
            + struct.pack(">H", len(exts)) + exts))
stream = (frame(0, record(22, ch))
          + frame(0, record(20, b"\x01"))
          + frame(0, record(21, b"\x02\x28"))
          + frame(0, record(23, b"payload"))
          + frame(0, record(21, b""))           # 错误事件
          + frame(0, record(23, b"ignored"))
          + frame(1, record(23, b"other"), flags=1)
          + frame(0, b"", flags=1))
p = _TMP / "json.bin"
p.write_bytes(stream)

bad = 0
for args in ([], ["--chunk-size", "1"], ["--rand-chunk", "321", "5"]):
    r = subprocess.run([BIN, "parse", str(p)] + args,
                       capture_output=True, text=True)
    for i, line in enumerate(r.stdout.splitlines()):
        try:
            ev = json.loads(line)
            assert isinstance(ev, dict) and "conn" in ev and "type" in ev
        except Exception as e:
            print("BAD JSON", args, i, repr(line), e)
            bad += 1
    print(r.stdout)
print("JSON DONE fails=%d" % bad)
sys.exit(1 if bad else 0)
