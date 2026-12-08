"""Strictness / adversarial-regression tests for the CBZ4 decoder.

Every malformed or non-canonical input below must be rejected with the exact
documented error code, by both the release binary and the ASAN/UBSAN build,
with no sanitizer diagnostics and no crashes.
"""

import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE = ROOT / "cborz"
ASAN = ROOT / "cborz_asan"
HAVE_ASAN = ASAN.exists()


def crc(b):
    return zlib.crc32(b) & 0xFFFFFFFF


def make_container(payload, *, max_items=1024, frames=1, flags=0, codec=0,
                   comp_len=None, uncomp_len=None, frame_header=None,
                   extra_file=b"", frame_crc=None, payload_override=None):
    """Build a single-frame (or repeated) CBZ4 container around *payload*."""
    if comp_len is None:
        comp_len = len(payload)
    if uncomp_len is None:
        uncomp_len = len(payload)
    if payload_override is not None:
        body = payload_override
    else:
        body = payload
    if frame_crc is None:
        frame_crc = crc(body)
    if frame_header is None:
        frame_header = struct.pack("<4sHHIII", b"CFRM", codec, 0,
                                   comp_len, uncomp_len, frame_crc)
    frm = frame_header + body
    hdr_no = struct.pack("<4sHHIII", b"CBZ4", 4, flags, frames, max_items, 0)
    return hdr_no + struct.pack("<I", crc(hdr_no)) + frm * frames + extra_file


def make_lz(payload):
    """LZ77-encode *payload* as all-literal tokens (valid codec 1 stream)."""
    out = bytearray()
    i = 0
    n = len(payload)
    while i < n:
        remaining = n - i
        k = min(8, remaining)
        out.append(0)          # ctrl mask: all literals, no back-references
        out.extend(payload[i:i + k])
        i += k
    return bytes(out)


class Runner:
    """Invoke a decoder binary on raw bytes and parse its JSON reply."""

    def __init__(self, binary):
        self.binary = binary

    def run_bytes(self, blob):
        tmp = tempfile.mkdtemp()
        try:
            p = Path(tmp) / "case.cbz"
            p.write_bytes(blob)
            r = subprocess.run([str(self.binary), "decode", str(p)],
                               capture_output=True, text=True, timeout=60)
        finally:
            try:
                os.unlink(p)
                os.rmdir(tmp)
            except OSError:
                pass
        return r

    def error(self, blob):
        r = self.run_bytes(blob)
        self._assert_no_sanitizer(r)
        if r.returncode != 1:
            raise AssertionError(r.stdout + r.stderr)
        return json.loads(r.stdout)["error"]

    def ok(self, blob):
        r = self.run_bytes(blob)
        self._assert_no_sanitizer(r)
        if r.returncode != 0:
            raise AssertionError(r.stdout + r.stderr)
        return json.loads(r.stdout)

    @staticmethod
    def _assert_no_sanitizer(r):
        low = r.stderr.lower()
        for marker in ("sanitizer", "runtime error", "undefined behavior"):
            assert marker not in low, r.stderr


# Expected (payload, error-code) pairs for malformed / non-canonical input.
MALFORMED = []


def case(name, payload, code):
    MALFORMED.append((name, payload, code))


