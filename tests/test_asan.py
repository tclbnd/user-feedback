import random
import unittest

from test_basic import document, packet, read


class NativeDiagnostics(unittest.TestCase):
    def compare(self, data, *options, filename="-"):
        release = read(data, *options, filename=filename)
        diagnostic = read(data, *options, filename=filename, binary="mpstream_asan")
        self.assertIn(release.returncode, (0, 1))
        self.assertEqual(diagnostic.stderr, b"")
        self.assertEqual((diagnostic.returncode, diagnostic.stdout, diagnostic.stderr),
                         (release.returncode, release.stdout, release.stderr))

    def test_sample(self):
        self.compare(None, filename="examples/session.bin")

    def test_one_byte(self):
        data = packet(document("前🚀<tool_call>{}</tool_call>尾".encode()))
        self.compare(data, "--chunk-size", "1")

    def test_capacity_and_termination(self):
        for text in (b"x" * 1024, b"x" * 1025, b"<tool_call>{"):
            self.compare(packet(document(text)))
        wire = packet(document(b"hello"))
        for stop in (1, 5, 9, 12, len(wire) - 1):
            self.compare(wire[:stop])

    def test_mixed_valid_and_invalid(self):
        rng = random.Random(451)
        valid = document("讯息🚀".encode())
        for seed in range(8):
            wire = bytearray()
            for stream in range(12):
                content = bytearray(valid)
                for _ in range(seed):
                    content[rng.randrange(len(content))] = rng.randrange(256)
                wire.extend(packet(content, stream=stream))
            self.compare(wire, "--rand-chunk", str(seed), "61")
