#!/usr/bin/env python3
"""Adversarial tests: chunk-equivalence fuzzing plus protocol violations."""
import json
import os
import random
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = Path(os.environ.get("HTTP2FRAME_BIN", str(ROOT / "http2frame")))
TMP = Path(os.environ.get("TMPDIR", str(ROOT.parent / "tmp")))


def run(args, expect_rc=0):
    r = subprocess.run([str(BIN)] + args, capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == expect_rc, (
        f"rc={r.returncode} want={expect_rc} args={args} "
        f"out={r.stdout} err={r.stderr}")
    assert "Sanitizer" not in r.stderr, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def write_tmp(name, data, binary=False):
    p = TMP / name
    if binary:
        p.write_bytes(data)
    else:
        p.write_text(data, encoding="ascii")
    return p


PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"


def frame(t, flags, sid, payload=b""):
    return (len(payload).to_bytes(3, "big") + bytes([t, flags])
            + (sid & 0x7FFFFFFF).to_bytes(4, "big") + payload)


def test_chunk_equivalence_fuzz():
    """Many legal streams must decode identically at every chunk size."""
    rng = random.Random(274)
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        for case in range(12):
            lines = ["SETTINGS 1 1024", "SETTINGS 4 65535",
                     "SETTINGS 5 16384", "SETTINGS 1 768"]
            nstreams = 30 + case * 5
            sid = 1
            for i in range(nstreams):
                frag = rng.choice([0, 0, 8, 13, 25])
                hdr = (f":method={'POST' if i % 2 else 'GET'};"
                       f":scheme=https;:path=/p/{i % 7}/{i};"
                       f"x-a=value-{i % 11};x-b=tag-{i % 1000}")
                lines.append(f"HEADERS {sid} 0 {frag} {hdr}")
                pad = rng.choice([0, 0, 1, 3])
                lines.append(f"DATA {sid} 0 {pad} payload{i}")
                if i % 4 == 0:
                    lines.append(f"WINDOW_UPDATE {sid} 4096")
                lines.append(f"DATA {sid} 1 0 tail{i}")
                if i % 6 == 0:
                    lines.append("PING 0 abcdefgh")
                sid += 2
            lines.append("GOAWAY " + str(sid - 2) + " 0")
            sc = td / f"c{case}.txt"
            hb = td / f"c{case}.bin"
            sc.write_text("\n".join(lines) + "\n")
            enc = run(["encode", str(sc), str(hb)])
            assert enc["frames"] > nstreams
            full = run(["parse", str(hb), "full"])
            for size in [1, 2, 3, 5, 7, 11, 13, 19, 37, 64, 100,
                         128, 1000]:
                got = run(["parse", str(hb), str(size)])
                assert got == full, (case, size, got, full)
            for spec in ["1,2,5", "3,7,13", "1,1,1,37", "13,37,64"]:
                got = run(["parse", str(hb), spec])
                assert got == full, (case, spec, got, full)
    print("test_chunk_equivalence_fuzz: OK")


def test_truncation_rejected():
    """Any prefix cut of a legal stream must be rejected, never misparsed."""
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        sc = write_tmp("t.txt",
                       "SETTINGS 1 512\n"
                       "HEADERS 1 0 7 :method=GET;:path=/x;k=v\n"
                       "DATA 1 1 0 abc\n", )
        sc = td / "t.txt"
        hb = td / "t.bin"
        sc.write_text("SETTINGS 1 512\n"
                      "HEADERS 1 0 7 :method=GET;:path=/x;k=v\n"
                      "DATA 1 1 0 abc\n")
        run(["encode", str(sc), str(hb)])
        data = hb.read_bytes()
        # Enumerate frame boundaries; only cuts strictly inside a frame
        # (header or payload) are truncations. A cut landing on a frame
        # boundary remains a legal, shorter stream.
        boundaries = {24}
        p = 24
        while p + 9 <= len(data):
            ln = int.from_bytes(data[p:p + 3], "big")
            p += 9 + ln
            boundaries.add(p)
        for cut in range(25, len(data)):
            if cut in boundaries:
                continue
            p = td / f"cut_{cut}.bin"
            p.write_bytes(data[:cut])
            r = subprocess.run([str(BIN), "parse", str(p), "full"],
                               capture_output=True, text=True)
            assert r.returncode == 1, (cut, r.stdout)
            err = json.loads(r.stdout.strip())
            assert err["error"] in (
                "PROTOCOL_ERROR", "COMPRESSION_ERROR",
                "FLOW_CONTROL_ERROR", "FRAME_SIZE_ERROR", "STREAM_CLOSED")
        # And the same truncations must be caught when fed one byte at a
        # time, proving the incremental state machine has no bypass.
        for cut in range(25, len(data)):
            if cut in boundaries:
                continue
            p = td / f"cutb_{cut}.bin"
            p.write_bytes(data[:cut])
            r = subprocess.run([str(BIN), "parse", str(p), "1"],
                               capture_output=True, text=True)
            assert r.returncode == 1, ("bytewise", cut, r.stdout)
    print("test_truncation_rejected: OK")


def test_bad_preface():
    p = write_tmp("bp.bin", b"XX" + PREFACE[2:] +
                  frame(0x4, 0, 0), binary=True)
    run(["parse", str(p), "1"], expect_rc=1)
    print("test_bad_preface: OK")


def test_continuation_interleave():
    """A non-CONTINUATION frame inside an open header block must be refused."""
    # Build a fragmented legal header block first.
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        sc = td / "ci.txt"
        sc.write_text(
            "SETTINGS 1 4096\n"
            "HEADERS 1 0 6 :method=GET;:scheme=https;:path=/abc;"
            "x-long=0123456789abcdef0123456789\n"
            "DATA 1 1 0 z\n")
        good = td / "ci.bin"
        run(["encode", str(sc), str(good)])
        raw = bytearray(good.read_bytes())
        # Locate the first CONTINUATION frame header (type 0x09).
        pos = 24
        cont_pos = None
        while pos + 9 <= len(raw):
            ln = int.from_bytes(raw[pos:pos + 3], "big")
            t = raw[pos + 3]
            if t == 0x09:
                cont_pos = pos
                break
            pos += 9 + ln
        assert cont_pos is not None
        # Splice a DATA frame for another stream right before CONTINUATION.
        evil = frame(0x0, 0x1, 3, b"x")
        tampered = bytes(raw[:cont_pos]) + evil + bytes(raw[cont_pos:])
        p = td / "evil.bin"
        p.write_bytes(tampered)
        for spec in ["full", "1", "13", "1,3,7"]:
            out = run(["parse", str(p), spec], expect_rc=1)
            assert out["error"] == "PROTOCOL_ERROR", (spec, out)
        # A CONTINUATION with a mismatched stream id is also illegal.
        bad = bytearray(raw)
        bad[cont_pos + 4 + 4] = 5  # rewrite stream id low byte to 5
        p2 = td / "evil2.bin"
        p2.write_bytes(bytes(bad))
        out = run(["parse", str(p2), "3"], expect_rc=1)
        assert out["error"] == "PROTOCOL_ERROR", out
    print("test_continuation_interleave: OK")


def test_stream_state_violations():
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        # Two HEADERS on the same stream -> STREAM_CLOSED/PROTOCOL.
        sc = td / "ss.txt"
        sc.write_text(
            "SETTINGS 1 256\n"
            "HEADERS 1 1 0 :method=GET;:path=/a\n"
            "HEADERS 1 1 0 :method=GET;:path=/b\n")
        hb = td / "ss.bin"
        run(["encode", str(sc), str(hb)])
        out = run(["parse", str(hb), "1"], expect_rc=1)
        assert out["error"] in ("STREAM_CLOSED", "PROTOCOL_ERROR"), out

        # Non-increasing / even client stream ids.
        sc2 = td / "ss2.txt"
        sc2.write_text("HEADERS 4 1 0 :method=GET;:path=/a\n")
        hb2 = td / "ss2.bin"
        run(["encode", str(sc2), str(hb2)])
        out = run(["parse", str(hb2), "full"], expect_rc=1)
        assert out["error"] == "PROTOCOL_ERROR", out

        sc3 = td / "ss3.txt"
        sc3.write_text(
            "HEADERS 3 1 0 :method=GET;:path=/a\n"
            "HEADERS 1 1 0 :method=GET;:path=/b\n")
        hb3 = td / "ss3.bin"
        run(["encode", str(sc3), str(hb3)])
        out = run(["parse", str(hb3), "5"], expect_rc=1)
        assert out["error"] == "PROTOCOL_ERROR", out

        # DATA after END_STREAM -> STREAM_CLOSED.
        sc4 = td / "ss4.txt"
        sc4.write_text(
            "HEADERS 1 0 0 :method=GET;:path=/a\n"
            "DATA 1 1 0 abc\n"
            "DATA 1 0 0 d\n")
        hb4 = td / "ss4.bin"
        run(["encode", str(sc4), str(hb4)])
        out = run(["parse", str(hb4), "7"], expect_rc=1)
        assert out["error"] == "STREAM_CLOSED", out
    print("test_stream_state_violations: OK")


def test_hpack_errors():
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        sc = td / "h.txt"
        hb = td / "h.bin"
        sc.write_text("SETTINGS 1 256\n"
                      "HEADERS 1 1 0 :method=GET;:path=/a;k=v\n")
        run(["encode", str(sc), str(hb)])
        good = hb.read_bytes()

        # Walk frames to capture the wire prefix through SETTINGS.
        pos = 24
        prefix = good[:24]
        while pos < len(good):
            ln = int.from_bytes(good[pos:pos + 3], "big")
            t = good[pos + 3]
            prefix += good[pos:pos + 9 + ln]
            pos += 9 + ln
            if t == 0x4:
                break

        def hpack_stream(block):
            return prefix + frame(0x1, 0x5, 1, block)  # END_HEADERS|ES

        # 1) Out-of-range indexed header (integer 200 -> 0xFF 0x49).
        p = td / "h1.bin"
        p.write_bytes(hpack_stream(bytes([0x80 | 127, 200 - 127])))
        out = run(["parse", str(p), "1"], expect_rc=1)
        assert out["error"] == "COMPRESSION_ERROR", out

        # 2) Huffman-flagged string (H=1): literal incremental, new name,
        #    plain 1-byte name, then an H=1 value string of length 1.
        block = bytes([0x40, 0x01, ord("n"), 0x81, ord("z")])
        p2 = td / "h2.bin"
        p2.write_bytes(hpack_stream(block))
        out = run(["parse", str(p2), "full"], expect_rc=1)
        assert out["error"] == "COMPRESSION_ERROR", out

        # 3) Truncated header block payload -> COMPRESSION_ERROR.
        hpos = 24
        while good[hpos + 3] != 0x1:
            hln = int.from_bytes(good[hpos:hpos + 3], "big")
            hpos += 9 + hln
        hln = int.from_bytes(good[hpos:hpos + 3], "big")
        new_len = hln - 2
        head = bytearray(good[:hpos + 9])
        head[hpos:hpos + 3] = new_len.to_bytes(3, "big")
        head += good[hpos + 9:hpos + 9 + new_len]
        p3 = td / "h3.bin"
        p3.write_bytes(bytes(head))
        out = run(["parse", str(p3), "13"], expect_rc=1)
        assert out["error"] == "COMPRESSION_ERROR", out

        # 4) Illegal 0001xxxx representation.
        p4 = td / "h4.bin"
        p4.write_bytes(hpack_stream(bytes([0x10])))
        out = run(["parse", str(p4), "full"], expect_rc=1)
        assert out["error"] == "COMPRESSION_ERROR", out

        # 5) Size update beyond SETTINGS_HEADER_TABLE_SIZE (256). Encode
        #    257 in a 5-bit prefix: prefix=31, remainder 226 = 98 + 128,
        #    i.e. continuation byte 226 then terminator 1.
        block5 = bytes([0x20 | 31, 128 | 98, 1])
        assert block5 == bytes([0x3F, 0xE2, 0x01])
        p5 = td / "h5.bin"
        p5.write_bytes(hpack_stream(block5))
        out = run(["parse", str(p5), "1"], expect_rc=1)
        assert out["error"] == "COMPRESSION_ERROR", out

        # 5b) A size update exactly at the 256 ceiling is accepted.
        #     256 -> prefix 31, remainder 225 = 97 + 128 -> [31, 225, 1].
        block5b = bytes([0x20 | 31, 128 | 97, 1])
        p5b = td / "h5b.bin"
        p5b.write_bytes(hpack_stream(block5b))
        run(["parse", str(p5b), "1"])

        # 6) Size update appearing after a header representation.
        block6 = bytes([0x82, 0x20 | 10])
        p6 = td / "h6.bin"
        p6.write_bytes(hpack_stream(block6))
        out = run(["parse", str(p6), "7"], expect_rc=1)
        assert out["error"] == "COMPRESSION_ERROR", out

        # 7) Integer overflow: continuation bytes whose total shift reaches
        #    64 bits (10 continuation bytes after a saturated 7-bit prefix).
        block7 = (bytes([0x80 | 127]) + bytes([0x80] * 9)
                  + bytes([0x80 | 1]) + bytes([0x01]))
        p7 = td / "h7.bin"
        p7.write_bytes(hpack_stream(block7))
        out = run(["parse", str(p7), "1"], expect_rc=1)
        assert out["error"] == "COMPRESSION_ERROR", out
    print("test_hpack_errors: OK")


def test_flow_control():
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        # DATA exceeding the 65535 connection window. Raise MAX_FRAME_SIZE
        # first so the frame is size-legal and only flow control rejects it.
        big = b"x" * 70000
        sc = td / "fc.txt"
        sc.write_text("SETTINGS 5 16777215\n"
                      "HEADERS 1 0 0 :method=GET;:path=/a\n")
        hb = td / "fc.bin"
        run(["encode", str(sc), str(hb)])
        wire = hb.read_bytes() + frame(0x0, 0x0, 1, big)
        p = td / "fc1.bin"
        p.write_bytes(wire)
        out = run(["parse", str(p), "37"], expect_rc=1)
        assert out["error"] == "FLOW_CONTROL_ERROR", out

        # Zero window update -> PROTOCOL_ERROR.
        wu0 = PREFACE + frame(0x8, 0, 0, (0).to_bytes(4, "big"))
        p2 = td / "fc2.bin"
        p2.write_bytes(wu0)
        out = run(["parse", str(p2), "1"], expect_rc=1)
        assert out["error"] == "PROTOCOL_ERROR", out

        # Reserved R bit set with a zero increment -> PROTOCOL_ERROR
        # (the R bit is ignored, leaving increment == 0).
        wu_rbit = PREFACE + frame(0x8, 0, 0, (0x80000000).to_bytes(4, "big"))
        p3 = td / "fc3.bin"
        p3.write_bytes(wu_rbit)
        out = run(["parse", str(p3), "full"], expect_rc=1)
        assert out["error"] == "PROTOCOL_ERROR", out

        # A maximum 31-bit increment on a fresh connection is legal once.
        wu_max = PREFACE + frame(
            0x8, 0, 0, (0x7FFFFFFF).to_bytes(4, "big"))
        p3b = td / "fc3b.bin"
        p3b.write_bytes(wu_max)
        run(["parse", str(p3b), "1"])

        # Window update on a never-opened stream -> PROTOCOL_ERROR.
        wu_idle = PREFACE + frame(0x8, 0, 7, (100).to_bytes(4, "big"))
        p4 = td / "fc4.bin"
        p4.write_bytes(wu_idle)
        out = run(["parse", str(p4), "5"], expect_rc=1)
        assert out["error"] == "PROTOCOL_ERROR", out

        # Accumulated overflow: fill the window up to the int64 ceiling.
        sc5 = td / "fc5.txt"
        sc5.write_text("HEADERS 1 0 0 :method=GET;:path=/a\n")
        hb5 = td / "fc5.bin"
        run(["encode", str(sc5), str(hb5)])
        wire5 = hb5.read_bytes()
        wire5 += frame(0x8, 0, 0, (0x7FFFFFFF).to_bytes(4, "big"))
        wire5 += frame(0x8, 0, 0, (0x7FFFFFFF).to_bytes(4, "big"))
        p5 = td / "fc5w.bin"
        p5.write_bytes(wire5)
        out = run(["parse", str(p5), "11"], expect_rc=1)
        assert out["error"] == "FLOW_CONTROL_ERROR", out

        # Legal window accounting: DATA under window then refill then DATA.
        sc6 = td / "fc6.txt"
        sc6.write_text(
            "HEADERS 1 0 0 :method=GET;:path=/a\n"
            "DATA 1 0 0 " + "a" * 1000 + "\n"
            "WINDOW_UPDATE 0 1000\n"
            "WINDOW_UPDATE 1 1000\n"
            "DATA 1 1 0 " + "b" * 1000 + "\n")
        hb6 = td / "fc6.bin"
        run(["encode", str(sc6), str(hb6)])
        r = run(["parse", str(hb6), "1"])
        assert r["data_bytes"] == 2000, r
        # Connection: 65535 - 2000 DATA + 1000 connection WU (the other WU
        # targets the stream, not the connection) == 64535.
        assert r["conn_window"] == 64535, r
    print("test_flow_control: OK")


def test_frame_shape_errors():
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        cases = [
            # PING wrong length
            (frame(0x6, 0, 0, b"1234"), "FRAME_SIZE_ERROR"),
            # PING on a stream
            (frame(0x6, 0, 1, b"12345678"), "PROTOCOL_ERROR"),
            # SETTINGS on stream
            (frame(0x4, 0, 1, b"012345"), "PROTOCOL_ERROR"),
            # SETTINGS malformed payload
            (frame(0x4, 0, 0, b"012"), "FRAME_SIZE_ERROR"),
            # WINDOW_UPDATE bad length
            (frame(0x8, 0, 0, b"012"), "FRAME_SIZE_ERROR"),
            # RST on stream 0
            (frame(0x3, 0, 0, (0).to_bytes(4, "big")), "PROTOCOL_ERROR"),
            # RST bad length
            (frame(0x3, 0, 1, b"01"), "FRAME_SIZE_ERROR"),
            # HEADERS on stream 0
            (frame(0x1, 0x4, 0, b"\x82"), "PROTOCOL_ERROR"),
            # DATA on stream 0
            (frame(0x0, 0, 0, b"abc"), "PROTOCOL_ERROR"),
            # GOAWAY too short
            (frame(0x7, 0, 0, b"0123"), "FRAME_SIZE_ERROR"),
            # Padding overrun in DATA
            (frame(0x0, 0x8, 1, bytes([200]) + b"abc"), "PROTOCOL_ERROR"),
            # Frame over default MAX_FRAME_SIZE (16384)
            (frame(0x0, 0, 1, b"q" * 16385), "FRAME_SIZE_ERROR"),
        ]
        for i, (body, want) in enumerate(cases):
            p = td / f"shape_{i}.bin"
            p.write_bytes(PREFACE + body)
            for spec in ("full", "1", "13"):
                out = run(["parse", str(p), spec], expect_rc=1)
                assert out["error"] == want, (i, spec, out, want)
    print("test_frame_shape_errors: OK")


def test_invalid_args():
    r = subprocess.run([str(BIN)], capture_output=True, text=True)
    assert r.returncode == 2
    r = subprocess.run([str(BIN), "parse", "/no/such/file", "full"],
                       capture_output=True, text=True)
    assert r.returncode == 1
    r = subprocess.run([str(BIN), "parse", "/no/such/file", "0,3"],
                       capture_output=True, text=True)
    assert r.returncode == 2
    print("test_invalid_args: OK")


def test_dynamic_table_eviction_consistency():
    """A tiny dynamic table forces heavy FIFO eviction; every chunk size and
    the whole-buffer parse must still agree exactly."""
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        lines = ["SETTINGS 1 128"]  # small table -> frequent evictions
        sid = 1
        for i in range(120):
            hdr = (f":method=GET;:scheme=https;:path=/ev/{i};"
                   f"x-evict=entry-number-{i:05d}")
            lines.append(f"HEADERS {sid} 0 0 {hdr}")
            lines.append(f"DATA {sid} 1 0 d{i}")
            sid += 2
        sc = td / "ev.txt"
        hb = td / "ev.bin"
        sc.write_text("\n".join(lines) + "\n")
        enc = run(["encode", str(sc), str(hb)])
        assert enc["frames"] >= 240
        full = run(["parse", str(hb), "full"])
        assert full["dyn_table_size"] <= 128, full
        for spec in ["1", "2", "7", "13", "37", "1,2,3,5,8"]:
            got = run(["parse", str(hb), spec])
            assert got == full, (spec, got, full)
        assert full["streams"] == 120
    print("test_dynamic_table_eviction_consistency: OK")


def test_capacity_shrink_sync():
    """Shrinking SETTINGS_HEADER_TABLE_SIZE must synchronize the decoder
    dynamic table and keep all chunk parses identical."""
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        lines = ["SETTINGS 1 2048"]
        sid = 1
        for i in range(60):
            lines.append(
                f"HEADERS {sid} 0 0 :method=GET;:path=/c/{i};"
                f"x-shrink=value-{i:04d}")
            lines.append(f"DATA {sid} 1 0 z{i}")
            sid += 2
            if i == 20:
                lines.append("SETTINGS 1 256")   # sharp shrink
            if i == 40:
                lines.append("SETTINGS 1 1024")  # grow again
        sc = td / "sh.txt"
        hb = td / "sh.bin"
        sc.write_text("\n".join(lines) + "\n")
        run(["encode", str(sc), str(hb)])
        full = run(["parse", str(hb), "full"])
        for spec in ["full", "1", "13", "37", "3,11,29"]:
            got = run(["parse", str(hb), spec])
            assert got == full, (spec, got, full)
        assert full["dyn_table_size"] <= 1024
    print("test_capacity_shrink_sync: OK")


def test_padded_and_priority_frames():
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        # Padded DATA plus a PADDED HEADERS via raw frame construction.
        sc = td / "pp.txt"
        hb = td / "pp.bin"
        sc.write_text("SETTINGS 1 512\n"
                      "HEADERS 1 0 0 :method=GET;:path=/p\n")
        run(["encode", str(sc), str(hb)])
        base = hb.read_bytes()
        # PADDED DATA: pad length 3, two app bytes, three zero pad bytes.
        padded_data = frame(0x0, 0x8, 1,
                            bytes([3]) + b"ab" + bytes(3))
        wire = base + padded_data
        p = td / "pp1.bin"
        p.write_bytes(wire)
        full = run(["parse", str(p), "full"])
        assert full["data_bytes"] == 2, full
        for spec in ["1", "5", "13", "1,4,9"]:
            assert run(["parse", str(p), spec]) == full
        # PRIORITY frame on the live stream is accepted.
        pri = frame(0x2, 0, 1,
                    (0).to_bytes(4, "big") + bytes([16]))
        p2 = td / "pp2.bin"
        p2.write_bytes(base + pri)
        run(["parse", str(p2), "1"])
    print("test_padded_and_priority_frames: OK")


def test_large_single_byte_perf():
    """A long stream fed strictly one byte at a time must stay linear and
    match the whole-buffer result (guards against O(n^2) buffering)."""
    import time
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        lines = ["SETTINGS 1 4096", "SETTINGS 5 16384"]
        sid = 1
        for i in range(3000):
            lines.append(
                f"HEADERS {sid} 0 0 :method=GET;:scheme=https;"
                f":path=/big/{i};x-id=id-{i:06d}")
            lines.append(f"DATA {sid} 1 0 payload-{i}")
            sid += 2
        sc = td / "big.txt"
        hb = td / "big.bin"
        sc.write_text("\n".join(lines) + "\n")
        run(["encode", str(sc), str(hb)])
        full = run(["parse", str(hb), "full"])
        t0 = time.time()
        one = run(["parse", str(hb), "1"])
        elapsed = time.time() - t0
        assert one == full, (one, full)
        assert full["streams"] == 3000
        assert elapsed < 10.0, elapsed  # generous CI ceiling
    print("test_large_single_byte_perf: OK")


def test_rst_and_unknown_frames():
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        sc = td / "r.txt"
        hb = td / "r.bin"
        sc.write_text("SETTINGS 1 256\n"
                      "HEADERS 1 0 0 :method=GET;:path=/a\n")
        run(["encode", str(sc), str(hb)])
        base = hb.read_bytes()

        # RST_STREAM closes the stream; a following DATA is STREAM_CLOSED.
        rst = frame(0x3, 0, 1, (8).to_bytes(4, "big"))
        data = frame(0x0, 0x1, 1, b"x")
        p = td / "r1.bin"
        p.write_bytes(base + rst + data)
        out = run(["parse", str(p), "1"], expect_rc=1)
        assert out["error"] == "STREAM_CLOSED", out

        # A WINDOW_UPDATE on an RST-closed stream is also rejected.
        wu = frame(0x8, 0, 1, (100).to_bytes(4, "big"))
        p2 = td / "r2.bin"
        p2.write_bytes(base + rst + wu)
        out = run(["parse", str(p2), "13"], expect_rc=1)
        assert out["error"] == "STREAM_CLOSED", out

        # Unknown frame types (e.g. 0x1f) are tolerated and counted.
        unk = frame(0x1F, 0, 0, b"opaque-bytes")
        p3 = td / "r3.bin"
        p3.write_bytes(base + unk)
        r = run(["parse", str(p3), "3"])
        assert r["frames"] >= 3, r
        for spec in ["1", "full", "7,19"]:
            assert run(["parse", str(p3), spec]) == r
        # RST_STREAM on an idle (never opened) stream -> PROTOCOL_ERROR.
        rst_idle = frame(0x3, 0, 9, (0).to_bytes(4, "big"))
        p5 = td / "r5.bin"
        p5.write_bytes(PREFACE + rst_idle)
        out = run(["parse", str(p5), "1"], expect_rc=1)
        assert out["error"] == "PROTOCOL_ERROR", out
    print("test_rst_and_unknown_frames: OK")


def test_malformed_settings_rejected():
    with tempfile.TemporaryDirectory(dir=TMP) as td:
        td = Path(td)
        # INITIAL_WINDOW_SIZE above 2^31-1 -> FLOW_CONTROL_ERROR.
        bad_iws = (4).to_bytes(2, "big") + (0x80000000).to_bytes(4, "big")
        p = td / "s1.bin"
        p.write_bytes(PREFACE + frame(0x4, 0, 0, bad_iws))
        out = run(["parse", str(p), "1"], expect_rc=1)
        assert out["error"] == "FLOW_CONTROL_ERROR", out

        # MAX_FRAME_SIZE out of the legal 16384..16777215 window.
        low_mfs = (5).to_bytes(2, "big") + (1024).to_bytes(4, "big")
        p2 = td / "s2.bin"
        p2.write_bytes(PREFACE + frame(0x4, 0, 0, low_mfs))
        out = run(["parse", str(p2), "full"], expect_rc=1)
        assert out["error"] == "FRAME_SIZE_ERROR", out

        high_mfs = (5).to_bytes(2, "big") + (16777216).to_bytes(4, "big")
        p3 = td / "s3.bin"
        p3.write_bytes(PREFACE + frame(0x4, 0, 0, high_mfs))
        out = run(["parse", str(p3), "5"], expect_rc=1)
        assert out["error"] == "FRAME_SIZE_ERROR", out

        # SETTINGS ACK must carry an empty payload.
        p4 = td / "s4.bin"
        p4.write_bytes(PREFACE + frame(0x4, 0x1, 0, b"012345"))
        out = run(["parse", str(p4), "1"], expect_rc=1)
        assert out["error"] == "FRAME_SIZE_ERROR", out
    print("test_malformed_settings_rejected: OK")


if __name__ == "__main__":
    test_chunk_equivalence_fuzz()
    test_truncation_rejected()
    test_bad_preface()
    test_continuation_interleave()
    test_stream_state_violations()
    test_hpack_errors()
    test_flow_control()
    test_frame_shape_errors()
    test_invalid_args()
    test_dynamic_table_eviction_consistency()
    test_capacity_shrink_sync()
    test_padded_and_priority_frames()
    test_large_single_byte_perf()
    test_rst_and_unknown_frames()
    test_malformed_settings_rejected()
    print("test_fuzz: ALL OK")
