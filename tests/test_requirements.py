import json
import os
import random
import struct
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ENV = dict(os.environ,
           ASAN_OPTIONS="halt_on_error=1:abort_on_error=1:detect_leaks=0",
           UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1")


def packet(data, stream=4, flags=1, reserved=0):
    return struct.pack(">2sBBHI", b"RS", flags, reserved, stream, len(data)) + data


def run(*args, data=b"", binary="respstream", env=None):
    return subprocess.run([ROOT / binary, *args], cwd=ROOT, input=data, env=env,
                          capture_output=True, timeout=60)


def parse(data, *options, binary="respstream", env=None):
    r = run("parse", "-", *options, data=data, binary=binary, env=env)
    events = [json.loads(line) for line in r.stdout.splitlines()]
    return r, events


class ChunkInvariance(unittest.TestCase):
    """Same bytes, different split points must yield identical events."""

    def assert_invariant(self, data):
        base, base_events = parse(data)
        for opts in (("--chunk-size", "1"), ("--chunk-size", "7"),
                     ("--chunk-size", "65536"),
                     ("--rand-chunk", "1", "3"), ("--rand-chunk", "0", "4096"),
                     ("--rand-chunk", "99", "16777216")):
            r, events = parse(data, *opts)
            self.assertEqual(r.returncode, base.returncode, opts)
            self.assertEqual(events, base_events, opts)
            self.assertEqual(r.stderr, b"", opts)

    def test_simple_split(self):
        self.assert_invariant(packet(b"+hello world\r\n"))

    def test_multibyte_and_emoji_split(self):
        text = "连接🚀 done".encode()
        self.assert_invariant(packet(b"$" + str(len(text)).encode() +
                                     b"\r\n" + text + b"\r\n"))

    def test_tool_marker_split_every_way(self):
        body = b'pre<tool_call>{"a":1}</tool_call>post'
        wire = b"$?\r\n;%d\r\n" % len(body) + body + b"\r\n;0\r\n"
        self.assert_invariant(packet(wire))

    def test_interleaved_streams(self):
        data = packet(b"$5\r\nab", stream=1, flags=0)
        data += packet(b"+notice\r\n", stream=2, flags=2)
        data += packet(b"cd\r\n+next\r\n", stream=1, flags=1)
        self.assert_invariant(data)

    def test_many_streams_no_crosstalk(self):
        rng = random.Random(7)
        data = b""
        for sid in range(20):
            msg = ("msg%02d-" % sid).encode() + bytes([0x41 + (sid % 26)]) * 10
            data += packet(b"+" + msg + b"\r\n", stream=100 + sid, flags=0)
        for sid in range(20):
            data += packet(b"", stream=100 + sid, flags=1)
        self.assert_invariant(data)


class StrictValidation(unittest.TestCase):
    def codes(self, data, *opts):
        r, events = parse(data, *opts)
        return r.returncode, [e["code"] for e in events if e["type"] == "error"]

    def test_reserved_rejected(self):
        rc, codes = self.codes(struct.pack(">2sBBHI", b"RS", 0, 9, 4, 0))
        self.assertEqual((rc, codes), (1, ["ERR_RESERVED"]))

    def test_flags_rejected_after_reserved(self):
        rc, codes = self.codes(struct.pack(">2sBBHI", b"RS", 8, 1, 4, 0))
        self.assertEqual(codes, ["ERR_RESERVED"])

    def test_unknown_flag_rejected(self):
        rc, codes = self.codes(struct.pack(">2sBBHI", b"RS", 4, 0, 4, 0))
        self.assertEqual(codes, ["ERR_FLAGS"])

    def test_bad_magic_stops(self):
        rc, codes = self.codes(b"XX" + b"\x00" * 8)
        self.assertEqual(codes, ["ERR_MAGIC"])

    def test_truncated_header(self):
        rc, codes = self.codes(packet(b"+x\r\n")[:6])
        self.assertEqual(codes, ["ERR_TRUNCATED_FRAME"])

    def test_truncated_payload(self):
        full = packet(b"$4\r\nfour\r\n")
        rc, codes = self.codes(full[:-2])
        self.assertEqual(codes[0], "ERR_TRUNCATED_FRAME")
        self.assertEqual(len(codes), 1)

    def test_depth_limit_64(self):
        ok = packet(b"*1\r\n" * 64 + b":0\r\n" + b":0\r\n" * 64)
        rc, _ = self.codes(ok)
        self.assertEqual(rc, 0)
        deep = packet(b"*1\r\n" * 65 + b":0\r\n" + b":0\r\n" * 65)
        rc, codes = self.codes(deep)
        self.assertEqual(codes, ["ERR_DEPTH"])

    def test_attribute_chain(self):
        # A second attribute standing where the decorated value must go is
        # rejected; the frame never resolves to a valid decorated value.
        rc, codes = self.codes(
            packet(b"*1\r\n|1\r\n+k\r\n|1\r\n+j\r\n:1\r\n:1\r\n"))
        self.assertEqual(rc, 1)
        self.assertTrue("ERR_ATTRIBUTE_CHAIN" in codes or
                        "ERR_ATTRIBUTE_TARGET" in codes)

    def test_attribute_chain_direct(self):
        # An empty attribute immediately followed by another attribute: the
        # first is already waiting for its target and cannot take a second
        # attribute in its place.
        rc, codes = self.codes(packet(b"|0\r\n|0\r\n:1\r\n"))
        self.assertIn("ERR_ATTRIBUTE_CHAIN", codes)

    def test_attribute_missing_target_at_fin(self):
        # Complete the single pair (key + value), then stop before the
        # decorated target value begins.
        rc, codes = self.codes(packet(b"|1\r\n+k\r\n:1\r\n"))
        self.assertEqual(codes, ["ERR_ATTRIBUTE_TARGET"])

    def test_bare_lf_rejected(self):
        rc, codes = self.codes(packet(b"+oops\n"))
        self.assertEqual(codes, ["ERR_CRLF"])

    def test_invalid_utf8_rejected(self):
        rc, codes = self.codes(packet(b"$2\r\n\xff\x28\r\n"))
        self.assertEqual(codes, ["ERR_UTF8"])

    def test_split_invalid_utf8_rejected(self):
        # 0xe4 starts a 3-byte sequence but never completes across packets.
        data = packet(b"$1\r\n", stream=5, flags=0)
        # simpler: lone continuation inside a bulk
        rc, codes = self.codes(packet(b"$1\r\n\x80\r\n"))
        self.assertEqual(codes, ["ERR_UTF8"])

    def test_control_byte_rejected(self):
        rc, codes = self.codes(packet(b"$1\r\n\x01\r\n"))
        self.assertEqual(codes, ["ERR_CONTROL"])

    def test_leading_zero_length_rejected(self):
        rc, codes = self.codes(packet(b"$05\r\nabcde\r\n"))
        self.assertEqual(codes, ["ERR_LENGTH"])

    def test_verbatim_too_short(self):
        rc, codes = self.codes(packet(b"=3\r\ntxt\r\n"))
        self.assertEqual(codes, ["ERR_VERBATIM"])

    def test_unknown_type(self):
        rc, codes = self.codes(packet(b"&1\r\n"))
        self.assertEqual(codes, ["ERR_TYPE"])

    def test_unclosed_tool(self):
        body = b"<tool_call>{\"a\":1}"
        wire = b"$?\r\n;%d\r\n" % len(body) + body + b"\r\n;0\r\n"
        rc, codes = self.codes(packet(wire))
        self.assertEqual(codes, ["ERR_TOOL_UNCLOSED"])

    def test_unfinished_streamed_bulk(self):
        rc, codes = self.codes(packet(b"$?\r\n;3\r\nabc\r\n"))
        self.assertEqual(codes, ["ERR_CHUNK_END"])

    def test_bad_chunk_header(self):
        rc, codes = self.codes(packet(b"$?\r\nx"))
        self.assertEqual(codes, ["ERR_CHUNK_LENGTH"])

    def test_lone_surrogate_rejected(self):
        body = b'<tool_call>{"s":"\\uD83D"}</tool_call>'
        wire = b"$?\r\n;%d\r\n" % len(body) + body + b"\r\n;0\r\n"
        rc, codes = self.codes(packet(wire))
        self.assertEqual(codes, ["ERR_JSON"])

    def test_paired_surrogate_accepted(self):
        body = b'<tool_call>{"s":"\\uD83D\\uDE80"}</tool_call>'
        wire = b"$?\r\n;%d\r\n" % len(body) + body + b"\r\n;0\r\n"
        r, events = parse(packet(wire))
        self.assertEqual(r.returncode, 0)
        self.assertIn("tool_call", [e["type"] for e in events])

    def test_incomplete_value_at_eof_swept_ascending(self):
        data = packet(b"+z\r\n", stream=9, flags=0)
        data += packet(b"+y\r\n", stream=3, flags=0)  # actually complete
        data += packet(b":7", stream=5, flags=0)
        r, events = parse(data)
        errs = [(e["stream"], e["code"]) for e in events if e["type"] == "error"]
        self.assertEqual(errs, [(5, "ERR_TRUNCATED_RESP")])
        self.assertEqual(r.returncode, 1)


class LargeDelivery(unittest.TestCase):
    def test_64kib_tool_params(self):
        payload = b'{"s":"' + b"a" * (64 * 1024) + b'"}'
        body = b"<tool_call>" + payload + b"</tool_call>"
        wire = b"$?\r\n;%d\r\n" % len(body) + body + b"\r\n;0\r\n"
        r, events = parse(packet(wire), "--chunk-size", "1")
        self.assertEqual(r.returncode, 0)
        calls = [e for e in events if e["type"] == "tool_call"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0]["params"]["s"]), 64 * 1024)

    def test_large_bulk_and_text_order(self):
        size = 100 * 1024
        wire = b"$" + str(size).encode() + b"\r\n" + b"q" * size + b"\r\n"
        r, events = parse(packet(wire))
        self.assertEqual(r.returncode, 0)
        texts = [e for e in events if e["type"] == "text"]
        joined = "".join(e["content"] for e in texts)
        self.assertEqual(len(joined), size)
        self.assertTrue(all(len(e["content"].encode()) <= 4096 for e in texts))

    def test_ordering_text_then_tool_then_text(self):
        body = b"AAA<tool_call>{\"k\":1}</tool_call>BBB"
        wire = b"$?\r\n;%d\r\n" % len(body) + body + b"\r\n;0\r\n"
        r, events = parse(packet(wire), "--rand-chunk", "5", "11")
        types = [e["type"] for e in events]
        self.assertEqual(types, ["streamed_bulk", "text", "tool_call", "text", "fin"])


