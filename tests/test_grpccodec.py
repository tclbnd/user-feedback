import base64
import gzip
import json
import struct
import subprocess
import sys
import unittest
from pathlib import Path

from grpccodec import (
    GrpcCodecError,
    decode_frames,
    decode_message,
    decode_status_details,
    inspect_case,
)

ROOT = Path(__file__).resolve().parent.parent


def varint(value):
    """Encode a (possibly negative) varint using 64-bit two's complement."""
    if value < 0:
        value += 1 << 64
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def tag(field, wire_type):
    return varint((field << 3) | wire_type)


def ld(field, payload):
    return tag(field, 2) + varint(len(payload)) + payload


def frame(payload, compressed=False, length=None):
    if compressed:
        payload = gzip.compress(payload)
    wire_len = len(payload) if length is None else length
    return struct.pack(">BI", 1 if compressed else 0, wire_len) + payload


class VarintAndScalarTests(unittest.TestCase):
    def test_negative_int32(self):
        # Negative int32/int64 values are sign-extended to a 10-byte varint.
        msg = tag(1, 0) + varint(-12)
        self.assertEqual(len(varint(-12)), 10)
        self.assertEqual(decode_message(msg, {"1": {"name": "v", "type": "int32"}}), {"v": -12})

    def test_int64_boundaries(self):
        schema = {"1": {"name": "v", "type": "int64"}}
        for value in (-(1 << 63), (1 << 63) - 1, -1, 0):
            self.assertEqual(decode_message(tag(1, 0) + varint(value), schema), {"v": value})
        self.assertEqual(
            decode_message(tag(1, 0) + varint(-1), {"1": {"name": "v", "type": "uint64"}}),
            {"v": (1 << 64) - 1},
        )

    def test_sint_zigzag(self):
        schema32 = {"1": {"name": "v", "type": "sint32"}}
        for raw, expected in ((0, 0), (1, -1), (2, 1), (3, -2), (4, 2)):
            self.assertEqual(decode_message(tag(1, 0) + varint(raw), schema32), {"v": expected})
        schema64 = {"2": {"name": "v", "type": "sint64"}}
        self.assertEqual(decode_message(tag(2, 0) + varint(3), schema64), {"v": -2})
        # ZigZag maps the unsigned value 2**64-1 to the minimum sint64.
        self.assertEqual(decode_message(tag(2, 0) + varint(-1), schema64), {"v": -(1 << 63)})
        self.assertEqual(decode_message(tag(2, 0) + varint(1 << 63), schema64), {"v": 1 << 62})

    def test_uint32_truncates_to_32_bits(self):
        self.assertEqual(
            decode_message(tag(1, 0) + varint(-1), {"1": {"name": "v", "type": "uint32"}}),
            {"v": 0xFFFFFFFF},
        )

    def test_bool(self):
        schema = {"1": {"name": "v", "type": "bool"}}
        self.assertEqual(decode_message(tag(1, 0) + varint(0), schema), {"v": False})
        self.assertEqual(decode_message(tag(1, 0) + varint(7), schema), {"v": True})

    def test_fixed_width_types(self):
        msg = (
            tag(1, 1) + struct.pack("<Q", 2 ** 63)
            + tag(2, 1) + struct.pack("<q", -9)
            + tag(3, 1) + struct.pack("<d", 1.5)
            + tag(4, 5) + struct.pack("<I", 2 ** 31)
            + tag(5, 5) + struct.pack("<i", -5)
            + tag(6, 5) + struct.pack("<f", 2.5)
        )
        schema = {
            "1": {"name": "u64", "type": "fixed64"},
            "2": {"name": "s64", "type": "sfixed64"},
            "3": {"name": "d", "type": "double"},
            "4": {"name": "u32", "type": "fixed32"},
            "5": {"name": "s32", "type": "sfixed32"},
            "6": {"name": "f", "type": "float"},
        }
        self.assertEqual(
            decode_message(msg, schema),
            {"u64": 2 ** 63, "s64": -9, "d": 1.5, "u32": 2 ** 31, "s32": -5, "f": 2.5},
        )

    def test_varint_longer_than_ten_bytes_rejected(self):
        with self.assertRaises(GrpcCodecError):
            decode_message(tag(1, 0) + b"\xff" * 10 + b"\x01", {"1": {"name": "v", "type": "uint64"}})

    def test_varint_exceeding_64_bits_rejected(self):
        # The 10th byte may only contribute a single bit.
        with self.assertRaises(GrpcCodecError):
            decode_message(tag(1, 0) + b"\xff" * 9 + b"\x02", {"1": {"name": "v", "type": "uint64"}})

    def test_truncated_varint_rejected(self):
        with self.assertRaises(GrpcCodecError):
            decode_message(tag(1, 0) + b"\x80")


