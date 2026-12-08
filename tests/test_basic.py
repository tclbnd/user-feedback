import json
from pathlib import Path
import struct
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


def packet(data, stream=4, flags=1):
    return struct.pack(">2sBBHI", b"RS", flags, 0, stream, len(data)) + data


def run(*args, data=b"", binary="respstream", env=None):
    return subprocess.run([ROOT / binary, *args], cwd=ROOT, input=data, env=env,
                          capture_output=True, timeout=30)


class Basic(unittest.TestCase):
    def parse(self, body):
        process = run("parse", "-", data=packet(body))
        self.assertEqual((process.returncode, process.stderr), (0, b""))
        lines = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertTrue(all(event["stream"] == 4 for event in lines))
        return lines

    def test_strings_and_integer(self):
        events = self.parse(b"+ready\r\n-note\r\n:-7\r\n$3\r\nabc\r\n")
        self.assertEqual([e["type"] for e in events],
                         ["simple", "text", "simple_error", "text", "integer",
                          "bulk", "text", "fin"])
        self.assertEqual([e["content"] for e in events if e["type"] == "text"],
                         ["ready", "note", "abc"])
        self.assertEqual(events[4]["value"], -7)

    def test_aggregate_members(self):
        events = self.parse(b"*2\r\n%1\r\n+k\r\n:2\r\n~1\r\n$-1\r\n")
        self.assertEqual([e["type"] for e in events],
                         ["array", "map", "simple", "text", "integer", "set", "null", "fin"])
        self.assertEqual([e["count"] for e in events if "count" in e], [2, 1, 1])

    def test_chunked_tool(self):
        text = b'a<tool_call>{"n":3}</tool_call>b'
        wire = b"$?\r\n;%d\r\n" % len(text) + text + b"\r\n;0\r\n"
        events = self.parse(wire)
        self.assertEqual([e["type"] for e in events],
                         ["streamed_bulk", "text", "tool_call", "text", "fin"])
        self.assertEqual(events[2]["params"], {"n": 3})
        self.assertEqual([events[1]["content"], events[3]["content"]], ["a", "b"])

    def test_example(self):
        result = run("parse", "examples/session.bin")
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        events = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([e["type"] for e in events],
                         ["verbatim", "text", "tool_call", "text", "fin"])
        self.assertEqual(events[1]["content"], "连接🚀 ")

    def test_bench_report(self):
        result = run("bench", "--bytes", "100")
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        report = json.loads(result.stdout)
        self.assertEqual((report["bytes"], report["events"]), (100, 3))
        self.assertGreater(report["mb_s"], 0)


if __name__ == "__main__":
    unittest.main()