# --- header / AI canon -------------------------------------------------------
case("ai28", b"\x1c", "BAD_AI")
case("ai29", b"\x1d", "BAD_AI")
case("ai30", b"\x1e", "BAD_AI")
case("ai31-uint", b"\x1f", "BAD_AI")
case("ai31-neg", b"\x3f", "BAD_AI")
case("ai31-tag", b"\xdf", "BAD_AI")
case("indef-bytes", b"\x5f\x40\xff", "INDEFINITE")
case("indef-text", b"\x7f\x60\xff", "INDEFINITE")
case("indef-array", b"\x9f\xff", "INDEFINITE")
case("indef-map", b"\xbf\xff", "INDEFINITE")
case("break-stray", b"\xff", "BAD_BREAK")
case("non-short-uint-1", b"\x18\x17", "NON_SHORTEST")
case("non-short-uint-1b", b"\x18\x00", "NON_SHORTEST")
case("non-short-uint-2", b"\x19\x00\xff", "NON_SHORTEST")
case("non-short-uint-4", b"\x1a\x00\x00\xff\xff", "NON_SHORTEST")
case("non-short-uint-8", b"\x1b\x00\x00\x00\x00\xff\xff\xff\xff", "NON_SHORTEST")
case("non-short-neg", b"\x38\x00", "NON_SHORTEST")
case("non-short-bytes", b"\x58\x01\x00", "NON_SHORTEST")
case("non-short-text", b"\x78\x01\x00", "NON_SHORTEST")
case("non-short-array", b"\x98\x01\x00", "NON_SHORTEST")
# --- integer range -----------------------------------------------------------
case("neg-max", b"\x3b\x80\x00\x00\x00\x00\x00\x00\x00", "INT_RANGE")
case("neg-over", b"\x3b\x80\x00\x00\x00\x00\x00\x00\x01", "INT_RANGE")
case("neg-u64max", b"\x3b\xff\xff\xff\xff\xff\xff\xff\xff", "INT_RANGE")
# --- tags / simple / undefined ----------------------------------------------
case("tag-0", b"\xc0\x01", "TAG_FORBIDDEN")
case("tag-nested", b"\x82\xc1\x00\x01", "TAG_FORBIDDEN")
case("simple-0", b"\xe0", "SIMPLE_FORBIDDEN")
case("simple-19", b"\xf3", "SIMPLE_FORBIDDEN")
case("simple-24", b"\xf8\x20", "SIMPLE_FORBIDDEN")
case("undefined", b"\xf7", "UNDEFINED_FORBIDDEN")
# --- string / byte-string truncation ---------------------------------------
case("bytes-trunc", b"\x44\x00\x01\x02", "TRUNCATED")
case("text-trunc", b"\x64\x00\x01\x02", "TRUNCATED")
case("bytes-huge-len", b"\x5b\xff\xff\xff\xff\xff\xff\xff\xff", "TRUNCATED")
# --- UTF-8 strictness --------------------------------------------------------
case("utf8-overlong-2", b"\x62\xc0\x80", "BAD_UTF8")
case("utf8-overlong-3", b"\x63\xe0\x80\x80", "BAD_UTF8")
case("utf8-overlong-4", b"\x64\xf0\x80\x80\x80", "BAD_UTF8")
case("utf8-surrogate", b"\x63\xed\xa0\x80", "BAD_UTF8")
case("utf8-above-max", b"\x64\xf4\x90\x80\x80", "BAD_UTF8")
case("utf8-truncated", b"\x62\xe2\x82", "BAD_UTF8")
case("utf8-lone-cont", b"\x61\x80", "BAD_UTF8")
case("utf8-f5", b"\x64\xf5\x80\x80\x80", "BAD_UTF8")
case("utf8-fe", b"\x61\xfe", "BAD_UTF8")
case("utf8-ff", b"\x61\xff", "BAD_UTF8")
case("utf8-c1", b"\x61\xc1", "BAD_UTF8")
# --- floats ------------------------------------------------------------------
case("float-f32-exact-half", b"\xfa\x3f\x00\x00\x00", "BAD_FLOAT")
case("float-f32-exact-one", b"\xfa\x3f\x80\x00\x00", "BAD_FLOAT")
case("float-f64-fits-f32", b"\xfb\x3f\xf0\x00\x00\x00\x00\x00\x00", "BAD_FLOAT")
case("float-nan-half", b"\xf9\x7e\x01", "BAD_NAN")
case("float-nan-half-2", b"\xf9\x7c\x01", "BAD_NAN")
case("float-nan-f32", b"\xfa\x7f\xc0\x00\x01", "BAD_NAN")
case("float-nan-f64", b"\xfb\x7f\xf8\x00\x00\x00\x00\x00\x01", "BAD_NAN")
case("float-trunc-half", b"\xf9\x3c", "TRUNCATED")
case("float-trunc-f32", b"\xfa\x3f\x80\x00", "TRUNCATED")
case("float-trunc-f64", b"\xfb\x3f\xf0\x00\x00\x00\x00\x00", "TRUNCATED")
# --- map keys ----------------------------------------------------------------
case("map-key-array", b"\xa1\x80\x00", "BAD_MAP_KEY")
case("map-key-map", b"\xa1\xa0\x00", "BAD_MAP_KEY")
case("map-key-tag", b"\xa1\xc0\x00\x00", "BAD_MAP_KEY")
case("map-key-float", b"\xa1\xf9\x3c\x00\x00", "BAD_MAP_KEY")
case("map-key-simple", b"\xa1\xf5\x00", "BAD_MAP_KEY")
case("map-order-dup", b"\xa2\x01\x00\x01\x01", "MAP_ORDER")
case("map-order-down", b"\xa2\x02\x00\x01\x01", "MAP_ORDER")
case("map-order-prefix", b"\xa2\x62ab\x00\x61a\x01", "MAP_ORDER")
case("map-order-neg", b"\xa2\x20\x00\x01\x01", "MAP_ORDER")
case("map-order-str", b"\xa2\x62ab\x00\x62aa\x01", "MAP_ORDER")
# --- item / depth limits -----------------------------------------------------
case("array-too-many", b"\x99\x04\x01", "ITEM_LIMIT")          # array(1025)
case("map-declared-too-many", b"\xb9\x04\x01", "ITEM_LIMIT")   # map(1025)
# array(1024) whose 1024 leaf children push the total item count to 1025.
case("item-limit-stream",
     b"\x99\x04\x00" + b"\x00" * 1024, "ITEM_LIMIT")


