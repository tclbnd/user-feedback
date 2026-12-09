import json
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

START = "cbf29ce484222325"


def frame(stream, body=b"", flags=1):
    return struct.pack(">2sBBHI", b"GW", flags, 0, stream, len(body)) + body


def message(body):
    return struct.pack(">I", len(body)) + body


def run(data=None, *args, binary="./grpcwire", env=None):
    return subprocess.run([binary, *args], input=data, capture_output=True,
                          timeout=12, env=env)


class Basic(unittest.TestCase):
    def events(self, data):
        result = run(data)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_empty(self):
        self.assertEqual(self.events(b""), [])

    def test_text_digest(self):
        row, = self.events(frame(7, message(b"\x12\x05hello")))
        self.assertEqual(row, {"type": "stream", "stream": 7, "messages": 1,
                               "values": 0, "text_bytes": 5, "cites": 0,
                               "text_hash": "a430d84680aabd0b", "cite_hash": START,
                               "value_hash": START})

    def test_citation(self):
        text = b'A<cite ref="book:3">Z</cite>'
        row, = self.events(frame(9, message(b"\x12" + bytes([len(text)]) + text)))
        self.assertEqual((row["cites"], row["text_bytes"], row["text_hash"]),
                         (1, 2, "09086c07b5a0fb42"))

    def test_numbers(self):
        data = frame(5, message(b"\x08\xac\x02\x18\x01\x2d\x03\x02\x01\x00"))
        row, = self.events(data)
        self.assertEqual((row["values"], row["text_bytes"], row["value_hash"]),
                         (3, 0, "718514deb7ce5236"))

    def test_file_and_stats(self):
        data = frame(4, message(b"")) + frame(4)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "sample"
            path.write_bytes(data)
            result = run(None, "--stats", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        stats = json.loads(result.stderr)
        self.assertEqual([row["messages"] for row in rows], [1, 0])
        self.assertEqual((stats["input_bytes"], stats["frames"], stats["streams"]),
                         (len(data), 2, 2))


if __name__ == "__main__":
    unittest.main()