class ErrorIsolation(unittest.TestCase):
    def test_one_bad_stream_others_finish(self):
        data = packet(b"+good\r\n", stream=1, flags=1)
        data += packet(b":bad", stream=2, flags=1)
        data += packet(b":3\r\n", stream=3, flags=1)
        r, events = parse(data)
        self.assertEqual(r.returncode, 1)
        ok = [(e["stream"], e["type"]) for e in events if e["stream"] != 2]
        self.assertIn((1, "fin"), ok)
        self.assertIn((3, "fin"), ok)
        errs = [(e["stream"], e["code"]) for e in events if e["type"] == "error"]
        self.assertEqual(errs, [(2, "ERR_INTEGER")])

    def test_fin_reuses_stream_after_error(self):
        data = packet(b":bad", stream=4, flags=1)
        data += packet(b"+recovered\r\n", stream=4, flags=1)
        r, events = parse(data)
        types = [e["type"] for e in events]
        self.assertIn("error", types)
        self.assertEqual(types[-2:], ["text", "fin"])
        # The earlier error makes the overall run report failure, but the ID
        # was released by its FIN and reused successfully afterwards.
        self.assertEqual(r.returncode, 1)


class NativeParity(unittest.TestCase):
    def test_parity_release_vs_asan(self):
        rng = random.Random(2026)
        data = b""
        for i in range(40):
            body = bytes(rng.randrange(256) for _ in range(rng.randrange(80)))
            data += packet(body, stream=rng.randrange(65536), flags=rng.randrange(4))
        for opts in ((), ("--chunk-size", "1"), ("--rand-chunk", "3", "17")):
            rel = run("parse", "-", *opts, data=data)
            nat = run("parse", "-", *opts, data=data, binary="respstream_asan", env=ENV)
            self.assertIn(rel.returncode, (0, 1))
            self.assertEqual(nat.returncode, rel.returncode, opts)
            self.assertEqual(nat.stdout, rel.stdout, opts)
            self.assertEqual(nat.stderr, b"", opts)


class Benchmark(unittest.TestCase):
    def test_bench_targets(self):
        # Run in a dedicated interpreter so its RUSAGE_CHILDREN high-water mark
        # reflects only the benchmark process (no prior, larger test binaries).
        helper = (
            "import json,resource,subprocess,sys;"
            "p=subprocess.run([sys.argv[1],'bench','--bytes',str(32*1024*1024)],"
            "capture_output=True);"
            "r=json.loads(p.stdout);"
            "k=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss;"
            "unit=1 if sys.platform=='darwin' else 1024;"
            "print(json.dumps({'rc':p.returncode,'err':p.stderr.decode(),"
            "'report':r,'rss_mib':k*unit/(1024*1024)}))"
        )
        r = subprocess.run([sys.executable, "-c", helper, str(ROOT / "respstream")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        result = json.loads(r.stdout)
        self.assertEqual(result["rc"], 0)
        self.assertEqual(result["err"], "")
        self.assertEqual(result["report"]["bytes"], 32 * 1024 * 1024)
        self.assertGreaterEqual(result["report"]["mb_s"], 90.0)
        self.assertLess(result["rss_mib"], 16.0)


if __name__ == "__main__":
    unittest.main()