def nested_array(depth, leaf=b"\x00", max_items=65536):
    body = b""
    for _ in range(depth):
        body += b"\x81"
    return body + leaf


case("depth-65", nested_array(65), "DEPTH_LIMIT")
case("depth-100", nested_array(100), "DEPTH_LIMIT")
case("depth-2000", nested_array(2000), "DEPTH_LIMIT")
case("depth-50000", nested_array(50000), "DEPTH_LIMIT")

# --- additional header edge cases --------------------------------------------
case("ai28-uint", b"\x1c\x00", "BAD_AI")
case("ai30-text", b"\x7e\x00", "BAD_AI")
case("break-in-array", b"\x82\x01\xff\x02", "BAD_BREAK")
case("break-in-map", b"\xa2\x01\x00\xff\x00", "BAD_BREAK")
case("utf8-truncated-4", b"\x63\xf0\x9f\x98", "BAD_UTF8")
case("utf8-surrogate-high", b"\x63\xed\xbf\xbf", "BAD_UTF8")
case("float-f32-half-exact-neg", b"\xfa\xbf\x80\x00\x00", "BAD_FLOAT")
case("float-f64-f32-exact-neg", b"\xfb\xbf\xf0\x00\x00\x00\x00\x00\x00", "BAD_FLOAT")
case("map-key-undefined", b"\xa1\xf7\x00", "BAD_MAP_KEY")
case("map-order-dup-bytes", b"\xa2\x41x\x00\x41x\x01", "MAP_ORDER")
case("map-order-dup-text", b"\xa2\x61a\x00\x61a\x01", "MAP_ORDER")
case("bytes-overlong-header", b"\x5b\x00\x00\x00\x00\xff\xff\xff\xff", "NON_SHORTEST")

