import os
import random
import struct
import sys
import unittest

from test_basic import frame, message, run


def sized(field, data):
    size = len(data)
    length = bytearray()
    while size >= 128:
        length.append((size & 127) | 128)
        size >>= 7
    length.append(size)
    return bytes([(field << 3) | 2]) + length + data


class Native(unittest.TestCase):
    def setUp(self):
        self.env = os.environ.copy()
        leaks = 0 if sys.platform == "darwin" else 1
        self.env["ASAN_OPTIONS"] = f"halt_on_error=1:abort_on_error=1:detect_leaks={leaks}"
        self.env["UBSAN_OPTIONS"] = "halt_on_error=1:print_stacktrace=1"

    def parity(self, data, *args):
        normal = run(data, *args)
        native = run(data, *args, binary="./grpcwire_asan", env=self.env)
        self.assertIn(normal.returncode, (0, 1))
        self.assertEqual(normal.stderr, b"")
        self.assertEqual((normal.returncode, normal.stdout, b""),
                         (native.returncode, native.stdout, native.stderr))

    def test_complete_and_fragmented(self):
        left = message(sized(2, '甲<cite ref="r:4">甲</cite>'.encode()))
        right = message(sized(2, b"\xf0\x9f")) + message(sized(2, b"\x92\xa1"))
        data = frame(13, left[:6], 0) + frame(15, right) + frame(13, left[6:])
        for options in ((), ("--chunk-spec", "1"), ("--chunk-spec", "rand:12:31")):
            self.parity(data, *options)
        large = frame(3, message(sized(2, b"x" * 65536)))
        self.parity(large)
        self.parity(large, "--chunk-spec", "rand:13:97")

    def test_frame_and_field_boundaries(self):
        nested = sized(2, b"leaf")
        for _ in range(130):
            nested = sized(8, nested)
        payloads = [b"\x08" + b"\xff" * 99 + b"\x00", b"\x3a\x01\x80", nested,
                    b"\x12\xff\xff\x03", b"\x21" + b"\xff" * 7, b"\x12\x02\xc2\x85",
                    b"\x12\x03<cX", b"\x12\x02\xf4\x90", b"\x00\x00"]
        data = b"".join(frame(i, message(p)) for i, p in enumerate(payloads))
        self.parity(data)
        large_frame = struct.pack(">2sBBHI", b"GW", 1, 0, 65535, 0xffffffff)
        self.parity(data + large_frame + b"\xff" * 17, "--chunk-spec", "rand:6:31")
        for cut in (1, 5, 6, 9, 10, 13):
            self.parity(frame(0, message(b""))[:cut])

    def test_generated_binary_inputs(self):
        generator = random.Random(8372)
        packets = []
        for index in range(400):
            size = generator.randrange(70)
            body = bytes(generator.randrange(256) for _ in range(size))
            packets.append(frame(index, message(body), flags=3 if index % 3 else 1))
        data = b"".join(packets)
        self.parity(data)
        self.parity(data, "--chunk-spec", "rand:15:231")


if __name__ == "__main__":
    unittest.main()
