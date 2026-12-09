import json
import struct
import subprocess
import unittest


def fnv64(data: bytes) -> str:
    h = 0xCBF29CE484222325
    for b in data:
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def ws_frame(opcode: int, payload: bytes, *, fin: bool = True, mask: bytes = None) -> bytes:
    b0 = (0x80 if fin else 0) | (opcode & 0x0F)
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


def mux(chan: int, data: bytes) -> bytes:
    return struct.pack(">2sHH", b"WS", chan, len(data)) + data


class BasicWsStreamTests(unittest.TestCase):
    def test_single_masked_text_frame(self):
        body = b"hello world"
        stream = mux(1, ws_frame(1, body, mask=b"\x12\x34\x56\x78"))
        r = subprocess.run(["./wsstream", "parse", "-"], input=stream, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        ev = [json.loads(l) for l in r.stdout.decode().splitlines()]
        self.assertEqual(ev, [{"chan": 1, "type": "text", "bytes": len(body), "fnv64": fnv64(body)}])

    def test_single_binary_frame(self):
        body = bytes(range(32))
        stream = mux(2, ws_frame(2, body))
        r = subprocess.run(["./wsstream", "parse", "-"], input=stream, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        ev = [json.loads(l) for l in r.stdout.decode().splitlines()]
        self.assertEqual(ev, [{"chan": 2, "type": "binary", "bytes": 32, "fnv64": fnv64(body)}])


if __name__ == "__main__":
    unittest.main()