class WireValidationTests(unittest.TestCase):
    def test_group_wire_types_rejected(self):
        for wire_type in (3, 4):
            with self.assertRaises(GrpcCodecError):
                decode_message(tag(1, wire_type))
            with self.assertRaises(GrpcCodecError):
                decode_message(tag(1, wire_type), {"1": {"name": "v", "type": "int32"}})

    def test_unknown_wire_types_rejected(self):
        for wire_type in (6, 7):
            with self.assertRaises(GrpcCodecError):
                decode_message(tag(1, wire_type))

    def test_reserved_field_numbers_rejected(self):
        for field in (19000, 19500, 19999):
            with self.assertRaises(GrpcCodecError):
                decode_message(tag(field, 0) + varint(1))
        self.assertEqual(decode_message(tag(18999, 0) + varint(1)), {"18999": 1})

    def test_field_number_out_of_range_rejected(self):
        with self.assertRaises(GrpcCodecError):
            decode_message(tag(1 << 29, 0) + varint(1))
        with self.assertRaises(GrpcCodecError):
            decode_message(tag(0, 0) + varint(1))

    def test_truncated_length_delimited_rejected(self):
        msg = tag(1, 2) + varint(5) + b"abc"
        for schema in (None, {"1": {"name": "s", "type": "string"}}):
            with self.assertRaises(GrpcCodecError):
                decode_message(msg, schema)

    def test_truncated_fixed_width_rejected(self):
        for wire_type in (1, 5):
            with self.assertRaises(GrpcCodecError):
                decode_message(tag(1, wire_type) + b"\x00\x00")

    def test_wire_type_mismatch_rejected(self):
        with self.assertRaises(GrpcCodecError):
            decode_message(ld(1, b"x"), {"1": {"name": "v", "type": "int32"}})
        with self.assertRaises(GrpcCodecError):
            decode_message(tag(1, 0) + varint(1), {"1": {"name": "v", "type": "string"}})

    def test_invalid_utf8_rejected(self):
        with self.assertRaises(GrpcCodecError):
            decode_message(ld(1, b"\xff"), {"1": {"name": "s", "type": "string"}})

    def test_unknown_fields_are_skipped(self):
        msg = tag(1, 0) + varint(1) + ld(99, b"ignored") + tag(98, 5) + b"\0\0\0\0"
        self.assertEqual(decode_message(msg, {"1": {"name": "keep", "type": "int32"}}), {"keep": 1})

    def test_untyped_bytes_are_base64(self):
        self.assertEqual(decode_message(ld(2, b"ab")), {"2": "YWI="})
        self.assertEqual(decode_message(tag(1, 0) + varint(5)), {"1": 5})


