"""Unit tests for the RFC 9562 uuidkit codec / ops chain.

Covers strict multi-form parsing and rejection, Nil/Max special values,
variant/version bit layout, v1/v6/v7 time extraction and lossless
conversion, MD5/SHA-1 deterministic derivation (cross-checked against the
stdlib ``uuid`` module), and strict/non-strict v6/v7 monotonic batches.
"""
import json
import subprocess
import sys
import unittest
import uuid as stdlib_uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # allow `python3 tests/test_uuidkit.py`
    sys.path.insert(0, str(ROOT))

from uuidkit import (
    NAMESPACES,
    UuidError,
    check_monotonic_batch,
    derive_named_uuid,
    evaluate_case,
    inspect_uuid,
    parse_uuid,
    v1_to_v6,
    v6_to_v1,
)
from uuidkit.codec import GREGORIAN_OFFSET_100NS, canonical_hex, reorder_timestamp_bytes

V1 = "c232ab00-9414-11ec-b3c8-9f6bdeced846"
V6 = "1ec9414c-232a-6b00-b3c8-9f6bdeced846"
V7S = "017f22e2-79b0-7cc3-98c4-dc0c0c07398f"
V7A = "017f22e2-79b0-7002-8000-000000000001"
V7B = "017f22e2-79b0-7001-8000-000000000009"
V7C1 = "017f22e2-79b0-7001-8000-000000000001"
V7C2 = "017f22e2-7d98-7002-8000-000000000002"

DERIVE_V3_DNS_WWW = "5df41881-3aed-3515-88a7-2f4a814cf09e"
DERIVE_V5_DNS_WWW = "2ed6657d-e927-568b-95e1-2665a8aea6a2"


def crafted_uuid(version=None, b8=0x80, fill=0x11):
    """Build a canonical UUID with controlled version nibble / byte 8."""
    raw = bytearray(b"\x11" * 16) if fill is None else bytearray([fill]) * 16
    if version is not None:
        raw[6] = (version << 4) | (raw[6] & 0x0F)
    raw[8] = b8
    return canonical_hex(bytes(raw))


def encode_v1_raw(timestamp_100ns, tail=b"\x80\x00\x9f\x6b\xde\xce\xd8\x46"):
    """Encode a 60-bit Gregorian timestamp into a v1-layout 16-byte value."""
    raw = bytearray(16)
    raw[0:4] = (timestamp_100ns & 0xFFFFFFFF).to_bytes(4, "big")
    raw[4:6] = ((timestamp_100ns >> 32) & 0xFFFF).to_bytes(2, "big")
    time_hi = (timestamp_100ns >> 48) & 0x0FFF
    raw[6] = (1 << 4) | (time_hi >> 8)
    raw[7] = time_hi & 0xFF
    raw[8:16] = tail
    return bytes(raw)


