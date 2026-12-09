import json
import os
import struct
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "h2stream_asan" if os.path.exists(os.path.join(ROOT, "h2stream_asan")) else "h2stream")


def fnv64(data: bytes) -> int:
    h = 0xCBF29CE484222325
    for b in data:
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def h2_frame(ftype: int, flags: int, sid: int, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload))[1:] + bytes([ftype, flags]) + struct.pack(">I", sid) + payload


def mux(conn: int, data: bytes) -> bytes:
    assert len(data) <= 65535
    return struct.pack(">2sHH", b"H2", conn, len(data)) + data


def run(stream: bytes, *extra: str):
    r = subprocess.run([BIN, "parse", "-", *extra], input=stream, capture_output=True)
    events = [json.loads(line) for line in r.stdout.decode().splitlines()]
    return r.returncode, events, r.stderr.decode()


class ChunkInvarianceTests(unittest.TestCase):
    def setUp(self):
        parts = []
        # many connections, interleaved, all frame kinds, continuation chains
        for c in range(64):
            parts.append(mux(c, h2_frame(4, 0, 0, b"\x00\x01\x00\x00\x00\x02")))
        for c in range(64):
            body = ("stream-%d" % c).encode() * 3
            parts.append(mux(c, h2_frame(0, 1, 1 + 2 * c, body)))
        for c in range(0, 64, 3):
            h = h2_frame(1, 0, 3, b"aaa")           # HEADERS without END_HEADERS
            k1 = h2_frame(9, 0, 3, b"bbb")          # CONTINUATION
            k2 = h2_frame(9, 4, 3, b"ccc")          # CONTINUATION ending block
            parts.append(mux(c, h + k1 + k2))
        for c in range(1, 64, 5):
            parts.append(mux(c, h2_frame(8, 0, 0, struct.pack(">I", 100))))
            parts.append(mux(c, h2_frame(6, 0, 0, b"12345678")))
        self.stream = b"".join(parts)

    def test_all_chunk_sizes_identical(self):
        ref_rc, ref_ev, ref_err = run(self.stream)
        self.assertEqual(ref_rc, 0, ref_err)
        for size in (1, 2, 3, 5, 7, 13, 64, 100, 4095, 4096, 4097, 65535, 65536, 123457):
            rc, ev, err = run(self.stream, "--chunk-size", str(size))
            self.assertEqual(rc, 0, err)
            self.assertEqual(ev, ref_ev, "chunk=%d" % size)
        for seed in (1, 2, 77, 123456):
            rc, ev, err = run(self.stream, "--rand-chunk", str(seed), "300")
            self.assertEqual(rc, 0, err)
            self.assertEqual(ev, ref_ev, "rand seed=%d" % seed)

    def test_continuation_merged_digest(self):
        rc, ev, err = run(self.stream)
        hdrs = [e for e in ev if e["type"] == "headers"]
        merged = [e for e in hdrs if e["bytes"] == 9]
        self.assertEqual(len(merged), len(range(0, 64, 3)))
        for e in merged:
            self.assertEqual(e["fnv64"], "%016x" % fnv64(b"aaabbbccc"))
            self.assertEqual(e["end_stream"], 0)