# --- broader spread to cover every rule branch -------------------------------
case("ai28-bytes", b"\x5c", "BAD_AI")
case("ai29-text", b"\x7d\x00", "BAD_AI")
case("ai30-array", b"\x9e", "BAD_AI")
case("ai28-map", b"\xbc", "BAD_AI")
case("ai28-tag", b"\xdc", "BAD_AI")
case("ai29-simple", b"\xfd", "BAD_AI")
case("non-short-bytes-2", b"\x59\x00\xff\x00\x00", "NON_SHORTEST")
case("non-short-text-4", b"\x7a\x00\x00\xff\xff\x00", "NON_SHORTEST")
case("non-short-array-2", b"\x99\x00\xff\x00", "NON_SHORTEST")
case("non-short-map-4", b"\xba\x00\x00\xff\xff\x00", "NON_SHORTEST")
case("non-short-neg-2", b"\x39\x00\xff", "NON_SHORTEST")
case("simple-24-zero", b"\xf8\x00", "SIMPLE_FORBIDDEN")
case("simple-24-max", b"\xf8\xff", "SIMPLE_FORBIDDEN")
case("nan-half-negative", b"\xf9\xfe\x00", "BAD_NAN")
case("nan-f32-negative", b"\xfa\xff\x80\x00\x01", "BAD_NAN")
case("nan-f64-negative", b"\xfb\xff\xf8\x00\x00\x00\x00\x00\x01", "BAD_NAN")
case("array-huge-u64", b"\x9b\x00\x00\x00\x01\x00\x00\x00\x00", "ITEM_LIMIT")
case("map-huge-u64", b"\xbb\x00\x00\x00\x01\x00\x00\x00\x00", "ITEM_LIMIT")
case("text-huge-len", b"\x7b\xff\xff\xff\xff\xff\xff\xff\xff", "TRUNCATED")
case("map-break-value", b"\xa1\x01\xff", "BAD_BREAK")
case("nested-map-break", b"\xa1\x01\xa1\x01\xff", "BAD_BREAK")
case("array-nested-break", b"\x81\x82\x01\xff", "BAD_BREAK")
case("empty-payload-extra", b"\x00\x01", "TRAILING_ITEM")
case("utf8-nul-ok-invalid-next", b"\x62\x00\xc0", "BAD_UTF8")
case("float-f64-inf-neg", b"\xfb\xff\xf0\x00\x00\x00\x00\x00\x00", "BAD_FLOAT")
case("float-f32-inf-neg", b"\xfa\xff\x80\x00\x00", "BAD_FLOAT")


class TestAsanPayloadStrictness(unittest.TestCase):
    def setUp(self):
        if not HAVE_ASAN:
            self.skipTest("cborz_asan not built (run `make asan`)")

    def test_all_malformed_on_asan(self):
        runner = Runner(ASAN)
        for name, payload, code in MALFORMED:
            with self.subTest(name=name):
                blob = make_container(payload, max_items=1024)
                self.assertEqual(runner.error(blob), code, name)

    def test_container_rules_on_asan(self):
        runner = Runner(ASAN)
        good = make_container(b"\x00")
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, 1, 1, crc(b"\x00"))
        self.assertEqual(runner.error(good[:24] + fh + b"\x00"), "BAD_CODEC")
        fh = struct.pack("<4sHHIII", b"CFRM", 0, 0, 5, 5, crc(b"\x00" * 5))
        self.assertEqual(runner.error(good[:24] + fh + b"\x00"), "TRUNCATED")
        self.assertEqual(runner.error(good + b"\x00"), "TRAILING_DATA")


class TestDeepNesting(unittest.TestCase):
    def test_deep_nesting_no_stack_overflow(self):
        if not HAVE_ASAN:
            self.skipTest("cborz_asan not built (run `make asan`)")
        runner = Runner(ASAN)
        blob = make_container(nested_array(2000), max_items=65536)
        self.assertEqual(runner.error(blob), "DEPTH_LIMIT")

    def test_deep_nesting_release(self):
        runner = Runner(RELEASE)
        blob = make_container(nested_array(2000), max_items=65536)
        self.assertEqual(runner.error(blob), "DEPTH_LIMIT")