class RepeatedFieldTests(unittest.TestCase):
    def test_scalar_repeats_last_one_wins(self):
        msg = bytes.fromhex("08030809")
        self.assertEqual(
            decode_message(msg, {"1": {"name": "count", "type": "int32"}}), {"count": 9}
        )

    def test_repeated_scalars_append(self):
        msg = tag(1, 0) + varint(2) + tag(1, 0) + varint(3)
        self.assertEqual(
            decode_message(msg, {"1": {"name": "v", "type": "int32", "repeated": True}}),
            {"v": [2, 3]},
        )

    def test_packed_and_unpacked_merge_in_order(self):
        msg = (
            tag(1, 0) + varint(0)
            + ld(1, varint(1) + varint(2))
            + tag(1, 0) + varint(3)
            + ld(1, varint(4))
        )
        schema = {"1": {"name": "v", "type": "int32", "repeated": True}}
        self.assertEqual(decode_message(msg, schema), {"v": [0, 1, 2, 3, 4]})

    def test_packed_zigzag(self):
        msg = ld(1, varint(1) + varint(2) + varint(3))
        schema = {"1": {"name": "v", "type": "sint32", "repeated": True}}
        self.assertEqual(decode_message(msg, schema), {"v": [-1, 1, -2]})

    def test_packed_fixed_types(self):
        msg = ld(1, struct.pack("<I", 1) + struct.pack("<I", 2))
        msg += ld(2, struct.pack("<q", -1) + struct.pack("<q", 5))
        schema = {
            "1": {"name": "a", "type": "fixed32", "repeated": True},
            "2": {"name": "b", "type": "sfixed64", "repeated": True},
        }
        self.assertEqual(decode_message(msg, schema), {"a": [1, 2], "b": [-1, 5]})

    def test_packed_fixed_length_mismatch_rejected(self):
        schema = {"1": {"name": "a", "type": "fixed32", "repeated": True}}
        with self.assertRaises(GrpcCodecError):
            decode_message(ld(1, b"\x00" * 5), schema)

    def test_packed_truncated_varint_rejected(self):
        schema = {"1": {"name": "a", "type": "int32", "repeated": True}}
        with self.assertRaises(GrpcCodecError):
            decode_message(ld(1, b"\x80"), schema)

    def test_repeated_strings(self):
        msg = ld(1, b"a") + ld(1, b"bc")
        schema = {"1": {"name": "s", "type": "string", "repeated": True}}
        self.assertEqual(decode_message(msg, schema), {"s": ["a", "bc"]})


class NestedMessageTests(unittest.TestCase):
    SCHEMA = {
        "5": {
            "name": "ctx",
            "type": "message",
            "fields": {
                "1": {"name": "region", "type": "string"},
                "2": {"name": "retry", "type": "int32"},
                "3": {"name": "tags", "type": "string", "repeated": True},
                "4": {
                    "name": "inner",
                    "type": "message",
                    "fields": {"1": {"name": "n", "type": "int32"}},
                },
            },
        }
    }

    def test_singular_nested_messages_merge(self):
        first = ld(1, b"eu") + tag(2, 0) + varint(3) + ld(3, b"x")
        second = tag(2, 0) + varint(4) + ld(3, b"y") + ld(4, tag(1, 0) + varint(7))
        self.assertEqual(
            decode_message(ld(5, first) + ld(5, second), self.SCHEMA),
            {"ctx": {"region": "eu", "retry": 4, "tags": ["x", "y"], "inner": {"n": 7}}},
        )

    def test_nested_merge_recurses(self):
        first = ld(4, tag(1, 0) + varint(1))
        second = ld(4, tag(1, 0) + varint(2))
        self.assertEqual(
            decode_message(ld(5, first) + ld(5, second), self.SCHEMA),
            {"ctx": {"inner": {"n": 2}}},
        )

    def test_repeated_nested_messages_do_not_merge(self):
        schema = {
            "1": {"name": "items", "type": "message", "repeated": True,
                  "fields": {"1": {"name": "a", "type": "int32"},
                             "2": {"name": "b", "type": "int32"}}}
        }
        msg = ld(1, tag(1, 0) + varint(1)) + ld(1, tag(2, 0) + varint(2))
        self.assertEqual(decode_message(msg, schema), {"items": [{"a": 1}, {"b": 2}]})

    def test_empty_nested_message(self):
        self.assertEqual(decode_message(ld(5, b""), self.SCHEMA), {"ctx": {}})


