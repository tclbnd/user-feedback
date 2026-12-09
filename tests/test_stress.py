import json
import os
import struct
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "h2stream")


def h2_frame(ftype, flags, sid, payload):
    return struct.pack(">I", len(payload))[1:] + bytes([ftype, flags]) + struct.pack(">I", sid) + payload


def mux(conn, data):
    assert len(data) <= 65535
    return struct.pack(">2sHH", b"H2", conn, len(data)) + data


def build_mixed_stream(target=2 * 1024 * 1024):
    out = bytearray()
    sid = [1] * 64
    seq = 0
    while len(out) < target:
        c = seq % 64
        kind = seq % 12
        if kind < 6:
            body = bytes([seq & 0xFF]) * ((seq % 97) + 1)
            f = h2_frame(0, 1 if kind == 0 else 0, sid[c], body)
            sid[c] += 2
        elif kind < 8:
            # split header block across HEADERS + two CONTINUATION frames
            f = (h2_frame(1, 0, sid[c], b"h1") +
                 h2_frame(9, 0, sid[c], b"h2") +
                 h2_frame(9, 4, sid[c], b"h3"))
            sid[c] += 2
        elif kind == 8:
            f = h2_frame(4, 0, 0, b"\x00\x03\x00\x00\x00\x64")
        elif kind == 9:
            f = h2_frame(6, 0, 0, b"O" * 8)
        elif kind == 10:
            f = h2_frame(8, 0, 0, struct.pack(">I", 1))
        else:
            f = h2_frame(2, 0, sid[c], struct.pack(">I", 0) + b"\x0f")
        chunk = mux(c, f)
        if len(out) + len(chunk) > target:
            break
        out += chunk
        seq += 1
    return bytes(out)


class StressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stream = build_mixed_stream()

    def _run(self, *args):
        r = subprocess.run([BIN, "parse", "-", *args], input=self.stream,
                           capture_output=True, check=True)
        return [json.loads(line) for line in r.stdout.decode().splitlines()]

    def test_large_stream_chunk_invariance(self):
        reference = self._run()
        for size in (1, 4, 64, 777, 4096, 65536):
            events = self._run("--chunk-size", str(size))
            self.assertEqual(events, reference, size)
        for seed in (3, 99):
            events = self._run("--rand-chunk", str(seed), "513")
            self.assertEqual(events, reference, seed)
        # sanity: events from all 64 connections appear
        self.assertEqual({e["conn"] for e in reference}, set(range(64)))

    def test_rss_under_16mib_on_large_input(self):
        proc = subprocess.Popen([BIN, "parse", "-", "--chunk-size", "1",
                                 "--report-rss"],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
        _, err = proc.communicate(self.stream)
        self.assertEqual(proc.returncode, 0)
        peak_kb = int(err.decode().strip().split("=")[1])
        self.assertLess(peak_kb, 16 * 1024, "peak RSS %d KiB" % peak_kb)

    def test_bench_targets(self):
        r = subprocess.run([BIN, "bench"], capture_output=True, check=True)
        report = json.loads(r.stdout.decode())
        self.assertTrue(report["ok"])
        self.assertEqual(report["bytes"], 32 * 1024 * 1024)
        self.assertGreater(report["mib_per_sec"], 150.0)
        self.assertNotIn("error", r.stdout.decode())


if __name__ == "__main__":
    unittest.main()