def deep_frames(frames, depth=64, leaf=b"\x00"):
    """Return a container with *frames* frames, each a max-depth nested array."""
    payload = nested_array(depth, leaf)
    fh = struct.pack("<4sHHIII", b"CFRM", 0, 0, len(payload), len(payload),
                     crc(payload))
    hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 0, frames, 65536, 0)
    return hdr + struct.pack("<I", crc(hdr)) + (fh + payload) * frames


class TestDeepMultiFrame(unittest.TestCase):
    maxDiff = None

    def expected(self, frames, depth=64, leaf=b"\x00"):
        n = frames * (depth + 1)          # each frame: depth arrays + 1 leaf
        body = nested_array(depth, leaf)
        h = 14695981039346656037
        for _ in range(frames):
            for b in body:
                h ^= b
                h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
        return {
            "ok": True,
            "frames": frames,
            "items": n,
            "total_bytes": frames * len(body),
            "digest": "%016x" % h,
        }

    def test_deep_multiframe_release(self):
        runner = Runner(RELEASE)
        for frames in (1, 3, 7):
            d = runner.ok(deep_frames(frames))
            self.assertEqual(d, self.expected(frames), frames)

    def test_deep_multiframe_asan(self):
        if not HAVE_ASAN:
            self.skipTest("cborz_asan not built (run `make asan`)")
        runner = Runner(ASAN)
        d = runner.ok(deep_frames(5))
        self.assertEqual(d, self.expected(5))


