import json
import struct
import subprocess
import unittest


def fnv64(data: bytes) -> str:
    h = 0xCBF29CE484222325
    for b in data:
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def h2_frame(ftype: int, flags: int, sid: int, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload))[1:] + bytes([ftype, flags]) + struct.pack(">I", sid) + payload


def mux(conn: int, data: bytes) -> bytes:
    return struct.pack(">2sHH", b"H2", conn, len(data)) + data


class BasicH2StreamTests(unittest.TestCase):
    def test_single_data_frame(self):
        body = b"hello h2"
        stream = mux(1, h2_frame(0, 1, 1, body))
        r = subprocess.run(["./h2stream", "parse", "-"], input=stream, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        ev = [json.loads(l) for l in r.stdout.decode().splitlines()]
        self.assertEqual(ev, [{"conn": 1, "stream": 1, "type": "data", "end_stream": 1, "bytes": len(body), "fnv64": fnv64(body)}])

    def test_settings_ack(self):
        stream = mux(2, h2_frame(4, 1, 0, b""))
        r = subprocess.run(["./h2stream", "parse", "-"], input=stream, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        ev = [json.loads(l) for l in r.stdout.decode().splitlines()]
        self.assertEqual(ev, [{"conn": 2, "stream": 0, "type": "settings", "bytes": 0, "fnv64": fnv64(b"")}])


if __name__ == "__main__":
    unittest.main()
