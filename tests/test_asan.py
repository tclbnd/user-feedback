from pathlib import Path
import random
import struct
import subprocess
import unittest


def frame(cid, body, flags=0, reserve=0):
    return struct.pack('>2sBBHH', b'MQ', flags, reserve, cid, len(body)) + body


class SanitizerCapture(unittest.TestCase):
    def replay(self, archive, *args):
        result = subprocess.run(['./mqttstream_asan', 'parse', '-', *args],
                                input=archive, capture_output=True, timeout=10)
        self.assertEqual(result.stderr, b'')
        self.assertIn(result.returncode, (0, 1))
        return result

    def test_catalog(self):
        capture = bytes.fromhex(Path('examples/capture.hex').read_text())
        self.assertEqual(self.replay(capture).returncode, 0)

    def test_short_capture_corpus(self):
        rng = random.Random(8117)
        archive = b''.join(frame(i, rng.randbytes((i * 11) % 97), i % 3 == 0) for i in range(64))
        self.replay(archive + frame(64, b''), '--rand-chunk', '71', '17')
        self.replay(archive + b'MQ', '--chunk-size', '1')

    def test_declared_lengths_and_utf8_boundaries(self):
        packets = [
            b'\x30\x89\x80\x04', b'\x30\x80\x80\x80\x80',
            b'\x30\x06\x00\x03\xed\xa0\x80\x00', b'\x30\x04\x00\x01a\x03',
            b'\x82\x06\x00\x01\x00\x00\x01+', b'\x10\x02\x00\x04',
        ]
        archive = b''.join(frame(cid, packet, 1) for cid, packet in enumerate(packets))
        self.assertEqual(self.replay(archive, '--chunk-size', '1').returncode, 0)