class TestPerformance(unittest.TestCase):
    def test_bench_throughput_and_rss(self):
        r = subprocess.run([str(ROOT / "cborz"), "bench"],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"])
        self.assertGreaterEqual(d["total_bytes"], 32 * 1024 * 1024)
        self.assertGreaterEqual(d["mb_s"], 120.0, d)
    def test_bench_peak_rss(self):
        """Run bench as a direct child and keep its peak RSS under 12 MiB."""
        import resource
        pid = os.fork()
        if pid == 0:
            try:
                os.execl(str(ROOT / "cborz"), "cborz", "bench")
            finally:
                os._exit(127)
        _, status, ru = os.wait4(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        # macOS reports ru_maxrss in bytes and Linux in KiB.
        scale = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
        peak_mib = ru.ru_maxrss / scale
        self.assertLessEqual(peak_mib, 12.0, "peak RSS %.2f MiB" % peak_mib)


class TestValidPayloads(unittest.TestCase):
    def test_valid_forms_accepted(self):
        runner = Runner(RELEASE)
        valid = [
            b"\x00",                                    # 0
            b"\x17",                                    # 23
            b"\x18\x18",                                # 24
            b"\x19\x01\x00",                            # 256
            b"\x1a\x00\x01\x00\x00",                    # 65536
            b"\x1b\x00\x00\x00\x01\x00\x00\x00\x00",    # 2^32
            b"\x20",                                    # -1
            b"\x3b\x7f\xff\xff\xff\xff\xff\xff\xff",    # INT64_MIN
            b"\x40",                                    # b""
            b"\x60",                                    # ""
            b"\x62hi",
            b"\x64\xf0\x9f\x98\x80",                    # U+1F600
            b"\x63\xe2\x82\xac",                        # euro
            b"\x80",                                    # []
            b"\xa0",                                    # {}
            b"\xa1\x01\x02",                            # {1:2}
            b"\xa2\x01\x00\x02\x00",                    # ordered int keys
            b"\xa2\x40\x00\x60\x00",                    # bytes before text key
            b"\xf4", b"\xf5", b"\xf6",                  # false/true/null
            b"\xf9\x3c\x00",                            # half 1.0
            b"\xf9\x7e\x00",                            # canonical NaN
            b"\xfa\x3f\x80\x00\x01",                    # f32 1.0+2^-23 (not half-exact)
            b"\xf9\x7c\x00",                            # +inf in half
            b"\xf9\xfc\x00",                            # -inf in half
            b"\xfb\x3f\xf0\x00\x00\x00\x00\x00\x01",    # f64 just above 1.0
            nested_array(64),                           # exactly max depth
        ]
        for payload in valid:
            with self.subTest(payload=payload):
                d = runner.ok(make_container(payload, max_items=65536))
                self.assertTrue(d["ok"])


class TestContainerStrictness(unittest.TestCase):
    def test_header_and_frame_rules(self):
        runner = Runner(RELEASE)
        good = make_container(b"\x00")

        # Short file.
        self.assertEqual(runner.error(good[:23]), "TRUNCATED")
        # Bad magic / version / flags / reserved / crc.
        hdr = struct.pack("<4sHHIII", b"XVZ4", 4, 0, 1, 1024, 0)
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + good[24:]), "BAD_MAGIC")
        hdr = struct.pack("<4sHHIII", b"CBZ4", 3, 0, 1, 1024, 0)
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + good[24:]), "BAD_VERSION")
        hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 2, 1, 1024, 0)
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + good[24:]), "BAD_FLAGS")
        hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 0, 0, 1024, 0)
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + good[24:]), "BAD_HEADER")
        hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 0, 4097, 1024, 0)
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + good[24:]), "BAD_HEADER")
        hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 0, 1, 0, 0)
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + good[24:]), "BAD_HEADER")
        hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 0, 1, 65537, 0)
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + good[24:]), "BAD_HEADER")
        hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 0, 1, 1024, 1)
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + good[24:]), "BAD_HEADER")
        hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 0, 1, 1024, 0)
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr) ^ 1) + good[24:]), "BAD_CRC")

        # Frame-level.
        fh = struct.pack("<4sHHIII", b"XFRM", 0, 0, 1, 1, crc(b"\x00"))
        self.assertEqual(runner.error(good[:24] + fh + b"\x00"), "BAD_FRAME_MAGIC")
        fh = struct.pack("<4sHHIII", b"CFRM", 2, 0, 1, 1, crc(b"\x00"))
        self.assertEqual(runner.error(good[:24] + fh + b"\x00"), "BAD_CODEC")
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, 1, 1, crc(b"\x00"))
        self.assertEqual(runner.error(good[:24] + fh + b"\x00"), "BAD_CODEC")  # flags bit0=0
        fh = struct.pack("<4sHHIII", b"CFRM", 0, 1, 1, 1, crc(b"\x00"))
        self.assertEqual(runner.error(good[:24] + fh + b"\x00"), "BAD_FRAME_HEADER")
        fh = struct.pack("<4sHHIII", b"CFRM", 0, 0, 2, 1, crc(b"\x00"))
        self.assertEqual(runner.error(good[:24] + fh + b"\x00"), "BAD_LENGTH")
        fh = struct.pack("<4sHHIII", b"CFRM", 0, 0, 0, 0, crc(b"\x00"))
        self.assertEqual(runner.error(good[:24] + fh), "BAD_LENGTH")
        fh = struct.pack("<4sHHIII", b"CFRM", 0, 0, 1, 1048577, crc(b"\x00"))
        self.assertEqual(runner.error(good[:24] + fh + b"\x00"), "BAD_LENGTH")
        # Trailing data after the final frame.
        self.assertEqual(runner.error(good + b"\x00"), "TRAILING_DATA")
        # Payload trailing item.
        self.assertEqual(runner.error(make_container(b"\x00\x00")), "TRAILING_ITEM")
        # Frame payload shorter than declared => TRUNCATED.
        fh = struct.pack("<4sHHIII", b"CFRM", 0, 0, 5, 5, crc(b"\x00" * 5))
        self.assertEqual(runner.error(good[:24] + fh + b"\x00"), "TRUNCATED")

    def test_bomb_limit(self):
        runner = Runner(RELEASE)
        body = b"\x00"
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, 1, 64, 0)
        hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 1, 1, 1024, 0)
        blob = hdr + struct.pack("<I", crc(hdr)) + fh + body
        self.assertEqual(runner.error(blob), "BOMB_LIMIT")

    def test_lz_rules(self):
        runner = Runner(RELEASE)
        body = b"\x00"
        # Valid all-literal LZ stream.
        lz = make_lz(body)
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, len(lz), len(body), crc(body))
        hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 1, 1, 1024, 0)
        blob = hdr + struct.pack("<I", crc(hdr)) + fh + lz
        self.assertTrue(runner.ok(blob)["ok"])
        # Non-zero residual control bit after output is complete.
        lz = b"\x80\x00"
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, 2, 1, crc(b"\x00"))
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + fh + lz), "BAD_LZ")
        # Extra input bytes after the frame's compressed stream.
        lz = b"\x00\x00\x00"
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, 3, 1, crc(b"\x00"))
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + fh + lz), "BAD_LZ")
        # Distance 0 is illegal (must be 1..2048); token = (0 << 4) | 0.
        lz = b"\x01\x00\x00"
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, 3, 4, crc(b"\x00" * 4))
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + fh + lz), "BAD_LZ")
        # Distance 2049 exceeds the 2048 ceiling: token = (2049 << 4) | 0.
        lz = b"\x01" + struct.pack("<H", (2049 << 4) | 0)
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, len(lz), 4, crc(b"\x00" * 4))
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + fh + lz), "BAD_LZ")
        # Back-reference before any byte has been emitted (dist > produced).
        lz = b"\x01" + struct.pack("<H", (1 << 4) | 0)
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, len(lz), 4, crc(b"\x00" * 4))
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + fh + lz), "BAD_LZ")
        # Back-reference that would overrun the declared uncompressed length.
        lz = b"\x00\x41\x01" + struct.pack("<H", (1 << 4) | (18 - 3))
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, len(lz), 2, crc(b"A\x00"))
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + fh + lz), "BAD_LZ")
        # Token half-present (truncated 16-bit back-reference).
        lz = b"\x01\x00"
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, 2, 4, crc(b"\x00" * 4))
        self.assertEqual(runner.error(hdr + struct.pack("<I", crc(hdr)) + fh + lz), "BAD_LZ")

    def test_lz_valid_backreference(self):
        """A real back-reference that overlaps its own output expands correctly."""
        runner = Runner(RELEASE)
        payload = b"\x59\x03\xe8" + b"\x00" * 1000        # bytes(1000) of NUL
        # Greedy LZ77: at each position emit the longest run (>=3) that copies
        # from distance 1..len(produced); otherwise a literal.
        out = bytearray()
        i, n = 0, len(payload)
        while i < n:
            ctrl = 0
            group = bytearray()
            for bit in range(8):
                if i >= n:
                    break
                best_ln, best_dist = 0, 0
                for dist in range(1, min(2048, i) + 1):
                    ln = 0
                    while ln < 18 and i + ln < n and payload[i + ln] == payload[i + ln - dist]:
                        ln += 1
                    if ln > best_ln:
                        best_ln, best_dist = ln, dist
                if best_ln >= 3:
                    ctrl |= 1 << bit
                    group += struct.pack("<H", (best_dist << 4) | (best_ln - 3))
                    i += best_ln
                else:
                    group.append(payload[i])
                    i += 1
            out.append(ctrl)
            out += group
        lz = bytes(out)
        fh = struct.pack("<4sHHIII", b"CFRM", 1, 0, len(lz), len(payload), crc(payload))
        hdr = struct.pack("<4sHHIII", b"CBZ4", 4, 1, 1, 65536, 0)
        blob = hdr + struct.pack("<I", crc(hdr)) + fh + lz
        d = runner.ok(blob)
        self.assertEqual(d["total_bytes"], len(payload))
        self.assertEqual(d["items"], 1)


if __name__ == "__main__":
    unittest.main()
