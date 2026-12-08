import os
import random
import sys
import unittest

from inputs import delta, frame, packet, parse


class DiagnosticTests(unittest.TestCase):
    def compare(self, sample, *args):
        env = os.environ.copy()
        leaks = int(sys.platform != "darwin")
        env["ASAN_OPTIONS"] = f"halt_on_error=1:abort_on_error=1:detect_leaks={leaks}"
        env["UBSAN_OPTIONS"] = "halt_on_error=1:print_stacktrace=1"
        release = parse(sample, *args)
        native = parse(sample, *args, binary="./ndmcp_asan", env=env)
        self.assertIn(release.returncode, (0, 1))
        self.assertEqual(release.stderr, b"")
        self.assertEqual((native.returncode, native.stderr, native.stdout),
                         (release.returncode, b"", release.stdout))

    def test_interleaved_stream(self):
        sample = packet(1, delta("运行")) + packet(65535, delta("other")) + packet(1, fin=True)
        self.compare(sample + packet(65535, fin=True))

    def test_read_cuts(self):
        first = delta('A<artifact kind="doc" id="a">你🚀')
        next_delta = delta('\\</artifact></artifact>B')
        sample = packet(4, first[:18]) + packet(4, first[18:] + next_delta, True)
        for spec in ("1", "2", "rand:42:7", "rand:0:25", "65536"):
            with self.subTest(spec=spec):
                self.compare(sample, "--chunk-spec", spec)

    def test_malformed_and_capacity(self):
        bodies = [
            b'{"type":"rpc","params": "\\uD800"}',
            b'{"type":"rpc","params":' + b'[' * 180 + b']' * 180 + b'}',
            b'{"type":"delta","text":"\xf0\x8f"}',
            b'{"type":"rpc","params":"\x00"}',
            b'{"type":"rpc","params":"\xff\\\"x"}',
        ]
        cases = [frame(body) for body in bodies]
        cases += [
            delta("x" * 70000),
            b"X: " + b"a" * 8195,
            b"Content-Length: 18446744073709551616\r\n\r\n",
            delta('<artifact id="a" kind="' + "x" * 600),
        ]
        sample = b"".join(packet(i + 1, row, True) for i, row in enumerate(cases))
        self.compare(sample)

    def test_bounded_random_inputs(self):
        rng = random.Random(23)
        packets = []
        valid = delta('前缀<artifact id="tmp" kind="txt">🚀</artifact>结束')
        for i in range(320):
            payload = bytearray(valid)
            for _ in range(rng.randrange(1, 5)):
                payload[rng.randrange(len(payload))] = rng.randrange(256)
            at = rng.randrange(len(payload))
            packets.append(packet(i, payload[:at]) + packet(i, payload[at:], True))
        self.compare(b"".join(packets))
