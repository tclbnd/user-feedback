import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Allow ``import mqttwire`` whether the suite is launched via discovery,
# ``python -m unittest`` or directly as ``python tests/test_mqttwire.py``.
sys.path.insert(0, str(ROOT))

from mqttwire.codec import (  # noqa: E402
    decode_packet,
    match_topic,
    validate_filter,
)


def vbi(value):
    """Encode an integer as an MQTT Variable Byte Integer (minimal form)."""
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def frame(packet_type, flags, body=b""):
    """Build a complete MQTT frame: fixed header + minimal VBI + body."""
    return bytes([(packet_type << 4) | (flags & 0x0F)]) + vbi(len(body)) + bytes(body)


def utf8_field(text):
    """Build a 2-byte-length-prefixed UTF-8 string field."""
    raw = text.encode("utf-8")
    return len(raw).to_bytes(2, "big") + raw


def u16(value):
    return int(value).to_bytes(2, "big")


class TestMqttwireBaseline(unittest.TestCase):
    def test_basic_fixture(self):
        proc = subprocess.run(
            [sys.executable, "-B", "mqttwire_check.py", "fixtures/basic_mqttwire.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)[0]
        self.assertTrue(data["valid"])
        r0, r1 = data["results"]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["packet_type"], "PUBLISH")
        self.assertEqual(r0["topic"], "a/b")
        self.assertEqual(r0["payload_len"], 2)
        self.assertEqual(r1["matched"], ["sensors/+/room1", "sensors/#"])

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "mqttwire_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)


class TestStrictFixtureCli(unittest.TestCase):
    """The committed replay fixtures must reflect the hardened behaviour."""

    def _run_checker(self, *rel_paths):
        return subprocess.run(
            [sys.executable, "-B", "mqttwire_check.py", *rel_paths],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )

    def test_strict_fixture_reports_expected_codes(self):
        proc = self._run_checker(
            "fixtures/basic_mqttwire.json", "fixtures/strict_mqttwire.json"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = {r["name"]: r for r in json.loads(proc.stdout)}

        basic = reports["basic_mqttwire"]
        self.assertTrue(basic["valid"], basic)
        self.assertEqual(len(basic["results"]), 2)

        strict = reports["strict_mqttwire"]
        # Schema-valid input keeps the report-level ``valid`` flag and exit 0;
        # protocol violations are carried per operation.
        self.assertTrue(strict["valid"], strict)
        results = strict["results"]
        self.assertEqual(len(results), 8)

        publish_v5, non_minimal, bad_pubrel_flags, dup_qos0, subscribe, sys_match, tennis_match, bad_filter = results

        # 1. MQTT v5 PUBLISH with an empty Properties section is decoded and
        #    the property length byte must not be counted as payload.
        self.assertTrue(publish_v5["ok"], publish_v5)
        self.assertEqual(publish_v5["packet_type"], "PUBLISH")
        self.assertEqual(publish_v5["flags"], 0x0B)
        self.assertIs(publish_v5["dup"], True)
        self.assertEqual(publish_v5["qos"], 1)
        self.assertIs(publish_v5["retain"], True)
        self.assertEqual(publish_v5["packet_id"], 42)
        self.assertEqual(publish_v5["topic"], "iot/dev1")
        self.assertEqual(publish_v5["payload_len"], 2)

        # 2. ``80 00`` is a non-shortest VBI encoding of zero.
        self.assertFalse(non_minimal["ok"])
        self.assertEqual(non_minimal["error_code"], "NON_MINIMAL_VBI")

        # 3. PUBREL fixed-header reserved bits must be 0010 (flags == 0x2).
        self.assertFalse(bad_pubrel_flags["ok"])
        self.assertEqual(bad_pubrel_flags["error_code"], "INVALID_FLAGS")

        # 4. DUP=1 with QoS=0 is a fixed-header protocol violation.
        self.assertFalse(dup_qos0["ok"])
        self.assertEqual(dup_qos0["error_code"], "INVALID_FLAGS")

        # 5. Well-formed SUBSCRIBE (correct flags, non-zero PID, filter/opts).
        self.assertTrue(subscribe["ok"], subscribe)
        self.assertEqual(subscribe["packet_type"], "SUBSCRIBE")
        self.assertEqual(subscribe["flags"], 0x2)
        self.assertEqual(subscribe["packet_id"], 1)
        self.assertEqual(
            subscribe["subscriptions"], [{"filter": "a/+/c", "qos": 1}]
        )

        # 6. Wildcards must not cross the $SYS system-topic boundary.
        self.assertTrue(sys_match["ok"])
        self.assertEqual(sys_match["matched"], ["$SYS/#", "$SYS/+/load"])

        # 7. Parent-level multi-wildcard and single-level matching both work.
        self.assertTrue(tennis_match["ok"])
        self.assertEqual(
            tennis_match["matched"],
            ["sport/tennis/player1/#", "sport/tennis/+"],
        )

        # 8. ``sport/tennis#`` puts '#' directly after a level character.
        self.assertFalse(bad_filter["valid"])
        self.assertEqual(bad_filter["error_code"], "INVALID_FILTER")

    def test_each_fixture_individually_exits_zero(self):
        for fixture in ("fixtures/basic_mqttwire.json", "fixtures/strict_mqttwire.json"):
            proc = self._run_checker(fixture)
            self.assertEqual(proc.returncode, 0, (fixture, proc.stderr, proc.stdout))
            self.assertTrue(json.loads(proc.stdout)[0]["valid"])


class TestFrameDecodingBoundaries(unittest.TestCase):
    def decode(self, raw_bytes, version=4):
        return decode_packet(raw_bytes.hex(), version)

    def test_invalid_hex(self):
        self.assertEqual(decode_packet("not-a-hex-string")["error_code"], "INVALID_HEX")
        self.assertEqual(decode_packet("abc")["error_code"], "INVALID_HEX")
        self.assertEqual(decode_packet("zz")["error_code"], "INVALID_HEX")

    def test_truncated_frames(self):
        self.assertEqual(decode_packet("30")["error_code"], "TRUNCATED")
        # Declared Remaining Length 7 but only a few body bytes present.
        self.assertEqual(decode_packet("3007000361")["error_code"], "TRUNCATED")
        # VBI announces continuation and then the input ends.
        self.assertEqual(decode_packet("3080")["error_code"], "TRUNCATED")
        # PUBLISH QoS1 missing the Packet Identifier.
        short_publish = frame(3, 0x2, utf8_field("a"))
        self.assertEqual(self.decode(short_publish)["error_code"], "TRUNCATED")

    def test_trailing_bytes_rejected(self):
        valid = bytes.fromhex("30070003612f626869")
        self.assertEqual(decode_packet((valid + b"\x00").hex())["error_code"],
                         "TRAILING_BYTES")
        self.assertEqual(self.decode(frame(3, 0x0, b"") + b"\x00")["error_code"],
                         "TRAILING_BYTES")
        # A valid frame without residuals still decodes.
        self.assertTrue(self.decode(valid)["ok"])

    def test_non_minimal_variable_byte_integer(self):
        self.assertEqual(decode_packet("308000")["error_code"], "NON_MINIMAL_VBI")
        # Three-byte non-minimal encoding of zero: 80 80 00.
        self.assertEqual(decode_packet("30808000")["error_code"], "NON_MINIMAL_VBI")
        # Non-minimal encoding of 127 (FF 00 instead of 7F).
        self.assertEqual(decode_packet("30ff00")["error_code"], "NON_MINIMAL_VBI")

    def test_minimal_vbi_large_remaining_length(self):
        # 203 body bytes -> two-byte VBI CB 01.
        body = utf8_field("t") + b"x" * 200
        self.assertEqual(len(body), 203)
        pkt = frame(3, 0x0, body)
        self.assertEqual(pkt[1:3], bytes([0xCB, 0x01]))
        result = self.decode(pkt)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["payload_len"], 200)

        # Exactly 128 body bytes also needs a two-byte VBI (80 01).
        body128 = utf8_field("a") + b"y" * 125
        self.assertEqual(len(body128), 128)
        pkt128 = frame(3, 0x0, body128)
        self.assertEqual(pkt128[1:3], bytes([0x80, 0x01]))
        self.assertTrue(self.decode(pkt128)["ok"])

        # Four-byte maximum VBI boundary decodes at the helper level.
        from mqttwire.codec import _read_vbi
        value, pos, minimal = _read_vbi(bytes.fromhex("ffffff7f"), 0)
        self.assertEqual(value, 268435455)
        self.assertTrue(minimal)
        _value, _pos, minimal4 = _read_vbi(bytes.fromhex("ffffff00"), 0)
        self.assertFalse(minimal4)

    def test_invalid_packet_type(self):
        self.assertEqual(decode_packet("F000")["error_code"], "INVALID_PACKET_TYPE")
        self.assertEqual(decode_packet("0000")["error_code"], "INVALID_PACKET_TYPE")
        self.assertEqual(decode_packet("FF00")["error_code"], "INVALID_PACKET_TYPE")

    def test_reserved_fixed_header_flags(self):
        # PUBREL must be 0x2.
        self.assertEqual(decode_packet("60020001")["error_code"], "INVALID_FLAGS")
        good_pubrel = frame(6, 0x2, u16(0x0001))
        result = self.decode(good_pubrel)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["packet_type"], "PUBREL")
        self.assertEqual(result["flags"], 0x2)
        self.assertEqual(result["packet_id"], 1)

        # SUBSCRIBE / UNSUBSCRIBE must be 0x2.
        self.assertEqual(self.decode(frame(8, 0x0, u16(1)))["error_code"],
                         "INVALID_FLAGS")
        self.assertEqual(self.decode(frame(10, 0x0, u16(1)))["error_code"],
                         "INVALID_FLAGS")
        # CONNECT reserved nibble must be zero.
        self.assertEqual(self.decode(frame(1, 0x1, b""))["error_code"], "INVALID_FLAGS")
        # PINGREQ with a non-zero flag nibble.
        self.assertEqual(self.decode(frame(12, 0x1, b""))["error_code"],
                         "INVALID_FLAGS")

    def test_publish_qos3_rejected(self):
        # 0x36 -> PUBLISH, flags 0110: QoS field == 3.
        self.assertEqual(decode_packet("36020000")["error_code"], "INVALID_QOS")
        self.assertEqual(self.decode(frame(3, 0x6, b"\x00\x00"))["error_code"],
                         "INVALID_QOS")
        # QoS=3 combined with DUP still reports the more specific QoS error.
        self.assertEqual(self.decode(frame(3, 0xE, b""))["error_code"], "INVALID_QOS")

    def test_publish_dup_with_qos0_rejected_but_dup_qos1_allowed(self):
        self.assertEqual(decode_packet("38050001616f6b")["error_code"], "INVALID_FLAGS")
        bad = frame(3, 0x8, utf8_field("a") + b"ok")
        self.assertEqual(self.decode(bad)["error_code"], "INVALID_FLAGS")

        # DUP=1 is legal for QoS 1 redelivery (strict fixture operation 1).
        good = bytes.fromhex("3b0f0008696f742f64657631002a006f6b")
        result = decode_packet(good.hex(), 5)
        self.assertTrue(result["ok"], result)
        self.assertIs(result["dup"], True)
        self.assertEqual(result["qos"], 1)

    def test_zero_packet_identifiers_rejected(self):
        # PUBLISH QoS 1 with PID 0.
        pkt = frame(3, 0x2, utf8_field("a") + u16(0))
        self.assertEqual(self.decode(pkt)["error_code"], "INVALID_PACKET_ID")
        # SUBSCRIBE with PID 0.
        self.assertEqual(decode_packet("82020000")["error_code"], "INVALID_PACKET_ID")
        # Control acknowledgements with PID 0.
        for hex_str in ("40020000", "50020000", "62020000", "70020000",
                        "90020000", "B0020000"):
            self.assertEqual(decode_packet(hex_str)["error_code"],
                             "INVALID_PACKET_ID", hex_str)

    def test_nonzero_ack_packet_ids(self):
        result = decode_packet("4002002a")  # PUBACK pid 42
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["packet_type"], "PUBACK")
        self.assertEqual(result["packet_id"], 42)
        suback = self.decode(frame(9, 0x0, u16(1) + b"\x00"))
        self.assertTrue(suback["ok"], suback)
        self.assertEqual(suback["packet_id"], 1)

    def test_strict_utf8_topics(self):
        # Invalid UTF-8 byte sequence in the topic.
        self.assertEqual(decode_packet("30040002fffe")["error_code"], "INVALID_UTF8")
        # Encoded surrogate U+D800 (ED A0 80).
        self.assertEqual(decode_packet("30050003eda080")["error_code"], "INVALID_UTF8")
        # C0 control characters / NUL are forbidden.
        self.assertEqual(decode_packet("300400026101")["error_code"], "INVALID_UTF8")
        self.assertEqual(decode_packet("300400026100")["error_code"], "INVALID_UTF8")

    def test_publish_topic_wildcards_and_empty_rejected(self):
        self.assertEqual(self.decode(frame(3, 0x0, utf8_field("a/+")))["error_code"],
                         "INVALID_TOPIC")
        self.assertEqual(self.decode(frame(3, 0x0, utf8_field("a/#")))["error_code"],
                         "INVALID_TOPIC")
        self.assertEqual(self.decode(frame(3, 0x0, b"\x00\x00"))["error_code"],
                         "INVALID_TOPIC")

    def test_v5_properties_are_skipped(self):
        # Non-empty Properties section: Content Type property (0x03) carrying
        # the UTF-8 string "json" -> property bytes 03 00 04 6a 73 6f 6e (7).
        props = b"\x07\x03" + utf8_field("json")
        body = utf8_field("iot/dev1") + u16(42) + props + b"ok"
        pkt = frame(3, 0x0B, body)
        result = decode_packet(pkt.hex(), 5)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["topic"], "iot/dev1")
        self.assertEqual(result["packet_id"], 42)
        self.assertEqual(result["payload_len"], 2)

        # v5 SUBSCRIBE with an empty Properties section before filters.
        sub = decode_packet("82090001000003612f6201", 5)
        self.assertTrue(sub["ok"], sub)
        self.assertEqual(sub["packet_id"], 1)
        self.assertEqual(sub["subscriptions"], [{"filter": "a/b", "qos": 1}])

        # v5 SUBSCRIBE with a real property (Subscription Identifier 0x0B=1).
        props5 = b"\x02\x0b\x01"
        body5 = u16(1) + props5 + utf8_field("a/b") + b"\x01"
        sub5 = self.decode(frame(8, 0x2, body5), 5)
        self.assertTrue(sub5["ok"], sub5)
        self.assertEqual(sub5["subscriptions"], [{"filter": "a/b", "qos": 1}])

    def test_subscription_options_validation(self):
        # QoS 3 in the options byte (MQTT v3.1.1 framing).
        self.assertEqual(decode_packet("820800010003612f6203")["error_code"],
                         "INVALID_SUB_OPTIONS")
        # v3.1.1 reserved option bit set (0x04).
        self.assertEqual(decode_packet("820800010003612f6204")["error_code"],
                         "INVALID_SUB_OPTIONS")
        # MQTT v5.0 framing inserts the Properties section length (0 = empty).
        def sub_v5(options):
            body = u16(1) + b"\x00" + utf8_field("a/b") + bytes([options])
            return self.decode(frame(8, 0x2, body), 5)

        # v5 Retain Handling = 3 is reserved (options 0x31).
        self.assertEqual(sub_v5(0x31)["error_code"], "INVALID_SUB_OPTIONS")
        # v5 reserved bits 7-6 set (options 0xC1).
        self.assertEqual(sub_v5(0xC1)["error_code"], "INVALID_SUB_OPTIONS")
        # QoS 3 is rejected in v5 too.
        self.assertEqual(sub_v5(0x03)["error_code"], "INVALID_SUB_OPTIONS")
        # Legal v5 options: QoS1 + NoLocal + RAP + RetainHandling=1 -> 0x1D.
        ok_v5 = sub_v5(0x1D)
        self.assertTrue(ok_v5["ok"], ok_v5)
        self.assertEqual(ok_v5["subscriptions"][0]["qos"], 1)
        # Legal v3.1.1 QoS 2 option byte 0x02.
        ok_v4 = decode_packet("820800010003612f6202")
        self.assertTrue(ok_v4["ok"], ok_v4)
        self.assertEqual(ok_v4["subscriptions"][0]["qos"], 2)

    def test_empty_subscription_list_rejected(self):
        self.assertEqual(decode_packet("82020001")["error_code"],
                         "EMPTY_SUBSCRIPTIONS")

    def test_subscribe_with_illegal_filter_rejected(self):
        # Filter "sport/tennis#" inside a SUBSCRIBE.
        body = u16(1) + utf8_field("sport/tennis#") + b"\x00"
        self.assertEqual(self.decode(frame(8, 0x2, body))["error_code"],
                         "INVALID_FILTER")
        # Filter "a+b" inside a SUBSCRIBE.
        body = u16(1) + utf8_field("a+b") + b"\x01"
        self.assertEqual(self.decode(frame(8, 0x2, body))["error_code"],
                         "INVALID_FILTER")

    def test_unsubscribe_packet_id_and_flags_validated(self):
        # UNSUBSCRIBE uses the 0010 reserved flag pattern and a non-zero PID.
        body = u16(7) + utf8_field("a/b/+") + utf8_field("$SYS/#")
        result = self.decode(frame(10, 0x2, body))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["packet_type"], "UNSUBSCRIBE")
        self.assertEqual(result["packet_id"], 7)
        self.assertEqual(result["subscriptions"], [])
        self.assertEqual(
            self.decode(frame(10, 0x2, u16(0)))["error_code"],
            "INVALID_PACKET_ID",
        )
        self.assertEqual(
            self.decode(frame(10, 0x0, u16(1)))["error_code"], "INVALID_FLAGS"
        )