class OuterMuxTests(unittest.TestCase):
    def test_bad_magic(self):
        bad = b"XX" + struct.pack(">HH", 0, 0)
        rc, ev, _ = run(bad)
        self.assertEqual(rc, 1)
        self.assertEqual(ev, [{"conn": -1, "type": "error", "code": "BAD_MUX"}])

    def test_conn_id_64_rejected(self):
        bad = b"H2" + struct.pack(">HH", 64, 0)
        rc, ev, _ = run(bad)
        self.assertEqual(rc, 1)
        self.assertEqual(ev[0]["code"], "BAD_MUX")

    def test_conn_63_works(self):
        rc, ev, err = run(mux(63, h2_frame(6, 0, 0, b"ABCDEFGH")), "--chunk-size", "1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(ev[0]["conn"], 63)
        self.assertEqual(ev[0]["type"], "ping")

    def test_outer_truncated_header(self):
        rc, ev, _ = run(b"H2\x00\x01")
        self.assertEqual(rc, 1)
        self.assertEqual(ev, [{"conn": -1, "type": "error", "code": "TRUNCATED"}])

    def test_outer_truncated_payload(self):
        rc, ev, _ = run(b"H2" + struct.pack(">HH", 1, 50) + b"short")
        self.assertEqual(rc, 1)
        self.assertEqual(ev, [{"conn": -1, "type": "error", "code": "TRUNCATED"}])


class HeaderBlockTests(unittest.TestCase):
    def test_header_block_spanning_mux_chunks(self):
        # HEADERS and CONTINUATION arrive in separate outer chunks,
        # with another connection interleaved between them.
        s = mux(0, h2_frame(1, 0, 1, b"aa"))
        s += mux(5, h2_frame(6, 0, 0, b"12345678"))
        s += mux(0, h2_frame(9, 0, 1, b"bb"))
        s += mux(0, h2_frame(9, 4, 1, b"cc"))
        ref_rc, ref_ev, err = run(s)
        self.assertEqual(ref_rc, 0, err)
        merged = [e for e in ref_ev if e["type"] == "headers"]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["bytes"], 6)
        self.assertEqual(merged[0]["fnv64"], "%016x" % fnv64(b"aabbcc"))
        for size in (1, 2, 7, 13):
            rc, ev, err = run(s, "--chunk-size", str(size))
            self.assertEqual(rc, 0, err)
            self.assertEqual(ev, ref_ev)

    def test_outer_header_split_byte_by_byte(self):
        s = mux(63, h2_frame(0, 1, 11, b"deep"))
        ref_rc, ref_ev, _ = run(s)
        rc, ev, err = run(s, "--chunk-size", "1")
        self.assertEqual(rc, ref_rc, err)
        self.assertEqual(ev, ref_ev)

    def test_interleaved_frame_bad_continuation(self):
        s = mux(0, h2_frame(1, 0, 1, b"x") + h2_frame(0, 0, 1, b"y"))
        rc, ev, _ = run(s)
        self.assertEqual(rc, 0)
        self.assertEqual(ev[-1], {"conn": 0, "type": "error", "code": "BAD_CONTINUATION"})

    def test_other_stream_continuation_rejected(self):
        s = mux(0, h2_frame(1, 0, 1, b"x") + h2_frame(9, 4, 2, b"y"))
        rc, ev, _ = run(s)
        self.assertEqual(ev[-1]["code"], "BAD_CONTINUATION")

    def test_orphan_continuation_rejected(self):
        s = mux(0, h2_frame(9, 4, 1, b"x"))
        rc, ev, _ = run(s)
        self.assertEqual(ev, [{"conn": 0, "type": "error", "code": "BAD_CONTINUATION"}])

    def test_unknown_frame_during_open_block_rejected(self):
        s = mux(0, h2_frame(1, 0, 1, b"x") + h2_frame(0x20, 0, 0, b""))
        rc, ev, _ = run(s)
        self.assertEqual(ev[-1]["code"], "BAD_CONTINUATION")

    def test_unknown_frame_outside_block_skipped(self):
        s = mux(0, h2_frame(0x20, 0, 0, b"zz") + h2_frame(6, 0, 0, b"12345678"))
        rc, ev, err = run(s)
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["type"], "ping")

    def test_open_block_eof_truncated(self):
        s = mux(0, h2_frame(1, 0, 1, b"x"))
        rc, ev, _ = run(s)
        self.assertEqual(ev, [{"conn": 0, "type": "error", "code": "TRUNCATED"}])