class SchemaValidationTests(unittest.TestCase):
    def test_bad_schema_rejected(self):
        for schema in (
            {"x": {"name": "v", "type": "int32"}},
            {"1": {"type": "int32"}},
            {"1": {"name": "v"}},
            {"1": {"name": "v", "type": "nope"}},
            {"1": {"name": "v", "type": "message", "fields": 3}},
        ):
            with self.assertRaises(GrpcCodecError):
                decode_message(tag(1, 0) + varint(1), schema)

    def test_missing_schema_type_rejected_for_repeated_too(self):
        with self.assertRaises(GrpcCodecError):
            decode_message(ld(1, varint(1)), {"1": {"name": "v", "type": "nope", "repeated": True}})


class FrameTests(unittest.TestCase):
    def test_basic_uncompressed_frame(self):
        msg = bytes.fromhex("08071203616461")
        wire = struct.pack(">BI", 0, len(msg)) + msg
        schema = {"1": {"name": "id", "type": "int32"}, "2": {"name": "user", "type": "string"}}
        frames = decode_frames(wire, schema=schema)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["fields"], {"id": 7, "user": "ada"})
        self.assertEqual(frames[0]["wire_len"], 7)
        self.assertEqual(frames[0]["decoded_len"], 7)

    def test_length_prefix_is_four_byte_big_endian(self):
        payload = ld(1, b"a" * 256)
        frames = decode_frames(frame(payload), schema={"1": {"name": "s", "type": "string"}})
        self.assertEqual(frames[0]["wire_len"], len(payload))
        self.assertEqual(frames[0]["decoded_len"], len(payload))
        self.assertEqual(len(frames[0]["fields"]["s"]), 256)

    def test_oversized_declared_length_rejected(self):
        wire = struct.pack(">BI", 0, 0x01000000) + b"\x08\x01"
        with self.assertRaises(GrpcCodecError):
            decode_frames(wire)
        with self.assertRaises(GrpcCodecError):
            decode_frames(wire, max_message_bytes=1 << 30)

    def test_truncated_header_rejected(self):
        wire = struct.pack(">BI", 0, 0) + b"\x00\x00" + b"\x00\x00\x00\x00"
        with self.assertRaises(GrpcCodecError):
            decode_frames(wire)

    def test_truncated_payload_rejected(self):
        with self.assertRaises(GrpcCodecError):
            decode_frames(struct.pack(">BI", 0, 10) + b"\x08\x01")

    def test_invalid_compressed_flag_rejected(self):
        for flag in (2, 7, 0xFF):
            with self.assertRaises(GrpcCodecError):
                decode_frames(bytes([flag]) + b"\x00\x00\x00\x00")

    def test_compressed_frame_requires_gzip_encoding(self):
        wire = frame(b"\x08\x01", compressed=True)
        for encoding in ("identity", "br", ""):
            with self.assertRaises(GrpcCodecError):
                decode_frames(wire, encoding=encoding)
        frames = decode_frames(wire, encoding="gzip")
        self.assertTrue(frames[0]["compressed"])
        self.assertEqual(frames[0]["decoded_len"], 2)

    def test_unsupported_encoding_rejected(self):
        for encoding in ("br", "deflate"):
            with self.assertRaises(GrpcCodecError):
                decode_frames(frame(b"\x08\x01"), encoding=encoding)

    def test_frames_are_decompressed_independently(self):
        plain = b"\x08\x01"
        wire = frame(plain) + frame(plain + b"\x10\x02", compressed=True) + frame(plain, compressed=True)
        frames = decode_frames(wire, encoding="gzip", schema={
            "1": {"name": "a", "type": "int32"},
            "2": {"name": "b", "type": "int32"},
        })
        self.assertEqual([f["fields"] for f in frames], [{"a": 1}, {"a": 1, "b": 2}, {"a": 1}])
        self.assertEqual([f["compressed"] for f in frames], [False, True, True])

    def test_gzip_decompression_limit(self):
        payload = ld(1, b"a" * 4096)
        wire = frame(payload, compressed=True)
        with self.assertRaises(GrpcCodecError):
            decode_frames(wire, encoding="gzip", max_message_bytes=64)
        frames = decode_frames(wire, encoding="gzip", max_message_bytes=len(payload))
        self.assertEqual(frames[0]["decoded_len"], len(payload))

    def test_uncompressed_limit(self):
        payload = bytes.fromhex("08071203616461")
        with self.assertRaises(GrpcCodecError):
            decode_frames(frame(payload), max_message_bytes=4)
        with self.assertRaises(GrpcCodecError):
            decode_frames(frame(payload), max_message_bytes=-1)

    def test_corrupt_gzip_rejected(self):
        with self.assertRaises(GrpcCodecError):
            decode_frames(struct.pack(">BI", 1, 4) + b"nope", encoding="gzip")

    def test_truncated_gzip_rejected(self):
        compressed = gzip.compress(b"\x08\x01")
        wire = struct.pack(">BI", 1, len(compressed) - 4) + compressed[:-4]
        with self.assertRaises(GrpcCodecError):
            decode_frames(wire, encoding="gzip")

    def test_trailing_gzip_garbage_rejected(self):
        compressed = gzip.compress(b"\x08\x01") + b"junk"
        with self.assertRaises(GrpcCodecError):
            decode_frames(struct.pack(">BI", 1, len(compressed)) + compressed, encoding="gzip")

    def test_concatenated_gzip_members_accepted(self):
        # gzip permits multiple members; their decompressed output concatenates.
        compressed = gzip.compress(b"\x08\x01") + gzip.compress(b"\x10\x02")
        frames = decode_frames(
            struct.pack(">BI", 1, len(compressed)) + compressed,
            encoding="gzip",
            schema={"1": {"name": "a", "type": "int32"},
                    "2": {"name": "b", "type": "int32"}},
        )
        self.assertEqual(frames[0]["fields"], {"a": 1, "b": 2})

    def test_empty_body_has_no_frames(self):
        self.assertEqual(decode_frames(b""), [])