class TestFilterValidation(unittest.TestCase):
    VALID = [
        "#", "+", "a/b/#", "a/#", "a/b", "a/+/c", "a/b/+",
        "$SYS/#", "$SYS/broker/load", "/a", "a//b", "sport/tennis/player1",
    ]
    INVALID_STRUCTURE = [
        "", "sport/tennis#", "a+b", "a#", "#/a", "a/+b", "+a",
        "a/b#c", "##", "a#/b", "foo#bar",
    ]
    INVALID_UTF8 = ["a\x00b", "a\x01", "t\tab", "del\x7f", "c1\x80x"]

    def test_valid_filters(self):
        for flt in self.VALID:
            with self.subTest(flt=flt):
                result = validate_filter(flt)
                self.assertTrue(result["valid"], result)
                self.assertIsNone(result["error_code"])

    def test_invalid_filter_structure(self):
        for flt in self.INVALID_STRUCTURE:
            with self.subTest(flt=flt):
                result = validate_filter(flt)
                self.assertFalse(result["valid"], flt)
                self.assertEqual(result["error_code"], "INVALID_FILTER", flt)

    def test_forbidden_control_characters(self):
        for flt in self.INVALID_UTF8:
            with self.subTest(flt=repr(flt)):
                result = validate_filter(flt)
                self.assertFalse(result["valid"], flt)
                self.assertEqual(result["error_code"], "INVALID_UTF8", repr(flt))