class PaddingTests(unittest.TestCase):
    def test_data_pad_too_large(self):
        # pad_len == payload length (payload of 6, pad_len claims 6)
        s = mux(0, h2_frame(0, 0x08, 1, b"\x06abcde"))
        rc, ev, _ = run(s)
        self.assertEqual(ev, [{"conn": 0, "type": "error", "code": "BAD_PADDING"}])

    def test_data_pad_stripped(self):
        # payload: pad_len=2, 5 data bytes, 2 padding bytes => length 8
        raw = h2_frame(0, 0x08, 1, b"\x02abcde" + b"\xee\xff")
        rc, ev, err = run(mux(0, raw))
        self.assertEqual(rc, 0, err)
        self.assertEqual(ev[0]["bytes"], 5)
        self.assertEqual(ev[0]["fnv64"], "%016x" % fnv64(b"abcde"))

    def test_headers_padding_overhead(self):
        # PADDED+PRIORITY, pad makes it exceed payload
        pl = b"\x10" + b"\x00" * 5 + b"x"
        s = mux(0, h2_frame(1, 0x28, 1, pl))
        rc, ev, _ = run(s)
        self.assertEqual(ev[0]["code"], "BAD_PADDING")


class ControlFrameTests(unittest.TestCase):
    def test_settings_nonzero_stream(self):
        rc, ev, _ = run(mux(0, h2_frame(4, 0, 1, b"")))
        self.assertEqual(ev[0]["code"], "BAD_CONTROL")

    def test_settings_ack_with_payload(self):
        rc, ev, _ = run(mux(0, h2_frame(4, 1, 0, b"123456")))
        self.assertEqual(ev[0]["code"], "BAD_CONTROL")

    def test_settings_bad_length(self):
        rc, ev, _ = run(mux(0, h2_frame(4, 0, 0, b"abc")))
        self.assertEqual(ev[0]["code"], "BAD_CONTROL")

    def test_ping_nonzero_stream(self):
        rc, ev, _ = run(mux(0, h2_frame(6, 0, 1, b"12345678")))
        self.assertEqual(ev[0]["code"], "BAD_CONTROL")

    def test_ping_bad_length(self):
        rc, ev, _ = run(mux(0, h2_frame(6, 0, 0, b"short")))
        self.assertEqual(ev[0]["code"], "BAD_CONTROL")

    def test_goaway_short(self):
        rc, ev, _ = run(mux(0, h2_frame(7, 0, 0, b"1234")))
        self.assertEqual(ev[0]["code"], "BAD_CONTROL")

    def test_rst_bad_length_and_zero_stream(self):
        rc, ev, _ = run(mux(0, h2_frame(3, 0, 0, b"1234")))
        self.assertEqual(ev[0]["code"], "BAD_STREAM")
        rc, ev, _ = run(mux(0, h2_frame(3, 0, 1, b"12")))
        self.assertEqual(ev[0]["code"], "BAD_CONTROL")

    def test_priority_self_dependency(self):
        pl = struct.pack(">I", 5) + b"\x10"
        rc, ev, _ = run(mux(0, h2_frame(2, 0, 5, pl)))
        self.assertEqual(ev[0]["code"], "BAD_PRIORITY")

    def test_priority_bad_length(self):
        rc, ev, _ = run(mux(0, h2_frame(2, 0, 1, b"1234")))
        self.assertEqual(ev[0]["code"], "BAD_CONTROL")

    def test_window_update_zero_increment(self):
        rc, ev, _ = run(mux(0, h2_frame(8, 0, 0, struct.pack(">I", 0))))
        self.assertEqual(ev[0]["code"], "FLOW_OVERFLOW")

    def test_window_update_bad_length(self):
        rc, ev, _ = run(mux(0, h2_frame(8, 0, 0, b"12")))
        self.assertEqual(ev[0]["code"], "BAD_CONTROL")

    def test_window_update_overflow(self):
        rc, ev, _ = run(mux(0, h2_frame(8, 0, 0, struct.pack(">I", 0x7fffffff))))
        self.assertEqual(ev[0]["code"], "FLOW_OVERFLOW")

    def test_window_update_allowed_on_stream(self):
        rc, ev, err = run(mux(0, h2_frame(8, 0, 7, struct.pack(">I", 1))))
        self.assertEqual(rc, 0, err)
        self.assertEqual(ev[0]["type"], "window_update")
        self.assertEqual(ev[0]["stream"], 7)

    def test_data_on_stream_zero(self):
        rc, ev, _ = run(mux(0, h2_frame(0, 0, 0, b"x")))
        self.assertEqual(ev[0]["code"], "BAD_STREAM")


