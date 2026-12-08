import json
from pathlib import Path
import struct
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


def packet(body, *, stream=7, fin=1):
    return struct.pack(">2sBBHI", b"MP", fin, 0, stream, len(body)) + body


def document(body, headers=b"Content-Type: text/plain"):
    return b"Boundary: demo\r\n\r\n--demo\r\n" + headers + b"\r\n\r\n" + body + b"\r\n--demo--\r\n"


def read(data=None, *options, binary="mpstream", filename="-"):
    return subprocess.run([ROOT / binary, "parse", filename, *options], input=data,
                          capture_output=True, cwd=ROOT, timeout=20)


def events(result):
    return [json.loads(line) for line in result.stdout.splitlines()]


class Basic(unittest.TestCase):
    def expect(self, result, expected, status=0):
        self.assertEqual((result.returncode, result.stderr), (status, b""))
        self.assertEqual(events(result), expected)

    def test_empty_input(self):
        self.expect(read(b""), [])

    def test_text(self):
        self.expect(read(packet(document("中文🚀".encode()))),
                    [{"stream": 7, "type": "text", "content": "中文🚀"},
                     {"stream": 7, "type": "fin"}])

    def test_tool(self):
        self.expect(read(packet(document(b"<tool_call> { } </tool_call>"))),
                    [{"stream": 7, "type": "tool_call", "params_hash": "08f44b07b5901a25"},
                     {"stream": 7, "type": "fin"}])

    def test_attachment(self):
        headers = b"Content-Transfer-Encoding: base64"
        self.expect(read(packet(document(b"YQ==", headers))),
                    [{"stream": 7, "type": "attachment", "bytes": 1, "hash": "af63dc4c8601ec8c"},
                     {"stream": 7, "type": "fin"}])

    def test_example_file(self):
        result = read(filename="examples/session.bin")
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual([item["type"] for item in events(result)],
                         ["text", "tool_call", "text", "attachment", "fin"])
