import json
import struct
import unittest
from pathlib import Path

from bsonwire import SchemaError, evaluate_case
from bsonwire.codec import (
    BsonError,
    decode_document,
    encode_document,
    encode_value,
    run_case,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def expect_error(ctx, code):
    assert ctx.exception.code == code, (ctx.exception.code, code)


def encode_hex(value, **kwargs):
    return encode_document(value, **kwargs).hex()


def decode_hex(hex_text, **kwargs):
    return decode_document(bytes.fromhex(hex_text), **kwargs)


class BasicCodecTest(unittest.TestCase):
    def test_encode_profile(self):
        first = load("basic_bsonwire.json")["results"][0]
        self.assertTrue(first["ok"])
        self.assertTrue(first["hex"].startswith("5b000000027573657200"))
        self.assertTrue(first["hex"].endswith("000000"))

    def test_decode_session(self):
        results = load("basic_bsonwire.json")["results"]
        self.assertEqual(results[1]["value"], {"sid": "k9", "ttl": 600, "live": True, "meta": None})
        self.assertEqual(results[2], {"id": "dec-short", "ok": False, "error": "TRUNCATED_INPUT"})

    def test_missing_cases(self):
        with self.assertRaises(SchemaError):
            evaluate_case({"name": "t"})


class IntegerEncodingTest(unittest.TestCase):
    def test_int32_boundaries_use_0x10(self):
        # BSON 1.1: int32 covers the full signed 32-bit range inclusive.
        kind, payload = encode_value(-2147483648)
        self.assertEqual(kind, 0x10)
        self.assertEqual(payload, struct.pack("<i", -2147483648))
        kind, payload = encode_value(2147483647)
        self.assertEqual(kind, 0x10)
        self.assertEqual(payload, struct.pack("<i", 2147483647))

    def test_values_outside_int32_use_int64(self):
        kind, payload = encode_value(2147483648)
        self.assertEqual((kind, payload), (0x12, struct.pack("<q", 2147483648)))
        kind, payload = encode_value(-2147483649)
        self.assertEqual((kind, payload), (0x12, struct.pack("<q", -2147483649)))

    def test_int64_overflow_is_int_overflow(self):
        with self.assertRaises(BsonError) as ctx:
            encode_document({"n": 2 ** 63})
        expect_error(ctx, "INT_OVERFLOW")
        with self.assertRaises(BsonError) as ctx:
            encode_document({"n": -(2 ** 63) - 1})
        expect_error(ctx, "INT_OVERFLOW")

    def test_bool_is_not_treated_as_integer(self):
        self.assertEqual(encode_value(True), (0x08, b"\x01"))
        self.assertEqual(encode_value(False), (0x08, b"\x00"))


class SpecialTypeEncodingTest(unittest.TestCase):
    def test_oid_must_be_24_lowercase_hex(self):
        kind, payload = encode_value({"$oid": "65a1f0c2b3d4e5f601234567"})
        self.assertEqual((kind, payload), (0x07, bytes.fromhex("65a1f0c2b3d4e5f601234567")))
        for bad in ("65A1F0C2B3D4E5F601234567", "65a1f0c2b3d4e5f60123456", "z5a1f0c2b3d4e5f601234567", 123):
            with self.assertRaises(BsonError) as ctx:
                encode_value({"$oid": bad})
            expect_error(ctx, "INVALID_OBJECTID")

    def test_date_is_signed_int64(self):
        kind, payload = encode_value({"$date": -31536000000})
        self.assertEqual(kind, 0x09)
        self.assertEqual(payload, struct.pack("<q", -31536000000))
        with self.assertRaises(BsonError) as ctx:
            encode_value({"$date": 2 ** 63})
        expect_error(ctx, "INT_OVERFLOW")
        with self.assertRaises(BsonError) as ctx:
            encode_value({"$date": "now"})
        expect_error(ctx, "INVALID_VALUE")

    def test_timestamp_fields_are_uint32(self):
        kind, payload = encode_value({"$timestamp": {"t": 1700000000, "i": 3}})
        self.assertEqual((kind, payload), (0x11, struct.pack("<II", 1700000000, 3)))
        for bad_t in (-1, 2 ** 32):
            with self.assertRaises(BsonError) as ctx:
                encode_value({"$timestamp": {"t": bad_t, "i": 0}})
            expect_error(ctx, "INT_OVERFLOW")
        with self.assertRaises(BsonError):
            encode_value({"$timestamp": {"t": 1}})

    def test_binary_subtype_validation_and_old_subtype_prefix(self):
        kind, payload = encode_value({"$binary": {"subtype": 4, "hex": "cafe"}})
        self.assertEqual(kind, 0x05)
        self.assertEqual(payload, struct.pack("<i", 2) + b"\x04" + bytes.fromhex("cafe"))
        # Subtype 0x02 (old binary) keeps the BSON 1.1 inner int32 length:
        # outer n = 4-byte inner prefix + data bytes; subtype byte is separate.
        kind, payload = encode_value({"$binary": {"subtype": 2, "hex": "010203"}})
        self.assertEqual(payload,
                         struct.pack("<i", 7) + b"\x02" + struct.pack("<i", 3) + b"\x01\x02\x03")
        for bad_subtype in (-1, 10, 0x7F, 256, "4", True):
            with self.assertRaises(BsonError) as ctx:
                encode_value({"$binary": {"subtype": bad_subtype, "hex": "00"}})
            expect_error(ctx, "INVALID_BINARY")
        for bad_hex in ("caf", "zz", 123):
            with self.assertRaises(BsonError) as ctx:
                encode_value({"$binary": {"subtype": 0, "hex": bad_hex}})
            expect_error(ctx, "INVALID_BINARY")

    def test_regex_option_validation(self):
        kind, payload = encode_value({"$regex": {"pattern": "^a$", "options": "im"}})
        self.assertEqual(kind, 0x0B)
        self.assertEqual(payload, b"^a$\x00im\x00")
        with self.assertRaises(BsonError) as ctx:
            encode_value({"$regex": {"pattern": "p", "options": "z"}})
        expect_error(ctx, "INVALID_REGEX")
        with self.assertRaises(BsonError) as ctx:
            encode_value({"$regex": {"pattern": "p", "options": "xmi"}}, strict=True)
        expect_error(ctx, "INVALID_REGEX")
        with self.assertRaises(BsonError) as ctx:
            encode_value({"$regex": {"pattern": "p", "options": "iix"}}, strict=True)
        expect_error(ctx, "INVALID_REGEX")
        # Non-strict mode accepts unsorted/duplicated options on the wire.
        encode_value({"$regex": {"pattern": "p", "options": "xmi"}}, strict=False)


class StringAndKeyValidationTest(unittest.TestCase):
    def test_embedded_nul_in_string_is_rejected(self):
        with self.assertRaises(BsonError) as ctx:
            encode_document({"s": "a\x00b"})
        expect_error(ctx, "INVALID_STRING")

    def test_embedded_nul_in_key_is_invalid_cstring(self):
        with self.assertRaises(BsonError) as ctx:
            encode_document({"a\x00b": 1})
        expect_error(ctx, "INVALID_CSTRING")

    def test_non_finite_double_is_rejected(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(BsonError) as ctx:
                encode_document({"d": bad})
            expect_error(ctx, "INVALID_DOUBLE")

    def test_unsupported_python_value(self):
        with self.assertRaises(BsonError) as ctx:
            encode_document({"x": object()})
        expect_error(ctx, "INVALID_VALUE")


class DepthAndDuplicateEncodingTest(unittest.TestCase):
    def test_depth_limit_enforced_on_encode(self):
        value = {"l1": {"l2": [{"l4": 1}]}}  # depths 1..4
        self.assertTrue(encode_document(value, max_depth=4))
        with self.assertRaises(BsonError) as ctx:
            encode_document(value, max_depth=3)
        expect_error(ctx, "MAX_DEPTH_EXCEEDED")

    def test_strict_duplicate_key_on_encode_path(self):
        # Python mappings cannot represent duplicate keys, so encoding never
        # emits them; strict mode must still accept ordinary unique keys.
        self.assertTrue(encode_document({"a": 1, "b": 2}, strict=True))


class DecodeGuardTest(unittest.TestCase):
    def test_truncated_inputs(self):
        # Fewer bytes than the declared top-level length.
        with self.assertRaises(BsonError) as ctx:
            decode_hex("0c000000")
        expect_error(ctx, "TRUNCATED_INPUT")
        # Fewer than four bytes cannot even carry a length.
        with self.assertRaises(BsonError) as ctx:
            decode_hex("0c00")
        expect_error(ctx, "TRUNCATED_INPUT")
        # Truncated element payload (int32 declares but lacks 4 bytes).
        with self.assertRaises(BsonError) as ctx:
            decode_hex("0a000000106100010000")
        expect_error(ctx, "TRUNCATED_INPUT")

    def test_trailing_bytes(self):
        with self.assertRaises(BsonError) as ctx:
            decode_hex("0c000000106100010000000000")
        expect_error(ctx, "TRAILING_BYTES")

    def test_length_and_terminator_mismatches(self):
        # Declared length below the 5-byte document minimum.
        with self.assertRaises(BsonError) as ctx:
            decode_hex("0400000000")
        expect_error(ctx, "LENGTH_MISMATCH")
        # Document not terminated by 0x00.
        with self.assertRaises(BsonError) as ctx:
            decode_hex("0500000001")
        expect_error(ctx, "LENGTH_MISMATCH")
        # String length 0 is illegal (the terminator alone requires length 1).
        # layout: int32 doc size | 0x02 | cstring "s\0" | int32 str length ...
        raw = bytearray.fromhex(encode_hex({"s": "x"}))
        str_len_offset = 4 + 1 + 2
        struct.pack_into("<i", raw, str_len_offset, 0)
        with self.assertRaises(BsonError) as ctx:
            decode_document(bytes(raw))
        expect_error(ctx, "LENGTH_MISMATCH")
        # String missing its trailing NUL: flip the terminator byte while
        # keeping the declared string length intact.
        good = bytearray.fromhex(encode_hex({"note": "ab"}))
        good[-2] = 0x01  # was the string NUL; document terminator remains
        with self.assertRaises(BsonError) as ctx:
            decode_document(bytes(good))
        expect_error(ctx, "LENGTH_MISMATCH")

    def test_string_embedded_nul_and_bad_utf8(self):
        with self.assertRaises(BsonError) as ctx:
            decode_hex("13000000026e6f746500040000006100620000")
        expect_error(ctx, "INVALID_STRING")
        # Invalid UTF-8 inside a string.
        bad = encode_hex({"s": "ok"})
        raw = bytearray.fromhex(bad)
        raw[-3] = 0xFF
        with self.assertRaises(BsonError) as ctx:
            decode_document(bytes(raw))
        expect_error(ctx, "INVALID_STRING")

    def test_invalid_boolean_byte(self):
        with self.assertRaises(BsonError) as ctx:
            decode_hex("0a000000086f6b000200")
        expect_error(ctx, "INVALID_BOOL")

    def test_duplicate_key_only_in_strict_mode(self):
        dup_hex = "13000000106100010000001061000200000000"
        with self.assertRaises(BsonError) as ctx:
            decode_hex(dup_hex, strict=True)
        expect_error(ctx, "DUPLICATE_KEY")
        self.assertEqual(decode_hex(dup_hex, strict=False), {"a": 2})

    def test_array_keys_must_be_canonical(self):
        with self.assertRaises(BsonError) as ctx:
            decode_hex("1c000000047873001300000010300001000000103200020000000000")
        expect_error(ctx, "INVALID_ARRAY_KEYS")
        good = encode_hex({"xs": [1, 2]})
        self.assertEqual(decode_hex(good), {"xs": [1, 2]})

    def test_old_binary_inner_length_mismatch(self):
        with self.assertRaises(BsonError) as ctx:
            decode_hex("1400000005620007000000020200000001020300")
        expect_error(ctx, "LENGTH_MISMATCH")
        # A well-formed old binary (inner length equals payload minus prefix).
        good = encode_hex({"b": {"$binary": {"subtype": 2, "hex": "010203"}}})
        self.assertEqual(decode_hex(good),
                         {"b": {"$binary": {"subtype": 2, "hex": "010203"}}})

    def test_reserved_binary_subtype_rejected_on_decode(self):
        # subtype 0x0A sits in the reserved 0x0A-0x7F gap.
        raw = encode_hex({"b": {"$binary": {"subtype": 0, "hex": "00"}}})
        raw = bytearray.fromhex(raw)
        raw[11] = 0x0A
        with self.assertRaises(BsonError) as ctx:
            decode_document(bytes(raw))
        expect_error(ctx, "INVALID_BINARY")

    def test_date_decodes_as_signed_int64(self):
        out = decode_hex("1d000000117473000900000000f1536509617400ffffffffffffffff00")
        self.assertEqual(out["at"], {"$date": -1})
        self.assertEqual(out["ts"], {"$timestamp": {"t": 9, "i": 1700000000}})

    def test_unknown_types_rejected(self):
        # 0x13 is decimal128, intentionally unsupported per README.
        with self.assertRaises(BsonError) as ctx:
            decode_hex("180000001364000000000000000000000000000000000000")
        expect_error(ctx, "UNKNOWN_TYPE")

    def test_non_finite_double_rejected_on_decode(self):
        raw = bytearray.fromhex(encode_hex({"d": 1.0}))
        # layout: int32 size | 0x01 | cstring "d\0" | double payload
        double_offset = 4 + 1 + 2
        struct.pack_into("<d", raw, double_offset, float("inf"))
        with self.assertRaises(BsonError) as ctx:
            decode_document(bytes(raw))
        expect_error(ctx, "INVALID_DOUBLE")

    def test_regex_options_normalized_on_decode(self):
        hex_text = encode_hex({"r": {"$regex": {"pattern": "p", "options": "xxm"}}})
        out = decode_hex(hex_text)
        self.assertEqual(out, {"r": {"$regex": {"pattern": "p", "options": "mx"}}})
        with self.assertRaises(BsonError) as ctx:
            decode_hex(hex_text, strict=True)
        expect_error(ctx, "INVALID_REGEX")
        # Illegal option character is rejected on decode even outside strict
        # mode; build the wire bytes directly since the encoder rejects them.
        bad = encode_hex({"r": {"$regex": {"pattern": "p", "options": "m"}}})
        raw = bytearray.fromhex(bad)
        raw[-2] = ord("z")
        with self.assertRaises(BsonError) as ctx:
            decode_document(bytes(raw))
        expect_error(ctx, "INVALID_REGEX")

    def test_depth_limit_enforced_on_decode(self):
        # Five-level document (depth 1..5), exactly the strict fixture bytes.
        deep = "250000000361001d000000036200150000000463000d000000033000050000000000000000"
        wire = bytes.fromhex(deep)
        self.assertEqual(struct.unpack_from("<i", wire, 0)[0], len(wire))
        # The full five-level document decodes when the limit allows it.
        self.assertEqual(decode_hex(deep, max_depth=5),
                         {"a": {"b": {"c": [{}]}}})
        with self.assertRaises(BsonError) as ctx:
            decode_hex(deep, max_depth=4)
        expect_error(ctx, "MAX_DEPTH_EXCEEDED")
        # A truncated deep document still reports truncation, not depth.
        with self.assertRaises(BsonError) as ctx:
            decode_hex(deep[:-2], max_depth=100)
        expect_error(ctx, "TRUNCATED_INPUT")

    def test_cstring_without_terminator_is_truncated(self):
        raw = bytearray.fromhex(encode_hex({"a": 1}))
        raw = raw[:-1]  # drop document terminator; key cstring still ends
        struct.pack_into("<i", raw, 0, len(raw))
        with self.assertRaises(BsonError) as ctx:
            decode_document(bytes(raw))
        self.assertIn(ctx.exception.code, {"TRUNCATED_INPUT", "LENGTH_MISMATCH"})


    def test_only_subtype_2_uses_legacy_prefix(self):
        # Subtypes other than 0x02 use the plain layout: n + subtype + data.
        for subtype in (0x00, 0x03, 0x04, 0x80):
            kind, payload = encode_value(
                {"$binary": {"subtype": subtype, "hex": "0102"}})
            self.assertEqual(
                payload,
                struct.pack("<i", 2) + bytes([subtype]) + b"\x01\x02")
        # And an empty binary is encoded without any data bytes.
        kind, payload = encode_value(
            {"$binary": {"subtype": 0, "hex": ""}})
        self.assertEqual(payload, struct.pack("<i", 0) + b"\x00")

    def test_nested_document_declaring_oversize_is_truncated(self):
        # Embedded document's int32 size reaches past the enclosing buffer.
        raw = bytearray.fromhex(encode_hex({"x": {"a": 1}}))
        struct.pack_into("<i", raw, 8, 255)
        with self.assertRaises(BsonError) as ctx:
            decode_document(bytes(raw))
        expect_error(ctx, "TRUNCATED_INPUT")

    def test_depth_one_allows_only_flat_documents(self):
        self.assertEqual(decode_document(encode_document({"a": 1}),
                                         max_depth=1), {"a": 1})
        nested = encode_document({"a": {"b": 1}})
        with self.assertRaises(BsonError) as ctx:
            decode_document(nested, max_depth=1)
        expect_error(ctx, "MAX_DEPTH_EXCEEDED")

    def test_empty_document_round_trip(self):
        self.assertEqual(decode_document(encode_document({})), {})


class RoundTripTest(unittest.TestCase):
    def test_all_supported_types_round_trip(self):
        doc = {
            "i": -5,
            "big": 3000000000,
            "f": 0.25,
            "b": True,
            "n": None,
            "s": "héllo",
            "sub": {"k": [1, "two", False, None]},
            "oid": {"$oid": "65a1f0c2b3d4e5f601234567"},
            "bin": {"$binary": {"subtype": 0, "hex": "deadbeef"}},
            "old": {"$binary": {"subtype": 2, "hex": "010203"}},
            "when": {"$date": -31536000000},
            "ts": {"$timestamp": {"t": 4294967295, "i": 7}},
            "rx": {"$regex": {"pattern": "^x$", "options": "im"}},
        }
        self.assertEqual(decode_document(encode_document(doc)), doc)


class FixtureReplayTest(unittest.TestCase):
    def test_strict_fixture_matches_expected_outcomes(self):
        expected = {
            "enc-ints": (True, None),
            "enc-overflow": (False, "INT_OVERFLOW"),
            "enc-special": (False, "INVALID_REGEX"),
            "enc-uuid-short": (True, None),
            "enc-key-nul": (False, "INVALID_CSTRING"),
            "enc-deep": (True, None),
            "dec-array-gap": (False, "INVALID_ARRAY_KEYS"),
            "dec-bool-2": (False, "INVALID_BOOL"),
            "dec-dup": (False, "DUPLICATE_KEY"),
            "dec-string-nul": (False, "INVALID_STRING"),
            "dec-old-binary": (False, "LENGTH_MISMATCH"),
            "dec-timestamp-date": (True, None),
            "dec-decimal128": (False, "UNKNOWN_TYPE"),
            "dec-trailing": (False, "TRAILING_BYTES"),
            "dec-deep": (False, "MAX_DEPTH_EXCEEDED"),
        }
        report = load("strict_bsonwire.json")
        self.assertTrue(report["valid"])
        self.assertEqual(len(report["results"]), len(expected))
        for result in report["results"]:
            ok, error = expected[result["id"]]
            self.assertEqual(result["ok"], ok, result["id"])
            if ok:
                self.assertNotIn("error", result)
            else:
                self.assertEqual(result["error"], error, result["id"])

    def test_enc_ints_exact_wire_bytes(self):
        result = next(r for r in load("strict_bsonwire.json")["results"]
                      if r["id"] == "enc-ints")
        self.assertEqual(
            result["hex"],
            "3a000000106c6f0000000080126869000000008000000000126e656700"
            "ffffff7fffffffff086f6e000101726174696f00000000000000d03f00",
        )

    def test_run_case_never_raises_on_bad_case(self):
        result = run_case({"id": "x", "op": "decode", "hex": "0c000000"})
        self.assertEqual(result, {"id": "x", "ok": False, "error": "TRUNCATED_INPUT"})


class SchemaValidationTest(unittest.TestCase):
    def base_payload(self):
        return {"name": "t", "cases": [{"id": "c1", "op": "encode", "value": {}}]}

    def test_options_validation(self):
        payload = self.base_payload()
        payload["options"] = {"strict": "yes"}
        with self.assertRaises(SchemaError):
            evaluate_case(payload)
        payload["options"] = {"max_depth": 0}
        with self.assertRaises(SchemaError):
            evaluate_case(payload)
        payload["options"] = {"max_depth": 101}
        with self.assertRaises(SchemaError):
            evaluate_case(payload)
        payload["options"] = {"max_depth": 1, "strict": False}
        self.assertTrue(evaluate_case(payload)["valid"])

    def test_case_id_rules(self):
        payload = self.base_payload()
        payload["cases"][0]["id"] = ""
        with self.assertRaises(SchemaError):
            evaluate_case(payload)
        payload = self.base_payload()
        payload["cases"].append(dict(payload["cases"][0]))
        with self.assertRaises(SchemaError):
            evaluate_case(payload)

    def test_decode_hex_must_be_even_valid_hex(self):
        payload = {"name": "t", "cases": [{"id": "d", "op": "decode", "hex": "abc"}]}
        with self.assertRaises(SchemaError):
            evaluate_case(payload)
        payload["cases"][0]["hex"] = "zz"
        with self.assertRaises(SchemaError):
            evaluate_case(payload)

    def test_encode_value_must_be_document(self):
        payload = {"name": "t", "cases": [{"id": "e", "op": "encode", "value": []}]}
        with self.assertRaises(SchemaError):
            evaluate_case(payload)


if __name__ == "__main__":
    unittest.main()