class StreamStateTests(unittest.TestCase):
    def test_data_after_end_stream(self):
        s = mux(0, h2_frame(0, 1, 1, b"a") + h2_frame(0, 0, 1, b"b"))
        rc, ev, _ = run(s)
        self.assertEqual(ev[0]["type"], "data")
        self.assertEqual(ev[1], {"conn": 0, "type": "error", "code": "STREAM_CLOSED"})

    def test_headers_after_rst(self):
        s = mux(0, h2_frame(3, 0, 1, struct.pack(">I", 0)) + h2_frame(1, 4, 1, b"x"))
        rc, ev, _ = run(s)
        self.assertEqual(ev[0]["type"], "rst_stream")
        self.assertEqual(ev[1]["code"], "STREAM_CLOSED")

    def test_frame_too_large(self):
        s = mux(0, h2_frame(0, 0, 1, b"x" * 16385))
        rc, ev, _ = run(s)
        self.assertEqual(ev, [{"conn": 0, "type": "error", "code": "FRAME_TOO_LARGE"}])


class IsolationTests(unittest.TestCase):
    def test_bad_conn_isolated(self):
        good = mux(1, h2_frame(6, 0, 0, b"12345678"))
        bad = mux(0, h2_frame(4, 0, 1, b""))          # BAD_CONTROL on conn 0
        more_good = mux(1, h2_frame(0, 1, 1, b"ok"))
        s = good + bad + more_good
        for extra in ((), ("--chunk-size", "1"), ("--rand-chunk", "9", "17")):
            rc, ev, err = run(s, *extra)
            self.assertEqual(rc, 0, err)
            codes = [(e.get("conn"), e.get("code") or e.get("type")) for e in ev]
            self.assertIn((0, "BAD_CONTROL"), codes)
            self.assertIn((1, "ping"), codes)
            self.assertIn((1, "data"), codes)
            # conn1 events remain intact and no error on conn1
            self.assertFalse(any(e.get("conn") == 1 and e.get("type") == "error" for e in ev))

    def test_dead_conn_data_dropped_others_survive(self):
        s = (mux(2, h2_frame(0, 0, 0, b"bad")) +
             mux(2, h2_frame(0, 1, 9, b"ignored")) +
             mux(3, h2_frame(0, 1, 1, b"alive")))
        rc, ev, err = run(s, "--chunk-size", "3")
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(ev), 2)
        self.assertEqual(ev[0], {"conn": 2, "type": "error", "code": "BAD_STREAM"})
        self.assertEqual(ev[1]["conn"], 3)
        self.assertEqual(ev[1]["type"], "data")

    def test_eof_truncated_sorted_by_conn(self):
        # conn 5: complete outer chunk containing a partial inner frame payload
        inner = h2_frame(0, 0, 1, b"abcdefgh")
        s = mux(5, inner[:-2])
        # conn 2: complete frames but header block left open
        s += mux(2, h2_frame(1, 0, 1, b"x"))
        rc, ev, _ = run(s)
        errs = [(e["conn"], e["code"]) for e in ev if e["type"] == "error"]
        self.assertEqual(errs, [(2, "TRUNCATED"), (5, "TRUNCATED")])


if __name__ == "__main__":
    unittest.main()
