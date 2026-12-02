import hashlib
import hmac
import unittest

from iso8583pay import Iso8583Error, parse_message
from iso8583pay.parser import (
    _decode_bcd_left,
    _decode_bcd_right,
    _luhn_ok,
    _read_tlv,
)


def bcd_right(text):
    """Encode a digit string right aligned (left pad with 0 when odd)."""
    if len(text) % 2 == 1:
        text = "0" + text
    return bytes.fromhex(text)


def bcd_left(text):
    """Encode a digit string left aligned (right pad with 0 when odd)."""
    if len(text) % 2 == 1:
        text = text + "0"
    return bytes.fromhex(text)


def bitmap_for(fields, secondary=False):
    bm = bytearray(8)
    for de in fields:
        bit = de - 64 if secondary else de
        bm[(bit - 1) // 8] |= 0x80 >> ((bit - 1) % 8)
    return bytes(bm)


class _Builder:
    """Minimal ISO 8583 message builder used by the tests."""

    def __init__(self, mti="0200"):
        self.mti = bytes.fromhex(mti)
        self.chunks = []
        self.fields = {}

    def add_fixed(self, de, value):
        enc = {
            3: bcd_right, 4: bcd_right, 7: bcd_right, 11: bcd_right,
            12: bcd_right, 13: bcd_right, 22: bcd_right, 25: bcd_right,
            70: bcd_right,
        }
        if de in enc:
            self.chunks.append(enc[de](value))
        else:
            self.chunks.append(value.encode("ascii"))
        self.fields[de] = True
        return self

    def add_var_bcdl(self, de, value, prefix="LL"):
        n = len(value)
        if prefix == "LL":
            self.chunks.append(bcd_right("%02d" % n))
        else:
            self.chunks.append(bcd_right("%03d" % n))
        self.chunks.append(bcd_left(value))
        self.fields[de] = True
        return self

    def add_track2(self, de, value):
        n = len(value)
        self.chunks.append(bcd_right("%02d" % n))
        nibbles = []
        for ch in value:
            nibbles.append("d" if ch == "=" else ch)
        if n % 2 == 1:
            nibbles.append("0")
        self.chunks.append(bytes.fromhex("".join(nibbles)))
        self.fields[de] = True
        return self

    def add_ascii_var(self, de, value):
        n = len(value)
        self.chunks.append(bcd_right("%02d" % n))
        self.chunks.append(value.encode("ascii"))
        self.fields[de] = True
        return self

    def add_tlv(self, de, entries):
        body = b"".join(
            bytes.fromhex(tag) + bytes([len(bytes.fromhex(val))])
            + bytes.fromhex(val)
            for tag, val in entries
        )
        n = len(body)
        self.chunks.append(bcd_right("%03d" % n))
        self.chunks.append(body)
        self.fields[de] = True
        return self

    def add_bin(self, de, value):
        self.chunks.append(bytes.fromhex(value))
        self.fields[de] = True
        return self

    def build(self, mac_key=None):
        primary_des = [de for de in self.fields if de <= 64]
        secondary_des = [de for de in self.fields if de >= 65]
        primary = bytearray(bitmap_for(primary_des))
        if secondary_des:
            primary[0] |= 0x80
        head = self.mti + bytes(primary)
        if secondary_des:
            head += bitmap_for(secondary_des, secondary=True)
        raw = head + b"".join(self.chunks)
        if mac_key is not None:
            # The final 8-byte DE64/DE128 placeholder becomes the real MAC.
            mac = hmac.new(mac_key, raw[:-8], hashlib.sha256).digest()[:8]
            raw = raw[:-8] + mac
        return raw.hex()


class TestIso8583Smoke(unittest.TestCase):
    def test_basic_ascii_fields(self):
        res = parse_message({
            "name": "smoke_basic",
            "hex": "0210000000000ec080003230323631323032303030314155544830313030504f5330303030314d45524348414e5430303030303031313536",
        })
        self.assertTrue(res["valid"])
        self.assertEqual(res["mti"], "0210")
        self.assertEqual(res["fields"]["39"], "00")
        self.assertEqual(res["fields"]["49"], "156")

    def test_short_message_rejected(self):
        res = parse_message({"name": "smoke_short", "hex": "0200"})
        self.assertFalse(res["valid"])
        self.assertTrue(res["error"])


class TestDecoderPrimitives(unittest.TestCase):
    def test_bcd_right_even_and_odd_padding(self):
        self.assertEqual(_decode_bcd_right(bytes.fromhex("1234"), 4), "1234")
        # odd length: leading nibble is the zero pad
        self.assertEqual(_decode_bcd_right(bytes.fromhex("0123"), 3), "123")

    def test_bcd_right_bad_pad_nibble(self):
        with self.assertRaises(Iso8583Error):
            _decode_bcd_right(bytes.fromhex("1123"), 3)

    def test_bcd_right_illegal_digit(self):
        with self.assertRaises(Iso8583Error):
            _decode_bcd_right(bytes.fromhex("1a34"), 4)

    def test_bcd_left_odd_padding(self):
        # 3 digits in 2 bytes, trailing nibble is the zero pad
        self.assertEqual(_decode_bcd_left(bytes.fromhex("1230"), 3), "123")

    def test_bcd_left_bad_pad_nibble(self):
        with self.assertRaises(Iso8583Error):
            _decode_bcd_left(bytes.fromhex("1235"), 3)

    def test_luhn_known_values(self):
        self.assertTrue(_luhn_ok("6222021234567890128"))
        self.assertFalse(_luhn_ok("6222021234567890127"))

    def test_tlv_parse_single_and_multi_byte_tag(self):
        # single-byte tag and multi-byte (DF01) tag
        buf = bytes.fromhex("82021980df0103aabbcc")
        self.assertEqual(
            _read_tlv(buf),
            [["82", "1980"], ["DF01", "aabbcc"]],
        )

    def test_tlv_long_form_length(self):
        val = "ab" * 130
        buf = bytes.fromhex("9f26820082" + val)
        self.assertEqual(_read_tlv(buf), [["9F26", val]])

    def test_tlv_truncated_value_rejected(self):
        with self.assertRaises(Iso8583Error):
            _read_tlv(bytes.fromhex("82051980"))


class TestFixedFields(unittest.TestCase):
    def test_fixed_bcd_and_ascii_decode(self):
        b = _Builder("0210")
        b.add_fixed(3, "000000")
        b.add_fixed(4, "000000019950")
        b.add_fixed(7, "1202093045")
        b.add_fixed(11, "000123")
        b.add_fixed(12, "093045")
        b.add_fixed(13, "1202")
        b.add_fixed(22, "051")
        b.add_fixed(25, "00")
        b.add_fixed(37, "202612020999")
        b.add_fixed(39, "00")
        b.add_fixed(49, "156")
        res = parse_message({"hex": b.build()})
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(res["fields"]["4"], "000000019950")
        self.assertEqual(res["fields"]["22"], "051")
        self.assertEqual(res["risk"]["amount_minor"], 19950)
        self.assertIsNone(res["risk"]["pan_luhn_ok"])

    def test_odd_length_bcd_r_fields(self):
        # DE22 (3 digits) and DE25 (2 digits, even) together exercise padding
        b = _Builder().add_fixed(22, "051").add_fixed(25, "00")
        res = parse_message({"hex": b.build()})
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(res["fields"]["22"], "051")
        self.assertEqual(res["fields"]["25"], "00")

    def test_invalid_calendar_de7_rejected(self):
        b = _Builder().add_fixed(7, "1302093045")  # month 13
        res = parse_message({"hex": b.build()})
        self.assertFalse(res["valid"])
        self.assertIn("DE7", res["error"])

    def test_invalid_calendar_de13_rejected(self):
        b = _Builder().add_fixed(13, "0230")  # day 30
        res = parse_message({"hex": b.build()})
        self.assertFalse(res["valid"])
        self.assertIn("DE13", res["error"])

    def test_illegal_ascii_byte_rejected(self):
        # DE39 is 2 ASCII chars 0x20..0x7E; 0x01 is out of range
        raw = "0210" + bitmap_for([39]).hex() + "0001"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("ASCII", res["error"])


class TestVariableFields(unittest.TestCase):
    def test_pan_llvar_luhn_pass_and_fail(self):
        good = _Builder().add_var_bcdl(2, "6222021234567890128")
        res = parse_message({"hex": good.build()})
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(res["fields"]["2"], "6222021234567890128")
        self.assertTrue(res["risk"]["pan_luhn_ok"])

        bad = _Builder().add_var_bcdl(2, "6222021234567890127")
        res = parse_message({"hex": bad.build()})
        self.assertTrue(res["valid"])  # bad Luhn is a risk flag, not fatal
        self.assertFalse(res["risk"]["pan_luhn_ok"])

    def test_pan_even_length_no_pad(self):
        pan = "4539578763621486"  # 16 digits, Luhn valid
        self.assertTrue(_luhn_ok(pan))
        b = _Builder().add_var_bcdl(2, pan)
        res = parse_message({"hex": b.build()})
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(res["fields"]["2"], pan)

    def test_track2_with_d_separator_and_pad(self):
        track = "6222021234567890128=2912201000000000"  # 35 chars -> pad nibble
        b = _Builder().add_track2(35, track)
        res = parse_message({"hex": b.build()})
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(res["fields"]["35"], track)

    def test_track2_illegal_nibble_rejected(self):
        # LL=3, body 62 2f: nibble F is neither digit nor D
        raw = "0200" + bitmap_for([35]).hex() + "03" + "622f"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("Track 2", res["error"])

    def test_llvar_length_exceeds_max_rejected(self):
        # DE2 max 19 digits
        b = _Builder().add_var_bcdl(2, "62220212345678901234")  # 20 digits
        res = parse_message({"hex": b.build()})
        self.assertFalse(res["valid"])
        self.assertIn("exceeds max", res["error"])

    def test_llvar_illegal_bcd_length_prefix_rejected(self):
        raw = "0200" + bitmap_for([2]).hex() + "1a" + "1234"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("length prefix", res["error"])

    def test_llvar_truncated_body_rejected(self):
        # LL says 19 digits (10 bytes) but only 2 bytes follow
        raw = "0200" + bitmap_for([2]).hex() + "19" + "1234"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("DE2", res["error"])

    def test_lllvartlv_de48_and_de55(self):
        b = _Builder()
        b.add_tlv(48, [("DF01", "0102"), ("DF02", "aabbcc")])
        b.add_tlv(55, [("9F26", "0102030405060708"),
                       ("9F27", "80"),
                       ("82", "1980"),
                       ("95", "0000008000")])
        res = parse_message({"hex": b.build()})
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(
            res["tlv"]["48"],
            [["DF01", "0102"], ["DF02", "aabbcc"]],
        )
        self.assertEqual(res["tlv"]["55"][0], ["9F26", "0102030405060708"])
        # raw lower-case hex mirrored into fields
        self.assertTrue(res["fields"]["55"].startswith("9f2608"))

    def test_lllvartlv_leading_nibble_must_be_zero(self):
        # LLL prefix 0x100000: first nibble 1 instead of 0
        raw = "0200" + bitmap_for([48]).hex() + "1000"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("length prefix", res["error"])

    def test_lllvartlv_bad_tlv_rejected(self):
        # LLL length says 3 bytes, TLV claims 5-byte value but has none
        raw = "0200" + bitmap_for([48]).hex() + "0003" + "820519"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("TLV", res["error"])

    def test_ascii_llvar_de102(self):
        b = _Builder().add_ascii_var(102, "ACC-622202-001")
        res = parse_message({"hex": b.build()})
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(res["fields"]["102"], "ACC-622202-001")

    def test_llvar_zero_length_accepted(self):
        # DE102 lives behind the secondary bitmap; LL = 00 with no body
        primary = "8000000000000000"  # bit 1 -> secondary bitmap present
        secondary = bitmap_for([102], secondary=True).hex()
        raw = "0200" + primary + secondary + "00"
        res = parse_message({"hex": raw})
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(res["fields"]["102"], "")

    def test_lllvartlv_zero_length_accepted(self):
        raw = "0200" + bitmap_for([55]).hex() + "0000"
        res = parse_message({"hex": raw})
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(res["tlv"]["55"], [])

    def test_lllvartlv_declared_length_truncated_rejected(self):
        # LLL = 999 (the representable maximum) but no TLV body follows
        raw = "0200" + bitmap_for([55]).hex() + "0999"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("DE55", res["error"])


class TestBitmapAndMac(unittest.TestCase):
    def test_secondary_bitmap_fields_decode(self):
        b = _Builder("0420")
        b.add_fixed(70, "301")
        b.add_fixed(90, "020000012312020930450004567890100000000000")
        b.add_ascii_var(102, "ACC-622202-001")
        res = parse_message({"hex": b.build()})
        self.assertTrue(res["valid"], res["error"])
        self.assertTrue(res["has_secondary_bitmap"])
        self.assertEqual(res["fields"]["70"], "301")
        self.assertEqual(res["fields"]["102"], "ACC-622202-001")
        self.assertEqual(res["bitmap_fields"], [1, 70, 90, 102])

        b2 = _Builder("0420")
        b2.add_fixed(70, "301")
        b2.add_bin(128, "4061bfab010a5ec9")
        res2 = parse_message({"hex": b2.build()})
        self.assertTrue(res2["valid"], res2["error"])
        self.assertEqual(res2["fields"]["128"], "4061bfab010a5ec9")
        self.assertEqual(res2["bitmap_fields"], [1, 70, 128])

    def test_secondary_bitmap_all_zero_rejected(self):
        # primary sets bit 1, secondary bitmap present but all zeros
        raw = "0200" + "8000000000000000" + "0000000000000000"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("secondary bitmap", res["error"])

    def test_bit65_set_rejected(self):
        # secondary bitmap first byte 0x80 -> bit 65 on
        raw = "0200" + "8000000000000000" + "8000000000000000"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("bit 65", res["error"])

    def test_mac_de64_primary_only(self):
        key = bytes.fromhex("00112233445566778899aabbccddeeff")
        b = _Builder("0210").add_fixed(39, "00").add_bin(64, "00" * 8)
        res = parse_message({"hex": b.build(mac_key=key),
                             "mac_key_hex": key.hex()})
        self.assertTrue(res["valid"], res["error"])
        self.assertTrue(res["mac_verified"])

    def test_mac_de128_secondary(self):
        key = bytes.fromhex("00112233445566778899aabbccddeeff")
        b = _Builder("0420").add_fixed(70, "301").add_bin(128, "00" * 8)
        res = parse_message({"hex": b.build(mac_key=key),
                             "mac_key_hex": key.hex()})
        self.assertTrue(res["valid"], res["error"])
        self.assertTrue(res["mac_verified"])

    def test_mac_tamper_detected(self):
        key = bytes.fromhex("00112233445566778899aabbccddeeff")
        b = _Builder("0210").add_fixed(39, "00").add_bin(64, "00" * 8)
        hexed = b.build(mac_key=key)
        tampered = hexed[:-2] + "ff"  # flip final MAC byte
        res = parse_message({"hex": tampered, "mac_key_hex": key.hex()})
        self.assertTrue(res["valid"])
        self.assertFalse(res["mac_verified"])

    def test_mac_key_without_mac_field_rejected(self):
        key = bytes.fromhex("00112233445566778899aabbccddeeff")
        b = _Builder("0210").add_fixed(39, "00")
        res = parse_message({"hex": b.build(), "mac_key_hex": key.hex()})
        self.assertFalse(res["valid"])
        self.assertIn("DE64", res["error"])

    def test_invalid_mac_key_hex_rejected(self):
        b = _Builder("0210").add_fixed(39, "00")
        res = parse_message({"hex": b.build(), "mac_key_hex": "zz"})
        self.assertFalse(res["valid"])
        self.assertIn("mac_key", res["error"])


class TestMessageLevelGuards(unittest.TestCase):
    def test_trailing_bytes_rejected(self):
        b = _Builder().add_fixed(39, "00")
        res = parse_message({"hex": b.build() + "ff"})
        self.assertFalse(res["valid"])
        self.assertIn("trailing", res["error"])

    def test_unsupported_field_rejected(self):
        # DE5 sits in the primary bitmap but is not part of the field table.
        raw = "0200" + bitmap_for([5]).hex()
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("DE5", res["error"])

    def test_illegal_bcd_mti_rejected(self):
        # second MTI byte 0x2a contains nibble A
        raw = "022a" + "0000000000000000"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("MTI", res["error"])

    def test_mti_leading_digit_must_be_zero(self):
        raw = "1200" + "0000000000000000"
        res = parse_message({"hex": raw})
        self.assertFalse(res["valid"])
        self.assertIn("MTI", res["error"])

    def test_invalid_hex_input_rejected(self):
        res = parse_message({"hex": "not-hex"})
        self.assertFalse(res["valid"])
        self.assertIn("hex", res["error"])

    def test_extended_fixture_end_to_end(self):
        import json
        from pathlib import Path

        fixture = json.loads(
            Path(__file__).resolve().parents[1]
            .joinpath("fixtures", "extended_emv.json")
            .read_text(encoding="utf-8")
        )
        res = parse_message(fixture)
        self.assertTrue(res["valid"], res["error"])
        self.assertEqual(res["mti"], "0420")
        self.assertTrue(res["has_secondary_bitmap"])
        self.assertEqual(
            res["bitmap_fields"],
            [1, 2, 3, 4, 7, 11, 12, 13, 22, 25, 32, 35, 37, 39, 41, 42,
             48, 49, 55, 70, 90, 102, 128],
        )
        self.assertEqual(res["fields"]["35"],
                         "6222021234567890128=2912201000000000")
        self.assertEqual(res["tlv"]["55"][3], ["95", "0000008000"])
        self.assertEqual(res["risk"]["amount_minor"], 19950)
        self.assertTrue(res["risk"]["pan_luhn_ok"])
        self.assertTrue(res["mac_verified"])


if __name__ == "__main__":
    unittest.main()