class TestTopicMatching(unittest.TestCase):
    def test_sys_namespace_isolation_fixture(self):
        result = match_topic(
            "$SYS/broker/load",
            ["#", "+/broker/load", "$SYS/#", "$SYS/+/load"],
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["matched"], ["$SYS/#", "$SYS/+/load"])

    def test_wildcard_leading_filters_do_not_penetrate_dollar_topics(self):
        self.assertEqual(match_topic("$SYS", ["#"])["matched"], [])
        self.assertEqual(match_topic("$SYS/x", ["+"])["matched"], [])
        self.assertEqual(match_topic("$SYS/x", ["+/x"])["matched"], [])
        # Explicit $-prefixed filters still route system topics.
        self.assertEqual(match_topic("$SYS/broker/load", ["$SYS/#"])["matched"],
                         ["$SYS/#"])
        self.assertEqual(match_topic("$SYS/broker/load", ["$SYS/+/load"])["matched"],
                         ["$SYS/+/load"])
        # Ordinary topics are unaffected.
        self.assertEqual(match_topic("sensors/temp", ["#"])["matched"], ["#"])
        self.assertEqual(match_topic("sensors/temp", ["+/temp"])["matched"],
                         ["+/temp"])

    def test_trailing_hash_matches_parent_topic(self):
        self.assertEqual(match_topic("a/b", ["a/b/#"])["matched"], ["a/b/#"])
        self.assertEqual(match_topic("a/b/c", ["a/b/#"])["matched"], ["a/b/#"])
        self.assertEqual(match_topic("a", ["a/b/#"])["matched"], [])
        # The exact fixture shape from the report.
        self.assertEqual(
            match_topic("sport/tennis/player1",
                        ["sport/tennis/player1/#", "sport/tennis/+"])["matched"],
            ["sport/tennis/player1/#", "sport/tennis/+"],
        )

    def test_single_level_and_multi_level_wildcards(self):
        result = match_topic("a/b/c", ["a/+/c", "a/b/#", "a/#", "+/b/+", "a/x/c"])
        self.assertEqual(
            result["matched"],
            ["a/+/c", "a/b/#", "a/#", "+/b/+"],
        )
        # '+' matches exactly one level and does not cross separators.
        self.assertEqual(match_topic("a/b/c", ["a/+"])["matched"], [])
        self.assertEqual(match_topic("a/b", ["a/+"])["matched"], ["a/+"])
        # Literal segments are case-sensitive and exact.
        self.assertEqual(match_topic("A/b", ["a/b"])["matched"], [])

    def test_empty_filter_list(self):
        result = match_topic("a/b", [])
        self.assertTrue(result["ok"])
        self.assertEqual(result["matched"], [])

    def test_invalid_topic_names(self):
        self.assertEqual(match_topic("", ["#"])["error_code"], "INVALID_TOPIC")
        self.assertEqual(match_topic("a/+b", ["a/+b"])["error_code"], "INVALID_TOPIC")
        self.assertEqual(match_topic("a/#", ["a/#"])["error_code"], "INVALID_TOPIC")
        self.assertEqual(match_topic("a\x01b", ["#"])["error_code"], "INVALID_UTF8")

    def test_invalid_filter_in_list_fails_operation(self):
        result = match_topic("a/b", ["a/b", "a+b"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "INVALID_FILTER")
        self.assertEqual(result["matched"], [])

    def test_control_char_topic_rejected(self):
        result = match_topic("sport/\x00tennis", ["sport/#"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "INVALID_UTF8")


if __name__ == "__main__":
    unittest.main()