class BasicUuidKitTest(unittest.TestCase):
    def test_basic_inspect_v4(self):
        case = json.loads((ROOT / "fixtures/basic_uuid.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["variant"], "rfc9562")
        self.assertEqual(r0["version"], 4)
        self.assertEqual(r0["canonical"], "f47ac10b-58cc-4372-a567-0e02b2c3d479")

    def test_basic_monotonic_v7_batch(self):
        case = json.loads((ROOT / "fixtures/basic_uuid.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r2 = report["results"][2]
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["is_monotonic"])
        self.assertEqual(r2["span_ms"], 1000)


class ParsingFormatsTest(unittest.TestCase):
    def test_hyphenated_lower_and_upper_normalize(self):
        info = inspect_uuid("f47ac10b-58cc-4372-a567-0e02b2c3d479")
        self.assertTrue(info["ok"])
        self.assertEqual(info["input_format"], "hyphenated")
        self.assertEqual(info["canonical"], "f47ac10b-58cc-4372-a567-0e02b2c3d479")
        self.assertEqual(info["hex"], "f47ac10b58cc4372a5670e02b2c3d479")

        upper = inspect_uuid("F47AC10B-58CC-4372-A567-0E02B2C3D479")
        self.assertEqual(upper["input_format"], "hyphenated")
        self.assertEqual(upper["canonical"], info["canonical"])
        self.assertEqual(upper["hex"], info["hex"])

    def test_compact_32_hex_form(self):
        info = inspect_uuid("017F22E279B07CC398C4DC0C0C07398F")
        self.assertTrue(info["ok"])
        self.assertEqual(info["input_format"], "compact")
        self.assertEqual(info["canonical"], V7S)
        self.assertEqual(info["hex"], V7S.replace("-", ""))
        raw, fmt = parse_uuid("017f22e279b07cc398c4dc0c0c07398f")
        self.assertEqual(fmt, "compact")
        self.assertEqual(raw.hex(), V7S.replace("-", ""))

    def test_urn_prefix_case_insensitive(self):
        for text in (
            "urn:uuid:f47ac10b-58cc-4372-a567-0e02b2c3d479",
            "URN:UUID:F47AC10B-58CC-4372-A567-0E02B2C3D479",
            "Urn:Uuid:f47ac10b-58cc-4372-a567-0e02b2c3d479",
        ):
            info = inspect_uuid(text)
            self.assertTrue(info["ok"], text)
            self.assertEqual(info["input_format"], "urn", text)
            self.assertEqual(info["canonical"], "f47ac10b-58cc-4372-a567-0e02b2c3d479")

    def test_parse_uuid_non_string_raises(self):
        with self.assertRaises(UuidError):
            parse_uuid(12345)  # type: ignore[arg-type]
        with self.assertRaises(UuidError):
            inspect_uuid(None)  # type: ignore[arg-type]

    def test_reject_braces(self):
        info = inspect_uuid("{f47ac10b-58cc-4372-a567-0e02b2c3d479}")
        self.assertFalse(info["ok"])
        self.assertIsNone(info["canonical"])
        raw, fmt = parse_uuid("{f47ac10b-58cc-4372-a567-0e02b2c3d479}")
        self.assertIsNone(raw)
        self.assertIsNone(fmt)

    def test_reject_malformed_strings(self):
        bad_values = [
            "f47ac10b-58cc-4372-a567-0e02b2c3d47",       # last segment 11 hex
            "f47ac10b-58cc-4372-a567-0e02b2c3d4790",     # last segment 13 hex
            "f47ac10b-58cc-4372-a56-0e02b2c3d479",       # segment 4 too short
            "f47ac10b-58cc-4372-a567-0e02b2c3d4",        # last segment 10
            "f47ac10-58cc-4372-a567-0e02b2c3d479",       # first segment 7
            "f47ac10bb-58cc-4372-a567-0e02b2c3d4790",    # first segment 9
            "g47ac10b-58cc-4372-a567-0e02b2c3d479",      # illegal char g
            "f47ac10b-58cc-4372-a567-0e02b2c3d47G",      # illegal char G
            "f47ac10b-58cc-4372-a567-0e02b2c3d479\x00",  # NUL suffix
            " f47ac10b-58cc-4372-a567-0e02b2c3d479",     # leading space
            "f47ac10b-58cc-4372-a567-0e02b2c3d479 ",     # trailing space
            "f47ac10b 58cc-4372-a567-0e02b2c3d479",      # space instead of hyphen
            "f47ac10b-58cc-4372-a567_0e02b2c3d479",      # underscore separator
            "urn:uuid:017f22e279b07cc398c4dc0c0c07398f",  # URN + compact body
            "urn:uuid:f47ac10b-58cc-4372-a567-0e02b2c3d47",  # URN + short body
            "urn:uuid:f47ac10b-58cc-4372-a567-0e02b2c3d479x",  # trailing char
            "urn:uuid:",
            "a" * 31,                         # 31 compact hex digits
            "a" * 33,                         # 33 compact hex digits
            "",
            "not-a-uuid",
            "------------ ---- ---- ------------",
        ]
        for bad in bad_values:
            info = inspect_uuid(bad)
            self.assertFalse(info["ok"], msg=f"should reject {bad!r}")
            self.assertIsNone(info["input_format"], msg=bad)
            self.assertIsNone(info["canonical"], msg=bad)
            self.assertFalse(info["rfc9562_valid"], msg=bad)
            raw, fmt = parse_uuid(bad)
            self.assertIsNone(raw, msg=bad)
            self.assertIsNone(fmt, msg=bad)


class SpecialValuesTest(unittest.TestCase):
    def test_nil_uuid(self):
        for text in (
            "00000000-0000-0000-0000-000000000000",
            "0" * 32,
            "urn:uuid:00000000-0000-0000-0000-000000000000",
            "{00000000-0000-0000-0000-000000000000}",  # braces still rejected
        ):
            if text.startswith("{"):
                self.assertFalse(inspect_uuid(text)["ok"])
                continue
            info = inspect_uuid(text)
            self.assertTrue(info["ok"], text)
            self.assertEqual(info["special"], "nil", text)
            self.assertEqual(info["variant"], "nil", text)
            self.assertEqual(info["version"], 0, text)
            self.assertTrue(info["rfc9562_valid"], text)
            self.assertIsNone(info["fields"], text)
            self.assertEqual(info["canonical"], "00000000-0000-0000-0000-000000000000")
            self.assertEqual(info["hex"], "0" * 32)

    def test_max_uuid(self):
        info = inspect_uuid("FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF")
        self.assertTrue(info["ok"])
        self.assertEqual(info["special"], "max")
        self.assertEqual(info["variant"], "max")
        self.assertEqual(info["version"], 15)
        self.assertTrue(info["rfc9562_valid"])
        self.assertIsNone(info["fields"])
        self.assertEqual(info["canonical"], "ffffffff-ffff-ffff-ffff-ffffffffffff")
        self.assertEqual(info["hex"], "f" * 32)

        compact_max = inspect_uuid("f" * 32)
        self.assertEqual(compact_max["special"], "max")
        self.assertEqual(compact_max["variant"], "max")


class VariantAndVersionTest(unittest.TestCase):
    def test_variant_classes_from_fixture_values(self):
        cases = [
            ("550e8400-e29b-41d4-7716-446655440000", "ncs"),
            ("550e8400-e29b-41d4-a716-446655440000", "rfc9562"),
            ("550e8400-e29b-41d4-c716-446655440000", "microsoft"),
            ("550e8400-e29b-41d4-e716-446655440000", "future"),
        ]
        for value, expected in cases:
            info = inspect_uuid(value)
            self.assertTrue(info["ok"], value)
            self.assertEqual(info["variant"], expected, value)
            if expected != "rfc9562":
                self.assertIsNone(info["version"], value)
                self.assertFalse(info["rfc9562_valid"], value)
                self.assertIsNone(info["fields"], value)

    def test_variant_bit_boundaries(self):
        for b8, expected in [
            (0x00, "ncs"), (0x01, "ncs"), (0x7F, "ncs"),
            (0x80, "rfc9562"), (0x98, "rfc9562"), (0xA5, "rfc9562"), (0xBF, "rfc9562"),
            (0xC0, "microsoft"), (0xC7, "microsoft"), (0xDF, "microsoft"),
            (0xE0, "future"), (0xE7, "future"), (0xEF, "future"), (0xFE, "future"),
        ]:
            info = inspect_uuid(crafted_uuid(version=4, b8=b8))
            self.assertEqual(info["variant"], expected, f"b8=0x{b8:02x}")
            self.assertTrue(info["ok"])

    def test_rfc9562_version_nibble_validation(self):
        for version in (1, 3, 4, 5, 6, 7, 8):
            info = inspect_uuid(crafted_uuid(version=version, b8=0x80))
            self.assertEqual(info["variant"], "rfc9562")
            self.assertEqual(info["version"], version)
            self.assertTrue(info["rfc9562_valid"], f"v{version}")

        for version in (0, 2, 9, 10, 11, 12, 13, 14, 15):
            info = inspect_uuid(crafted_uuid(version=version, b8=0x80))
            self.assertEqual(info["version"], version)
            self.assertFalse(info["rfc9562_valid"], f"v{version}")
            self.assertIsNone(info["fields"])

    def test_known_standard_uuids(self):
        info = inspect_uuid("f47ac10b-58cc-4372-a567-0e02b2c3d479")
        self.assertEqual((info["variant"], info["version"]), ("rfc9562", 4))
        self.assertTrue(info["rfc9562_valid"])


class TimeExtractionTest(unittest.TestCase):
    def test_v1_fields_layout(self):
        fields = inspect_uuid(V1)["fields"]
        self.assertEqual(fields, {
            "time_low": 0xC232AB00,
            "time_mid": 0x9414,
            "time_hi": 0x1EC,
            "timestamp_100ns": 138648505420000000,
            "unix_ms": 1645557742000,
            "utc_iso": "2022-02-22T19:22:22.0000000Z",
            "clock_seq": 0x33C8,
            "node": "9f6bdeced846",
        })

    def test_v6_fields_reordered_layout(self):
        fields = inspect_uuid(V6)["fields"]
        self.assertEqual(fields["time_high"], 0x1EC9414C)
        self.assertEqual(fields["time_mid"], 0x232A)
        self.assertEqual(fields["time_low"], 0x0B00)
        self.assertEqual(fields["timestamp_100ns"], 138648505420000000)
        self.assertEqual(fields["unix_ms"], 1645557742000)
        self.assertEqual(fields["utc_iso"], "2022-02-22T19:22:22.0000000Z")
        self.assertEqual(fields["clock_seq"], 0x33C8)
        self.assertEqual(fields["node"], "9f6bdeced846")

    def test_v7_fields_layout(self):
        fields = inspect_uuid(V7S)["fields"]
        self.assertEqual(fields, {
            "unix_ts_ms": 1645557742000,
            "utc_iso": "2022-02-22T19:22:22.000Z",
            "rand_a": 0xCC3,
            "rand_b_hex": "18c4dc0c0c07398f",
        })

    def test_gregorian_epoch_boundary_v1(self):
        raw = encode_v1_raw(GREGORIAN_OFFSET_100NS)
        info = inspect_uuid(canonical_hex(raw))
        self.assertEqual(info["version"], 1)
        self.assertEqual(info["fields"]["unix_ms"], 0)
        self.assertEqual(info["fields"]["utc_iso"], "1970-01-01T00:00:00.0000000Z")

    def test_unix_epoch_boundary_v7(self):
        info = inspect_uuid("00000000-0000-7000-8000-000000000000")
        self.assertEqual(info["version"], 7)
        self.assertEqual(info["fields"]["unix_ts_ms"], 0)
        self.assertEqual(info["fields"]["utc_iso"], "1970-01-01T00:00:00.000Z")

    def test_v3_v4_v5_v8_have_no_time_fields(self):
        for value in (
            DERIVE_V3_DNS_WWW,
            "f47ac10b-58cc-4372-a567-0e02b2c3d479",  # v4
            DERIVE_V5_DNS_WWW,
            crafted_uuid(version=8, b8=0x80),
        ):
            info = inspect_uuid(value)
            self.assertTrue(info["rfc9562_valid"], value)
            self.assertIsNone(info["fields"], value)


class ConversionTest(unittest.TestCase):
    def test_v1_to_v6_fixture_vector(self):
        result = v1_to_v6(V1)
        self.assertTrue(result["ok"], result)
        self.assertIsNone(result["reason"])
        self.assertEqual(result["source_canonical"], V1)
        self.assertEqual(result["target_canonical"], V6)
        self.assertEqual(result["target_hex"], V6.replace("-", ""))
        self.assertTrue(result["roundtrip_ok"])

        source_raw = bytes.fromhex(inspect_uuid(V1)["hex"])
        target_raw = bytes.fromhex(result["target_hex"])
        self.assertEqual(target_raw[8:16], source_raw[8:16])  # variant/clock/node
        self.assertEqual(source_raw[6] >> 4, 1)
        self.assertEqual(target_raw[6] >> 4, 6)

    def test_v6_to_v1_fixture_vector(self):
        result = v6_to_v1(V6)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["target_canonical"], V1)
        self.assertTrue(result["roundtrip_ok"])

        back = v6_to_v1(v1_to_v6(V1)["target_canonical"])
        self.assertEqual(back["target_canonical"], V1)
        self.assertTrue(back["roundtrip_ok"])

    def test_conversion_is_lossless_over_many_timestamps(self):
        ticks_values = [
            0,
            1,
            GREGORIAN_OFFSET_100NS,
            GREGORIAN_OFFSET_100NS + 10_000,
            138648505420000000,
            (1 << 60) - 1,
        ]
        for ticks in ticks_values:
            v1_text = canonical_hex(encode_v1_raw(ticks))
            to_v6 = v1_to_v6(v1_text)
            self.assertTrue(to_v6["ok"], ticks)
            self.assertTrue(to_v6["roundtrip_ok"], ticks)
            v6_text = to_v6["target_canonical"]
            self.assertEqual(inspect_uuid(v6_text)["fields"]["timestamp_100ns"], ticks)
            back = v6_to_v1(v6_text)
            self.assertTrue(back["ok"], ticks)
            self.assertEqual(back["target_canonical"], v1_text)
            self.assertTrue(back["roundtrip_ok"], ticks)

    def test_conversion_rejects_invalid_syntax(self):
        for text in ("{c232ab00-9414-11ec-b3c8-9f6bdeced846}", "not-a-uuid", ""):
            for fn in (v1_to_v6, v6_to_v1):
                result = fn(text)
                self.assertFalse(result["ok"])
                self.assertEqual(result["reason"], "invalid_syntax")
                self.assertFalse(result["roundtrip_ok"])
                self.assertIsNone(result["target_canonical"])

    def test_conversion_rejects_version_mismatch(self):
        mismatch_cases = [
            (v1_to_v6, "f47ac10b-58cc-4372-a567-0e02b2c3d479"),  # v4
            (v1_to_v6, V6),                                      # already v6
            (v1_to_v6, "00000000-0000-0000-0000-000000000000"),  # nil
            (v1_to_v6, "550e8400-e29b-41d4-7716-446655440000"),  # ncs variant
            (v6_to_v1, V1),                                      # v1
            (v6_to_v1, "ffffffff-ffff-ffff-ffff-ffffffffffff"),  # max
            (v6_to_v1, "550e8400-e29b-41d4-c716-446655440000"),  # microsoft
        ]
        for fn, text in mismatch_cases:
            result = fn(text)
            self.assertFalse(result["ok"], (fn.__name__, text))
            self.assertEqual(result["reason"], "version_mismatch", (fn.__name__, text))
            self.assertEqual(result["source_canonical"], inspect_uuid(text)["canonical"])


class DerivationTest(unittest.TestCase):
    def test_known_vectors(self):
        v3 = derive_named_uuid(3, "DNS", "www.example.com")
        self.assertEqual(v3["version"], 3)
        self.assertEqual(v3["namespace_canonical"], NAMESPACES["dns"])
        self.assertEqual(v3["canonical"], DERIVE_V3_DNS_WWW)
        self.assertEqual(v3["hex"], DERIVE_V3_DNS_WWW.replace("-", ""))

        v5 = derive_named_uuid(5, "DNS", "www.example.com")
        self.assertEqual(v5["version"], 5)
        self.assertEqual(v5["canonical"], DERIVE_V5_DNS_WWW)
        self.assertEqual(v5["hex"], DERIVE_V5_DNS_WWW.replace("-", ""))

    def test_matches_stdlib_for_all_standard_namespaces(self):
        stdlib_ns = {
            "dns": stdlib_uuid.NAMESPACE_DNS,
            "url": stdlib_uuid.NAMESPACE_URL,
            "oid": stdlib_uuid.NAMESPACE_OID,
            "x500": stdlib_uuid.NAMESPACE_X500,
        }
        names = ["", "a", "www.example.com", "https://example.org/path", "嵌套名称/ünïcödé"]
        for alias, ns_uuid in stdlib_ns.items():
            for version, stdlib_fn in ((3, stdlib_uuid.uuid3), (5, stdlib_uuid.uuid5)):
                for name in names:
                    got = derive_named_uuid(version, alias.upper(), name)
                    self.assertEqual(
                        got["canonical"], str(stdlib_fn(ns_uuid, name)),
                        (alias, version, name),
                    )
                    info = inspect_uuid(got["canonical"])
                    self.assertEqual(info["version"], version)
                    self.assertEqual(info["variant"], "rfc9562")
                    self.assertTrue(info["rfc9562_valid"])

    def test_namespace_alias_case_insensitive_and_deterministic(self):
        outputs = {
            derive_named_uuid(5, alias, "node-1")["canonical"]
            for alias in ("DNS", "dns", "Dns")
        }
        self.assertEqual(len(outputs), 1)
        first = derive_named_uuid(3, "URL", "same")
        second = derive_named_uuid(3, "url", "same")
        self.assertEqual(first["canonical"], second["canonical"])
        self.assertNotEqual(
            derive_named_uuid(3, "DNS", "a")["canonical"],
            derive_named_uuid(3, "DNS", "b")["canonical"],
        )

    def test_custom_uuid_namespace_forms(self):
        custom = "12345678-1234-5678-9abc-def012345678"
        expected_v3 = str(stdlib_uuid.uuid3(stdlib_uuid.UUID(custom), "order-42"))
        expected_v5 = str(stdlib_uuid.uuid5(stdlib_uuid.UUID(custom), "order-42"))

        for namespace in (custom, custom.upper(), custom.replace("-", ""),
                          f"urn:uuid:{custom}"):
            v3 = derive_named_uuid(3, namespace, "order-42")
            v5 = derive_named_uuid(5, namespace, "order-42")
            self.assertEqual(v3["namespace_canonical"], custom.lower(), namespace)
            self.assertEqual(v3["canonical"], expected_v3, namespace)
            self.assertEqual(v5["canonical"], expected_v5, namespace)

    def test_invalid_arguments_raise(self):
        with self.assertRaises(UuidError):
            derive_named_uuid(2, "DNS", "x")
        with self.assertRaises(UuidError):
            derive_named_uuid(4, "DNS", "x")
        with self.assertRaises(UuidError):
            derive_named_uuid(6, "DNS", "x")
        with self.assertRaises(UuidError):
            derive_named_uuid(True, "DNS", "x")  # bool is not a valid version
        with self.assertRaises(UuidError):
            derive_named_uuid("3", "DNS", "x")
        with self.assertRaises(UuidError):
            derive_named_uuid(3, "{not-a-uuid}", "x")
        with self.assertRaises(UuidError):
            derive_named_uuid(3, "not-a-namespace", "x")
        with self.assertRaises(UuidError):
            derive_named_uuid(3, "DNS", 123)  # type: ignore[arg-type]


class BatchMonotonicTest(unittest.TestCase):
    def test_strict_ordered_v7(self):
        result = check_monotonic_batch([V7C1, V7C2], 7, strict=True)
        self.assertTrue(result["ok"])
        self.assertIsNone(result["reason"])
        self.assertIsNone(result["bad_index"])
        self.assertTrue(result["is_monotonic"])
        self.assertEqual(result["violations"], [])
        self.assertEqual(result["span_ms"], 1000)
        self.assertEqual(result["sorted_canonical"], [V7C1, V7C2])

    def test_strict_duplicate_and_decrease_fixture_sequence(self):
        result = check_monotonic_batch([V7A, V7A, V7B], 7, strict=True)
        self.assertTrue(result["ok"])
        self.assertFalse(result["is_monotonic"])
        self.assertEqual(
            [(v["index"], v["kind"]) for v in result["violations"]],
            [(1, "duplicate"), (2, "out_of_order")],
        )
        dup, drop = result["violations"]
        self.assertEqual(dup["prev"], V7A)
        self.assertEqual(dup["curr"], V7A)
        self.assertEqual(drop["prev"], V7A)
        self.assertEqual(drop["curr"], V7B)
        self.assertEqual(result["sorted_canonical"], [V7B, V7A, V7A])
        self.assertEqual(result["span_ms"], 0)

    def test_non_strict_allows_equality_but_flags_decrease(self):
        equal = check_monotonic_batch([V7A, V7A], 7, strict=False)
        self.assertTrue(equal["ok"])
        self.assertTrue(equal["is_monotonic"])
        self.assertEqual(equal["violations"], [])

        decrease = check_monotonic_batch([V7A, V7B], 7, strict=False)
        self.assertFalse(decrease["is_monotonic"])
        self.assertEqual(len(decrease["violations"]), 1)
        self.assertEqual(decrease["violations"][0]["kind"], "out_of_order")
        self.assertEqual(decrease["violations"][0]["index"], 1)

    def test_strict_single_decrease(self):
        result = check_monotonic_batch([V7A, V7B], 7, strict=True)
        self.assertFalse(result["is_monotonic"])
        self.assertEqual(len(result["violations"]), 1)
        self.assertEqual(result["violations"][0]["kind"], "out_of_order")

    def test_v6_batch_ordering_and_span(self):
        t0 = GREGORIAN_OFFSET_100NS + 1645557742000 * 10_000
        t1 = t0 + 10_000  # exactly one millisecond later
        s0 = canonical_hex(reorder_timestamp_bytes(encode_v1_raw(t0), 1, 6))
        s1 = canonical_hex(reorder_timestamp_bytes(encode_v1_raw(t1), 1, 6))
        self.assertEqual(inspect_uuid(s0)["version"], 6)
        self.assertEqual(inspect_uuid(s1)["version"], 6)

        ordered = check_monotonic_batch([s0, s1], 6, strict=True)
        self.assertTrue(ordered["ok"], ordered)
        self.assertTrue(ordered["is_monotonic"])
        self.assertEqual(ordered["span_ms"], 1)
        self.assertEqual(ordered["sorted_canonical"], [s0, s1])

        reversed_batch = check_monotonic_batch([s1, s0], 6, strict=True)
        self.assertFalse(reversed_batch["is_monotonic"])
        self.assertEqual(reversed_batch["violations"][0]["kind"], "out_of_order")
        self.assertEqual(reversed_batch["sorted_canonical"], [s0, s1])

    def test_empty_batch(self):
        result = check_monotonic_batch([], 7)
        self.assertTrue(result["ok"])
        self.assertTrue(result["is_monotonic"])
        self.assertEqual(result["violations"], [])
        self.assertEqual(result["sorted_canonical"], [])
        self.assertIsNone(result["span_ms"])

    def test_element_level_failures_report_bad_index(self):
        bad_syntax = check_monotonic_batch([V7A, "{braces}"], 7)
        self.assertFalse(bad_syntax["ok"])
        self.assertEqual(bad_syntax["reason"], "invalid_syntax")
        self.assertEqual(bad_syntax["bad_index"], 1)

        wrong_version = check_monotonic_batch([V7A, V1], 7)
        self.assertFalse(wrong_version["ok"])
        self.assertEqual(wrong_version["reason"], "version_mismatch")
        self.assertEqual(wrong_version["bad_index"], 1)

        nil_element = check_monotonic_batch(
            ["00000000-0000-0000-0000-000000000000"], 7
        )
        self.assertEqual(nil_element["reason"], "version_mismatch")
        self.assertEqual(nil_element["bad_index"], 0)

        non_rfc = check_monotonic_batch(
            ["550e8400-e29b-41d4-7716-446655440000"], 7
        )
        self.assertEqual(non_rfc["reason"], "version_mismatch")
        self.assertEqual(non_rfc["bad_index"], 0)

        v6_declared_as_v7 = check_monotonic_batch([V6], 7)
        self.assertEqual(v6_declared_as_v7["reason"], "version_mismatch")

    def test_schema_errors_raise(self):
        with self.assertRaises(UuidError):
            check_monotonic_batch([V7A], 4)
        with self.assertRaises(UuidError):
            check_monotonic_batch([V7A], True)  # type: ignore[arg-type]
        with self.assertRaises(UuidError):
            check_monotonic_batch([V7A], 7, strict="yes")  # type: ignore[arg-type]
        with self.assertRaises(UuidError):
            check_monotonic_batch("not-a-list", 7)  # type: ignore[arg-type]


class EvaluateCaseContractTest(unittest.TestCase):
    def test_strict_fixture_end_to_end(self):
        case = json.loads(
            (ROOT / "fixtures/strict_rfc9562.json").read_text(encoding="utf-8")
        )
        report = evaluate_case(case)
        self.assertTrue(report["valid"], report.get("error"))
        self.assertIsNone(report["error"])
        results = report["results"]
        self.assertEqual(len(results), 14)
        json.dumps(report, ensure_ascii=False)  # fully JSON-serializable

        # 0: compact uppercase input normalises to the same v7 as op 10
        self.assertEqual(results[0]["input_format"], "compact")
        self.assertEqual(results[0]["canonical"], V7S)
        self.assertEqual(results[0]["fields"]["rand_b_hex"], "18c4dc0c0c07398f")
        # 1: URN prefix accepted
        self.assertEqual(results[1]["input_format"], "urn")
        self.assertEqual(results[1]["version"], 4)
        # 2: braces rejected at result level (case itself stays valid)
        self.assertFalse(results[2]["ok"])
        # 3/4: Nil / Max
        self.assertEqual(results[3]["special"], "nil")
        self.assertEqual(results[4]["special"], "max")
        # 5/6/7: variant classes
        self.assertEqual(results[5]["variant"], "ncs")
        self.assertEqual(results[6]["variant"], "microsoft")
        self.assertEqual(results[7]["variant"], "future")
        # 8: v1 time fields
        self.assertEqual(results[8]["fields"]["unix_ms"], 1645557742000)
        # 9: v1 -> v6 conversion
        self.assertTrue(results[9]["ok"])
        self.assertEqual(results[9]["target_canonical"], V6)
        self.assertTrue(results[9]["roundtrip_ok"])
        # 10: hyphenated v7 equals compact op 0
        self.assertEqual(results[10]["canonical"], results[0]["canonical"])
        # 11/12: deterministic derivation
        self.assertEqual(results[11]["canonical"], DERIVE_V3_DNS_WWW)
        self.assertEqual(results[12]["canonical"], DERIVE_V5_DNS_WWW)
        # 13: strict batch reports duplicate + out-of-order
        batch = results[13]
        self.assertTrue(batch["ok"])
        self.assertFalse(batch["is_monotonic"])
        self.assertEqual(len(batch["violations"]), 2)

    def test_schema_violations_return_invalid_case(self):
        negative_cases = [
            {},
            {"operations": "not-a-list"},
            {"operations": [{"op": "unknown"}]},
            {"operations": [{"op": "inspect"}]},
            {"operations": [{"op": "inspect", "value": 123}]},
            {"operations": [{"op": "convert", "value": V1, "direction": "sideways"}]},
            {"operations": [{"op": "convert", "value": 1, "direction": "v1_to_v6"}]},
            {"operations": [{"op": "derive", "version": 4, "namespace": "dns", "name": "x"}]},
            {"operations": [{"op": "derive", "version": True, "namespace": "dns", "name": "x"}]},
            {"operations": [{"op": "derive", "version": 3, "namespace": "{bad}", "name": "x"}]},
            {"operations": [{"op": "derive", "version": 3, "namespace": "dns", "name": 1}]},
            {"operations": [{"op": "check_batch", "version": 5, "values": []}]},
            {"operations": [{"op": "check_batch", "version": 7, "values": ["x"], "strict": 1}]},
            {"operations": [{"op": "check_batch", "version": 7, "values": [1]}]},
            {"operations": ["not-an-object"]},
        ]
        for case in negative_cases:
            report = evaluate_case(case)
            self.assertFalse(report["valid"], msg=f"should reject {case!r}")
            self.assertIsInstance(report["error"], str)
            self.assertTrue(report["error"])
            self.assertEqual(report["results"], [])

    def test_empty_operations_case_is_valid(self):
        report = evaluate_case({"name": "empty", "operations": []})
        self.assertTrue(report["valid"])
        self.assertEqual(report["name"], "empty")
        self.assertEqual(report["results"], [])


class CliAcceptanceTest(unittest.TestCase):
    def test_strict_fixture_command_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, "-B", "uuid_check.py", "fixtures/strict_rfc9562.json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["name"], "strict_rfc9562")
        self.assertTrue(report["valid"], report.get("error"))
        self.assertEqual(len(report["results"]), 14)
        # The brace rejection must be visible in the CLI JSON stream.
        self.assertFalse(report["results"][2]["ok"])

    def test_both_fixtures_together_exit_zero(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "uuid_check.py",
                "fixtures/basic_uuid.json",
                "fixtures/strict_rfc9562.json",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports], ["basic_uuid", "strict_rfc9562"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_missing_arguments_exit_code_two(self):
        proc = subprocess.run(
            [sys.executable, "-B", "uuid_check.py"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