class StatusDetailsTests(unittest.TestCase):
    @staticmethod
    def status(code=3, message="bad"):
        return tag(1, 0) + varint(code) + ld(2, message.encode())

    @staticmethod
    def any_msg(type_name, value):
        return ld(1, ("type.googleapis.com/" + type_name).encode()) + ld(2, value)

    def test_unpadded_base64_accepted(self):
        raw = self.status()
        padded = base64.b64encode(raw).decode()
        self.assertEqual(
            decode_status_details(padded.rstrip("=")), decode_status_details(padded)
        )

    def test_url_safe_unpadded_base64_accepted(self):
        raw = self.status(3, "bad?>>")
        text = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        self.assertEqual(decode_status_details(text)["message"], "bad?>>")

    def test_invalid_base64_rejected(self):
        for bad in ("!!!", "A", "CAMS*"):
            with self.assertRaises(GrpcCodecError):
                decode_status_details(bad)

    def test_grpc_status_must_match_code(self):
        text = base64.b64encode(self.status(3)).decode().rstrip("=")
        self.assertEqual(decode_status_details(text, "3")["code"], 3)
        with self.assertRaises(GrpcCodecError):
            decode_status_details(text, "5")
        with self.assertRaises(GrpcCodecError):
            decode_status_details(text, "not-a-number")
        self.assertEqual(decode_status_details(text, "0")["code"], 3)

    def test_known_any_types(self):
        bad = ld(1, ld(1, b"account_id") + ld(2, b"invalid"))
        retry = ld(1, tag(1, 0) + varint(3)) + ld(1, tag(2, 0) + varint(500000000))
        info = ld(1, b"INVALID_ARGUMENT") + ld(2, b"ledger.internal")
        info += ld(3, ld(1, b"zone") + ld(2, b"hz-a"))
        raw = (
            self.status()
            + ld(3, self.any_msg("google.rpc.BadRequest", bad))
            + ld(3, self.any_msg("google.rpc.RetryInfo", retry))
            + ld(3, self.any_msg("google.rpc.ErrorInfo", info))
        )
        out = decode_status_details(base64.b64encode(raw).decode().rstrip("="), "3")
        self.assertEqual(out["code"], 3)
        self.assertEqual(out["message"], "bad")
        self.assertEqual(out["details"], [
            {"@type": "type.googleapis.com/google.rpc.BadRequest",
             "field_violations": [{"field": "account_id", "description": "invalid"}]},
            {"@type": "type.googleapis.com/google.rpc.RetryInfo",
             "retry_delay": {"seconds": 3, "nanos": 500000000}},
            {"@type": "type.googleapis.com/google.rpc.ErrorInfo",
             "reason": "INVALID_ARGUMENT", "domain": "ledger.internal",
             "metadata": {"zone": "hz-a"}},
        ])

    def test_unknown_any_type_keeps_raw_bytes(self):
        raw = self.status() + ld(3, self.any_msg("google.rpc.DebugInfo", b"\x08\x01"))
        out = decode_status_details(base64.b64encode(raw).decode().rstrip("="))
        self.assertEqual(out["details"], [
            {"@type": "type.googleapis.com/google.rpc.DebugInfo", "raw_b64": "CAE="}
        ])

    def test_any_without_type_url_rejected(self):
        raw = self.status() + ld(3, ld(2, b"\x08\x01"))
        with self.assertRaises(GrpcCodecError):
            decode_status_details(base64.b64encode(raw).decode())

    def test_status_without_details(self):
        out = decode_status_details(base64.b64encode(self.status(0, "")).decode())
        self.assertEqual(out, {"code": 0, "message": "", "details": []})


