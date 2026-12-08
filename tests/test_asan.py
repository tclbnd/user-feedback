import os
import random
import struct
import sys
import unittest

from test_basic import packet, run

ENV = dict(os.environ,
           ASAN_OPTIONS=f"halt_on_error=1:abort_on_error=1:detect_leaks={int(sys.platform != 'darwin')}",
           UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1")


class Native(unittest.TestCase):
    def compare(self, data, *options):
        args = ("parse", "-", *options)
        release = run(*args, data=data)
        native = run(*args, data=data, binary="respstream_asan", env=ENV)
        self.assertIn(release.returncode, (0, 1))
        self.assertEqual(native.stderr, b"")
        self.assertEqual((native.returncode, native.stdout),
                         (release.returncode, release.stdout))

    def test_examples_and_fragment_sizes(self):
        value = b">2\r\n+notice\r\n$4\r\n\xf0\x9f\x9a\x80\r\n"
        sample = packet(value[:17], 65535, 2) + packet(value[17:], 65535)
        sample += packet(b"+tail\r\n", 0)
        for options in ((), ("--chunk-size", "1"), ("--rand-chunk", "0", "53")):
            self.compare(sample, *options)

    def test_size_and_count_edges(self):
        for body in (b"$513\r\n" + b"a" * 513 + b"\r\n",
                     b"$?\r\n;65536\r\n" + b"x" * 65536 + b"\r\n;0\r\n",
                     b"$18446744073709551615\r\nx",
                     b"%18446744073709551615\r\n",
                     b"*1\r\n" * 320 + b":0\r\n",
                     b"$?\r\n;5\r\nxx"):
            self.compare(packet(body))

    def test_short_and_malformed_packets(self):
        rng = random.Random(20261208)
        parts = []
        for i in range(80):
            body = bytes(rng.randrange(256) for _ in range(rng.randrange(64)))
            parts.append(packet(body, i, i % 4))
        self.compare(b"".join(parts))
        body = b"$4\r\nfour\r\n"
        sample = packet(body, 4096)
        for stop in range(len(sample)):
            self.compare(sample[:stop])
        self.compare(struct.pack(">2sBBHI", b"RS", 1, 0, 0, 0xffffffff))

    def test_json_and_text_storage(self):
        body = (b"<tool_call>{\"x\":" + b"[" * 784 + b"0" + b"]" * 784 +
                b',\"word\":\"\\uD83D\\uDE80\"}</tool_call>')
        stream = b"$?\r\n" + b"".join(b";%d\r\n" % len(body[i:i+123]) +
                                     body[i:i+123] + b"\r\n"
                                     for i in range(0, len(body), 123)) + b";0\r\n"
        self.compare(packet(stream))
        text = b"m" * 4095 + "\U0001f680".encode() + b"z"
        self.compare(packet(b"+" + text + b"\r\n"))


if __name__ == "__main__":
    unittest.main()
