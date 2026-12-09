import json
import os
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

# 部分沙箱环境系统临时目录不可写, 仅在回退目录可写且默认目录不可写时切换
_FALLBACK_TMP = (Path(__file__).resolve().parent.parent / ".tmp" / "pytmp")
try:
    _probe = Path(tempfile.gettempdir()) / ".tlsrec_probe"
    _probe.write_bytes(b"")
    _probe.unlink()
except OSError:
    _FALLBACK_TMP.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(_FALLBACK_TMP)
    tempfile.tempdir = str(_FALLBACK_TMP)

BIN = Path("./tlsrec").resolve()


def frame(cid, body, flags=0):
    return struct.pack(">2sBBHH", b"TL", flags, 0, cid, len(body)) + body


def record(ctype, body, ver=0x0303):
    return struct.pack(">BHH", ctype, ver, len(body)) + body


class TestBasic(unittest.TestCase):
    def test_single_conn_appdata_and_ccs(self):
        data = (
            frame(1, record(20, b"\x01") + record(23, b"hello tls"), flags=1)
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.bin"
            p.write_bytes(data)
            r = subprocess.run([str(BIN), "parse", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            evs = [json.loads(l) for l in r.stdout.strip().splitlines()]
            self.assertEqual([e["type"] for e in evs], ["ccs", "app_data", "fin"])
            self.assertEqual(evs[1]["bytes"], 9)


if __name__ == "__main__":
    unittest.main()
