import json
import struct
import subprocess
import unittest


def h2_frame(ftype: int, flags: int, sid: int, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload))[1:] + bytes([ftype, flags]) + struct.pack(">I", sid) + payload


def mux(conn: int, data: bytes) -> bytes:
    return struct.pack(">2sHH", b"H2", conn, len(data)) + data


class AsanH2StreamTests(unittest.TestCase):
    def test_high_conn_63_byte_split(self):
        stream = mux(63, h2_frame(0, 1, 3, b"payload63"))
        r = subprocess.run(["./h2stream_asan", "parse", "-", "--chunk-size", "1"], input=stream, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        ev = [json.loads(l) for l in r.stdout.decode().splitlines()]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["conn"], 63)


if __name__ == "__main__":
    unittest.main()