class InspectCaseTests(unittest.TestCase):
    def test_fixtures_are_valid(self):
        for name in ("basic_unary", "stream_audit"):
            case = json.loads((ROOT / "fixtures" / f"{name}.json").read_text())
            report = inspect_case(case)
            self.assertTrue(report["valid"], report["error"])
            self.assertEqual(report["name"], name)

    def test_stream_audit_decoding(self):
        case = json.loads((ROOT / "fixtures" / "stream_audit.json").read_text())
        report = inspect_case(case)
        self.assertEqual(report["frame_count"], 2)
        first, second = report["frames"]
        self.assertEqual(first["fields"]["req_id"], -12)
        self.assertEqual(first["fields"]["delta"], -37)
        self.assertEqual(first["fields"]["samples"], [-5, 0, 8, -9])
        self.assertEqual(first["fields"]["ctx"], {"region": "ap-northeast", "retry": 3})
        self.assertTrue(second["compressed"])
        self.assertEqual(
            second["fields"], {"req_id": 101, "delta": 19, "memo": "compressed-tail"}
        )
        status = report["status"]
        self.assertEqual(status["code"], 3)
        self.assertEqual(status["message"], "request validation failed")
        self.assertEqual(
            [d["@type"].rsplit("/", 1)[-1] for d in status["details"]],
            ["google.rpc.BadRequest", "google.rpc.RetryInfo", "google.rpc.ErrorInfo"],
        )

    def test_invalid_case_reports_no_frames(self):
        report = inspect_case({"name": "bad", "headers": {"grpc-encoding": "gzip"},
                               "body_b64": "AAAAAQoI"})
        self.assertFalse(report["valid"])
        self.assertTrue(report["error"])
        self.assertEqual(report["frame_count"], 0)
        self.assertEqual(report["frames"], [])
        self.assertIsNone(report["status"])

    def test_invalid_body_encoding(self):
        self.assertFalse(inspect_case({"body_b64": "not base64!"})["valid"])
        self.assertFalse(inspect_case({"body_hex": "zz"})["valid"])

    def test_case_without_body(self):
        report = inspect_case({"name": "empty"})
        self.assertTrue(report["valid"])
        self.assertEqual(report["frame_count"], 0)

    def test_case_level_max_message_bytes(self):
        case = json.loads((ROOT / "fixtures" / "basic_unary.json").read_text())
        case["max_message_bytes"] = 3
        self.assertFalse(inspect_case(case)["valid"])


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "grpc_inspect.py", *args],
            cwd=ROOT, capture_output=True, text=True,
        )

    def test_fixtures_exit_zero(self):
        proc = self.run_cli("fixtures/basic_unary.json", "fixtures/stream_audit.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports], ["basic_unary", "stream_audit"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_no_args_exits_two(self):
        self.assertEqual(self.run_cli().returncode, 2)


if __name__ == "__main__":
    unittest.main()
