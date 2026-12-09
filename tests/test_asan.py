import json
import struct
import subprocess
import unittest


def ws_frame(opcode: int, payload: bytes, *, fin: bool = True, mask: bytes = None) -> bytes:
    b0 = (0x80 if fin else 0) | (opcode & 0x0F)
    mbit = 0x80 if mask is not None else 0
    hdr = bytes([b0, mbit | len(payload)])
    if mask is not None:
        return hdr + mask + bytes(payload[i] ^ mask[i & 3] for i in range(len(payload)))
    return hdr + payload


def mux(chan: int, data: bytes) -> bytes:
    return struct.pack(">2sHH", b"WS", chan, len(data)) + data


class AsanWsStreamTests(unittest.TestCase):
    def test_high_channel_and_byte_split(self):
        data = mux(63, ws_frame(1, "你好🚀".encode("utf-8"), mask=b"\xaa\xbb\xcc\xdd"))
        r = subprocess.run(["./wsstream_asan", "parse", "-", "--chunk-size", "1"], input=data, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        ev = [json.loads(l) for l in r.stdout.decode().splitlines()]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["chan"], 63)
        self.assertEqual(ev[0]["type"], "text")


if __name__ == "__main__":
    unittest.main()
