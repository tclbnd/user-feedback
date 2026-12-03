"""Basic unit tests for wsframe."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from wsframe import (
    SchemaError,
    WebSocketFrameDecoder,
    WebSocketProtocolError,
    decode_chunks,
    decode_single_frame,
    decode_stream,
    evaluate_case,
    is_valid_close_code,
    validate_close_payload,
)

ROOT = Path(__file__).resolve().parent.parent


class BasicWsframeTest(unittest.TestCase):
    def test_basic_masked_text_and_close(self):
        case = json.loads((ROOT / "fixtures/basic_frames.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["events"][0]["text"], "Hello")
        self.assertEqual(r0["events"][1]["type"], "close")
        self.assertEqual(r0["events"][1]["code"], 1000)

    def test_basic_binary_chunked(self):
        case = json.loads((ROOT / "fixtures/basic_frames.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["events"][0]["opcode"], 2)
        self.assertEqual(r1["events"][0]["payload_hex"], "deadbeef")


# --------------------------------------------------------------------------- #
# Frame construction helpers used by the strict tests below.
# --------------------------------------------------------------------------- #

MASK = bytes.fromhex("37fa213d")


def _mask_payload(payload, key=MASK):
    raw = bytes(payload)
    return bytes(b ^ key[i & 3] for i, b in enumerate(raw))


def build_frame(opcode, payload=b"", fin=True, rsv1=False, rsv2=False, rsv3=False,
                masked=True, key=MASK, force_len=None):
    """Build an RFC 6455 frame; ``force_len`` selects an explicit length form."""
    payload = bytes(payload)
    b0 = (0x80 if fin else 0) | (0x40 if rsv1 else 0) | (0x20 if rsv2 else 0) \
        | (0x10 if rsv3 else 0) | (opcode & 0x0F)
    length = len(payload)
    if force_len is None:
        if length < 126:
            header = bytes((b0, length | (0x80 if masked else 0)))
        elif length < 65536:
            header = bytes((b0, 126 | (0x80 if masked else 0))) + length.to_bytes(2, "big")
        else:
            header = bytes((b0, 127 | (0x80 if masked else 0))) + length.to_bytes(8, "big")
    elif force_len == 7:
        header = bytes((b0, length | (0x80 if masked else 0)))
    elif force_len == 16:
        header = bytes((b0, 126 | (0x80 if masked else 0))) + length.to_bytes(2, "big")
    else:  # 64-bit form
        header = bytes((b0, 127 | (0x80 if masked else 0))) + length.to_bytes(8, "big")
    if masked:
        return header + key + _mask_payload(payload, key)
    return header + payload


def text_frame(payload, **kw):
    return build_frame(0x1, payload, **kw)


def bin_frame(payload, **kw):
    return build_frame(0x2, payload, **kw)


def cont_frame(payload, **kw):
    return build_frame(0x0, payload, **kw)


def close_frame(payload=b"", **kw):
    return build_frame(0x8, payload, **kw)


def ping_frame(payload=b"", **kw):
    return build_frame(0x9, payload, **kw)


def pong_frame(payload=b"", **kw):
    return build_frame(0xA, payload, **kw)


def expect_error(testcase, raw, error_code, close_code, extensions=(), **kwargs):
    report = evaluate_case({
        "name": "x",
        "operations": [{
            "op": "decode", "raw_hex": bytes(raw).hex(),
            "extensions": list(extensions), **kwargs,
        }],
    })
    testcase.assertTrue(report["valid"], report)
    result = report["results"][0]
    testcase.assertFalse(result["ok"])
    testcase.assertEqual(result["error_code"], error_code)
    testcase.assertEqual(result["close_code"], close_code)
    return result


class StrictFixtureTest(unittest.TestCase):
    """End-to-end behavior required by fixtures/strict_rfc6455.json."""

    def test_strict_fixture_reports(self):
        case = json.loads((ROOT / "fixtures/strict_rfc6455.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report)
        results = report["results"]
        self.assertEqual(len(results), 12)

        r1 = results[0]
        self.assertTrue(r1["ok"])
        self.assertEqual([e["type"] for e in r1["events"]], ["ping", "message"])
        self.assertEqual(r1["events"][0]["payload_hex"], "6862")
        msg = r1["events"][1]
        self.assertEqual(msg["text"], "你好🚀")
        self.assertEqual(msg["payload_hex"], "e4bda0e5a5bdf09f9a80")
        self.assertEqual(msg["size"], 10)
        self.assertEqual(msg["compressed"], False)

        expected = [
            None,
            ("UNMASKED_CLIENT_FRAME", 1002),
            ("NON_MINIMAL_LENGTH", 1002),
            ("INVALID_EXTENDED_LENGTH", 1002),
            None,
            ("RESERVED_RSV_BITS", 1002),
            ("FRAGMENTED_CONTROL_FRAME", 1002),
            ("CONTROL_FRAME_TOO_LARGE", 1002),
            ("INTERLEAVED_DATA_FRAME", 1002),
            ("UNEXPECTED_CONTINUATION", 1002),
            ("INVALID_UTF8", 1007),
            ("INVALID_CLOSE_CODE", 1002),
        ]
        for idx, want in enumerate(expected, start=1):
            result = results[idx - 1]
            if want is None:
                self.assertTrue(result["ok"], (idx, result))
            else:
                self.assertEqual((result["error_code"], result["close_code"]),
                                 want, (idx, result))

        r5 = results[4]
        self.assertTrue(r5["ok"])
        self.assertTrue(r5["events"][0]["compressed"])
        self.assertIsNone(r5["events"][0]["text"])

    def test_cli_exit_code_zero_when_schema_valid(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "ws_check.py"),
             str(ROOT / "fixtures/strict_rfc6455.json"),
             str(ROOT / "fixtures/basic_frames.json")],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertTrue(all(r["valid"] for r in reports))


class MaskingTest(unittest.TestCase):
    def test_unmasked_frame_rejected(self):
        expect_error(self, text_frame(b"hi", masked=False),
                     "UNMASKED_CLIENT_FRAME", 1002)

    def test_unmasked_zero_length_frame_rejected(self):
        expect_error(self, text_frame(b"", masked=False),
                     "UNMASKED_CLIENT_FRAME", 1002)

    def test_masked_zero_length_frame_accepted(self):
        out = decode_stream(text_frame(b""))
        self.assertEqual(out["events"][0]["size"], 0)
        self.assertEqual(out["events"][0]["text"], "")


class LengthEncodingTest(unittest.TestCase):
    def test_16bit_non_minimal_rejected(self):
        raw = build_frame(0x1, b"abc", force_len=16)
        expect_error(self, raw, "NON_MINIMAL_LENGTH", 1002)

    def test_16bit_minimal_boundary_accepted(self):
        payload = bytes(range(126))
        raw = build_frame(0x2, payload, force_len=16)
        out = decode_stream(raw)
        self.assertEqual(out["frames"][0]["payload_len"], 126)
        self.assertEqual(bytes.fromhex(out["events"][0]["payload_hex"]), payload)

    def test_64bit_non_minimal_rejected(self):
        raw = build_frame(0x2, b"abcd", force_len=64)
        expect_error(self, raw, "NON_MINIMAL_LENGTH", 1002)

    def test_64bit_msb_set_rejected(self):
        b0 = 0x82
        header = bytes((b0, 0xFF)) + (1 << 63).to_bytes(8, "big") + MASK
        expect_error(self, header, "INVALID_EXTENDED_LENGTH", 1002)

    def test_64bit_minimal_boundary_accepted(self):
        payload = b"a" * 65536
        raw = build_frame(0x2, payload, force_len=64)
        out = decode_stream(raw, max_frame_payload=1 << 20, max_message_size=1 << 20)
        self.assertEqual(out["frames"][0]["payload_len"], 65536)
        self.assertEqual(out["events"][0]["size"], 65536)

    def test_frame_payload_limit_enforced(self):
        raw = build_frame(0x2, b"x" * 200)
        expect_error(self, raw, "MESSAGE_TOO_BIG", 1009, max_frame_payload=128)

    def test_partial_header_needs_more_bytes(self):
        self.assertIsNone(decode_single_frame(bytearray(b"\x81")))
        self.assertIsNone(decode_single_frame(bytearray(b"\x81\xfe\x00")))
        self.assertIsNone(decode_single_frame(bytearray(b"\x81\xff" + b"\x00" * 7)))


class ReservedBitsTest(unittest.TestCase):
    def test_rsv2_rejected(self):
        expect_error(self, text_frame(b"a", rsv2=True),
                     "RESERVED_RSV_BITS", 1002)

    def test_rsv3_rejected(self):
        expect_error(self, text_frame(b"a", rsv3=True),
                     "RESERVED_RSV_BITS", 1002)

    def test_rsv1_without_extension_rejected(self):
        expect_error(self, text_frame(b"a", rsv1=True),
                     "RESERVED_RSV_BITS", 1002)

    def test_rsv1_on_first_data_frame_accepted_with_extension(self):
        raw = text_frame(b"\x78\x9c", fin=False, rsv1=True) + cont_frame(b"\x01\x00")
        out = decode_stream(raw, extensions=["permessage_deflate"])
        event = out["events"][0]
        self.assertTrue(event["compressed"])
        self.assertIsNone(event["text"])

    def test_rsv1_on_continuation_rejected_with_extension(self):
        raw = text_frame(b"a", fin=False) + cont_frame(b"b", rsv1=True)
        expect_error(self, raw, "RESERVED_RSV_BITS", 1002,
                     extensions=["permessage_deflate"])

    def test_rsv1_on_ping_rejected_with_extension(self):
        expect_error(self, ping_frame(b"p", rsv1=True),
                     "RESERVED_RSV_BITS", 1002,
                     extensions=["permessage_deflate"])

    def test_rsv1_on_binary_first_frame_accepted(self):
        out = decode_stream(bin_frame(b"\x00", rsv1=True),
                            extensions=["permessage_deflate"])
        self.assertTrue(out["events"][0]["compressed"])


class ControlFrameTest(unittest.TestCase):
    def test_fragmented_ping_rejected(self):
        expect_error(self, ping_frame(b"p", fin=False),
                     "FRAGMENTED_CONTROL_FRAME", 1002)

    def test_fragmented_close_rejected(self):
        expect_error(self, close_frame(b"", fin=False),
                     "FRAGMENTED_CONTROL_FRAME", 1002)

    def test_control_payload_126_bytes_rejected(self):
        expect_error(self, ping_frame(b"q" * 126),
                     "CONTROL_FRAME_TOO_LARGE", 1002)

    def test_control_payload_125_bytes_accepted(self):
        out = decode_stream(ping_frame(b"q" * 125))
        self.assertEqual(out["events"][0]["size"], 125)

    def test_control_frame_interleaved_keeps_fragment_state(self):
        raw = (
            text_frame("é".encode(), fin=False)
            + ping_frame(b"hb")
            + cont_frame(b"llo", fin=True)
        )
        out = decode_stream(raw)
        self.assertEqual([e["type"] for e in out["events"]], ["ping", "message"])
        self.assertEqual(out["events"][1]["text"], "éllo")
        self.assertEqual([f["opcode_name"] for f in out["frames"]],
                         ["text", "ping", "continuation"])

    def test_close_and_pong_events(self):
        raw = pong_frame(b"p") + close_frame((1000).to_bytes(2, "big") + "ok".encode())
        out = decode_stream(raw)
        self.assertEqual([e["type"] for e in out["events"]], ["pong", "close"])
        self.assertEqual(out["events"][1]["code"], 1000)
        self.assertEqual(out["events"][1]["reason"], "ok")


class FragmentationStateMachineTest(unittest.TestCase):
    def test_orphan_continuation_rejected(self):
        expect_error(self, cont_frame(b"a"),
                     "UNEXPECTED_CONTINUATION", 1002)

    def test_new_data_frame_while_unfinished_rejected(self):
        raw = text_frame(b"a", fin=False) + bin_frame(b"b")
        expect_error(self, raw, "INTERLEAVED_DATA_FRAME", 1002)

    def test_fragmented_binary_message(self):
        raw = bin_frame(b"\xde\xad", fin=False) + cont_frame(b"\xbe\xef", fin=True)
        out = decode_stream(raw)
        event = out["events"][0]
        self.assertEqual(event["opcode"], 2)
        self.assertEqual(event["payload_hex"], "deadbeef")
        self.assertIsNone(event["text"])

    def test_reassembly_message_size_limit(self):
        raw = text_frame(b"a" * 10, fin=False) + cont_frame(b"b" * 10, fin=True)
        expect_error(self, raw, "MESSAGE_TOO_BIG", 1009, max_message_size=15)

    def test_unknown_opcode_rejected(self):
        expect_error(self, build_frame(0x3, b"x"),
                     "UNKNOWN_OPCODE", 1002)
        expect_error(self, build_frame(0xF, b"x"),
                     "UNKNOWN_OPCODE", 1002)

    def test_second_message_after_completed_fragmentation(self):
        raw = (
            text_frame(b"ab", fin=False) + cont_frame(b"cd", fin=True)
            + text_frame(b"ef")
        )
        out = decode_stream(raw)
        self.assertEqual([e["text"] for e in out["events"]], ["abcd", "ef"])


class IncrementalUTF8Test(unittest.TestCase):
    def test_multibyte_char_split_across_fragments(self):
        char = "一好".encode()  # 6 bytes, two 3-byte characters
        raw = (
            text_frame(char[:2], fin=False)
            + cont_frame(char[2:4], fin=False)
            + cont_frame(char[4:], fin=True)
        )
        out = decode_stream(raw)
        self.assertEqual(out["events"][0]["text"], "一好")

    def test_multibyte_char_split_byte_by_byte(self):
        char = "🚀".encode()  # 4 bytes
        frames = text_frame(char[:1], fin=False)
        frames += cont_frame(char[1:2], fin=False)
        frames += cont_frame(char[2:3], fin=False)
        frames += cont_frame(char[3:4], fin=True)
        out = decode_stream(frames)
        self.assertEqual(out["events"][0]["text"], "🚀")

    def test_incomplete_tail_fails_at_fin(self):
        raw = text_frame("é".encode()[:1], fin=False) + cont_frame(b"", fin=True)
        expect_error(self, raw, "INVALID_UTF8", 1007)

    def test_overlong_two_byte_rejected(self):
        expect_error(self, text_frame(bytes((0xC0, 0x80))),
                     "INVALID_UTF8", 1007)

    def test_overlong_three_byte_rejected(self):
        expect_error(self, text_frame(bytes((0xE0, 0x80, 0x80))),
                     "INVALID_UTF8", 1007)

    def test_surrogate_rejected(self):
        expect_error(self, text_frame(bytes((0xED, 0xA0, 0x80))),
                     "INVALID_UTF8", 1007)

    def test_out_of_range_rejected(self):
        expect_error(self, text_frame(bytes((0xF4, 0x90, 0x80, 0x80))),
                     "INVALID_UTF8", 1007)

    def test_stray_continuation_rejected(self):
        expect_error(self, text_frame(bytes((0x80,))),
                     "INVALID_UTF8", 1007)

    def test_invalid_continuation_after_lead(self):
        expect_error(self, text_frame(bytes((0xE4, 0x42, 0xA0))),
                     "INVALID_UTF8", 1007)

    def test_valid_boundary_codepoints_accepted(self):
        payload = "".join(chr(c) for c in (0x80, 0x7FF, 0x800, 0xFFFF, 0x10000, 0x10FFFF))
        out = decode_stream(text_frame(payload.encode()))
        self.assertEqual(out["events"][0]["text"], payload)

    def test_chunked_arrival_does_not_change_result(self):
        payload = ("你好，世界！" * 50).encode()
        raw = text_frame(payload)
        chunks = [raw[i:i + 7] for i in range(0, len(raw), 7)]
        out = decode_chunks(chunks)
        self.assertEqual(out["events"][0]["text"], payload.decode())

    def test_compressed_text_skips_utf8_validation(self):
        bad = bytes((0xED, 0xA0, 0x80))
        out = decode_stream(text_frame(bad, rsv1=True),
                            extensions=["permessage_deflate"])
        event = out["events"][0]
        self.assertTrue(event["compressed"])
        self.assertIsNone(event["text"])
        self.assertEqual(event["payload_hex"], bad.hex())


class CloseFrameTest(unittest.TestCase):
    def test_empty_close_payload(self):
        code, reason = validate_close_payload(b"")
        self.assertIsNone(code)
        self.assertEqual(reason, "")
        out = decode_stream(close_frame(b""))
        self.assertEqual(out["events"][0]["code"], None)

    def test_one_byte_close_payload_rejected(self):
        expect_error(self, close_frame(b"\x03"),
                     "INVALID_CLOSE_PAYLOAD", 1002)

    def test_invalid_reason_utf8_rejected(self):
        expect_error(self,
                     close_frame((1000).to_bytes(2, "big") + bytes((0xFF,))),
                     "INVALID_UTF8", 1007)

    def test_valid_status_codes(self):
        for code in (1000, 1002, 1003, 1007, 1014, 3000, 4999):
            self.assertTrue(is_valid_close_code(code), code)

    def test_invalid_status_codes(self):
        for code in (999, 1004, 1005, 1006, 1015, 1016, 2999, 5000, 65535):
            self.assertFalse(is_valid_close_code(code), code)
            expect_error(self, close_frame(code.to_bytes(2, "big")),
                         "INVALID_CLOSE_CODE", 1002)

    def test_is_valid_close_code_type_guards(self):
        self.assertFalse(is_valid_close_code("1000"))
        self.assertFalse(is_valid_close_code(True))


class EOFAndFailFastTest(unittest.TestCase):
    def test_truncated_frame_at_eof(self):
        raw = text_frame(b"abc")[:-2]
        expect_error(self, raw, "TRUNCATED_FRAME", 1002)

    def test_truncated_header_at_eof(self):
        expect_error(self, b"\x81", "TRUNCATED_FRAME", 1002)

    def test_incomplete_fragmented_message_at_eof(self):
        raw = text_frame(b"abc", fin=False)
        expect_error(self, raw, "INCOMPLETE_MESSAGE", 1002)

    def test_partial_frame_allowed_when_eof_not_required(self):
        raw = text_frame(b"abc")[:-1]
        report = evaluate_case({
            "name": "x",
            "operations": [{"op": "decode", "raw_hex": raw.hex(),
                            "require_eof_complete": False}],
        })
        self.assertTrue(report["valid"])
        self.assertTrue(report["results"][0]["ok"])
        self.assertEqual(report["results"][0]["frames"], [])

    def test_fail_fast_keeps_only_prior_frames_and_events(self):
        good = text_frame(b"first")
        bad = text_frame(b"second", fin=False) + bin_frame(b"x")
        report = evaluate_case({
            "name": "x",
            "operations": [{"op": "decode", "raw_hex": (good + bad).hex()}],
        })
        result = report["results"][0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "INTERLEAVED_DATA_FRAME")
        self.assertEqual(len(result["frames"]), 2)  # good frame + first fragment
        self.assertEqual(len(result["events"]), 1)
        self.assertEqual(result["events"][0]["text"], "first")


class SchemaValidationTest(unittest.TestCase):
    def _report(self, case):
        return evaluate_case(case)

    def test_non_dict_case(self):
        report = self._report(["nope"])
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])

    def test_missing_and_empty_operations(self):
        self.assertFalse(self._report({"name": "x"})["valid"])
        self.assertFalse(self._report({"name": "x", "operations": []})["valid"])

    def test_unknown_op(self):
        self.assertFalse(self._report({"operations": [{"op": "frobnicate"}]})["valid"])

    def test_missing_and_dual_payload_fields(self):
        self.assertFalse(self._report({"operations": [{"op": "decode"}]})["valid"])
        self.assertFalse(self._report(
            {"operations": [{"op": "decode", "raw_hex": "81", "raw_b64": "gQ=="}]}
        )["valid"])

    def test_invalid_hex_and_base64(self):
        self.assertFalse(self._report(
            {"operations": [{"op": "decode", "raw_hex": "zz"}]}
        )["valid"])
        self.assertFalse(self._report(
            {"operations": [{"op": "decode", "raw_b64": "@@@notb64"}]}
        )["valid"])

    def test_invalid_chunks_lists(self):
        self.assertFalse(self._report(
            {"operations": [{"op": "decode_chunks", "chunks_hex": []}]}
        )["valid"])
        self.assertFalse(self._report(
            {"operations": [{"op": "decode_chunks", "chunks_b64": [1, 2]}]}
        )["valid"])

    def test_boolean_require_eof_rejected(self):
        self.assertFalse(self._report({
            "operations": [
                {"op": "decode", "raw_hex": "8180", "require_eof_complete": "yes"}
            ]
        })["valid"])

    def test_size_limits_must_be_positive_ints(self):
        for bad in (0, -1, True, "65536", 1.5):
            report = self._report({
                "operations": [
                    {"op": "decode", "raw_hex": "8180", "max_frame_payload": bad}
                ]
            })
            self.assertFalse(report["valid"], bad)

    def test_unknown_and_duplicate_extensions(self):
        self.assertFalse(self._report({
            "operations": [
                {"op": "decode", "raw_hex": "8180", "extensions": ["nope"]}
            ]
        })["valid"])
        self.assertFalse(self._report({
            "operations": [
                {"op": "decode", "raw_hex": "8180",
                 "extensions": ["permessage_deflate", "permessage_deflate"]}
            ]
        })["valid"])

    def test_non_dict_operation(self):
        self.assertFalse(self._report({"operations": ["nope"]})["valid"])


class DecoderDirectUseTest(unittest.TestCase):
    def test_protocol_error_carries_codes(self):
        with self.assertRaises(WebSocketProtocolError) as ctx:
            dec = WebSocketFrameDecoder()
            dec.feed(text_frame(b"a", masked=False))
        self.assertEqual(ctx.exception.close_code, 1002)
        self.assertEqual(ctx.exception.code, "UNMASKED_CLIENT_FRAME")

    def test_schema_error_type(self):
        with self.assertRaises(SchemaError):
            from wsframe import evaluate_operation
            evaluate_operation({"op": "decode"})

    def test_feed_empty_chunk_is_noop(self):
        dec = WebSocketFrameDecoder()
        dec.feed(b"")
        dec.finish(True)


if __name__ == "__main__":
    unittest.main()
