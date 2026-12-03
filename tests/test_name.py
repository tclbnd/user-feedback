"""Regression tests for the RFC 1035 wire-name decoder (dnswire.name)."""
import struct
import unittest

from dnswire.name import (
    DnsWireError,
    MAX_NAME_WIRE,
    canonical_name_wire,
    canonicalize_name,
    decode_name,
)


def _err_code(func, *args, **kwargs):
    try:
        func(*args, **kwargs)
    except DnsWireError as exc:
        return exc.code
    raise AssertionError("DnsWireError was not raised")


class DecodeNameHappyPathTest(unittest.TestCase):
    def test_root_name(self):
        self.assertEqual(decode_name(b"\x00", 0), (".", 1))

    def test_simple_name_preserves_case_and_returns_end(self):
        wire = b"\x07Example\x03Com\x00"
        name, end = decode_name(wire, 0)
        self.assertEqual(name, "Example.Com.")
        self.assertEqual(end, len(wire))

    def test_name_inside_larger_packet(self):
        wire = b"\xaa\xbb\x03www\x07example\x03com\x00\xcc"
        name, end = decode_name(wire, 2)
        self.assertEqual(name, "www.example.com.")
        self.assertEqual(wire[end], 0xCC)

    def test_compression_pointer_backward(self):
        # offset 0 holds example.com. (13 octets); offset 13 holds a pointer to 0.
        wire = b"\x07example\x03com\x00\xc0\x00"
        name, end = decode_name(wire, 13)
        self.assertEqual(name, "example.com.")
        self.assertEqual(end, 15)

    def test_partial_label_then_pointer(self):
        # offset 0: example.com. (13); 13: "alias." + ptr->0 (8 octets).
        wire = b"\x07example\x03com\x00\x05alias\xc0\x00"
        name, end = decode_name(wire, 13)
        self.assertEqual(name, "alias.example.com.")
        self.assertEqual(end, 21)

    def test_chained_pointers(self):
        # 0: example.com. (13); 13: ptr->0 (2); 15: "x." + ptr->13 (4).
        wire = b"\x07example\x03com\x00\xc0\x00\x01x\xc0\x0d"
        name, end = decode_name(wire, 15)
        self.assertEqual(name, "x.example.com.")
        self.assertEqual(end, 19)


class DecodeNameLabelValidationTest(unittest.TestCase):
    def test_reserved_label_type_01(self):
        # 0x41 starts with the reserved "01" high-bit pattern.
        self.assertEqual(_err_code(decode_name, b"\x41abc", 0), "invalid_label_type")

    def test_reserved_label_type_10(self):
        # 0x80 starts with the reserved "10" high-bit pattern (not a pointer).
        self.assertEqual(_err_code(decode_name, b"\x80abc", 0), "invalid_label_type")

    def test_standard_label_running_past_packet(self):
        self.assertEqual(_err_code(decode_name, b"\x04abc", 0), "truncated_name")

    def test_unterminated_name(self):
        self.assertEqual(_err_code(decode_name, b"\x03www", 0), "truncated_name")

    def test_label_at_max_length_is_accepted(self):
        wire = bytes([63]) + b"a" * 63 + b"\x00"
        name, end = decode_name(wire, 0)
        self.assertEqual(name, "a" * 63 + ".")
        self.assertEqual(end, len(wire))

    def test_name_at_255_wire_octets_is_accepted(self):
        # Three 63-octet labels (64 wire octets each) + one 61-octet label
        # (62 wire octets) + root = 3*64 + 62 + 1 = 255 wire octets.
        body = (
            (bytes([63] + [0x61] * 63)) * 3
            + bytes([61] + [0x61] * 61)
            + b"\x00"
        )
        self.assertEqual(len(body), MAX_NAME_WIRE)
        name, _ = decode_name(body, 0)
        self.assertEqual(len(name.rstrip(".")), 63 * 3 + 61 + 3)

    def test_name_over_255_wire_octets_rejected(self):
        wire = (bytes([63] + [0x61] * 63)) * 4 + b"\x00"  # 4*64 + 1 = 257
        self.assertEqual(_err_code(decode_name, wire, 0), "name_too_long")

    def test_expanded_length_through_pointer_still_limited(self):
        # A 204-octet name at offset 0, then a short label plus a pointer to
        # it: the *expanded* result exceeds 255 even though each piece fits.
        long_labels = (bytes([50] + [0x61] * 50)) * 4  # 204 wire octets
        base = long_labels + b"\x00"
        suffix = bytes([63]) + b"b" * 63 + struct.pack("!H", 0xC000)
        self.assertEqual(
            _err_code(decode_name, base + suffix, len(base)), "name_too_long"
        )


class DecodeNamePointerSafetyTest(unittest.TestCase):
    def test_self_pointer_is_loop(self):
        # Pointer at offset 0 points back to offset 0.
        self.assertEqual(_err_code(decode_name, b"\xc0\x00", 0), "pointer_loop")

    def test_mutual_pointer_loop(self):
        # offset 0: ptr -> 2 ; offset 2: ptr -> 0. Forward pointers must be
        # permitted so the loop guard (not the forward-jump guard) fires.
        self.assertEqual(
            _err_code(
                decode_name, b"\xc0\x02\xc0\x00", 0, allow_forward_pointers=True
            ),
            "pointer_loop",
        )

    def test_pointer_out_of_bounds(self):
        self.assertEqual(
            _err_code(decode_name, b"\xc0\xff", 0), "pointer_out_of_bounds"
        )

    def test_pointer_missing_second_byte(self):
        self.assertEqual(_err_code(decode_name, b"\x00\xc0", 1), "truncated_name")

    def test_forward_pointer_rejected_by_default(self):
        # 0: "www" + ptr->6 ; 6: example.com.
        wire = b"\x03www\xc0\x06\x07example\x03com\x00"
        self.assertEqual(_err_code(decode_name, wire, 0), "forward_pointer")

    def test_forward_pointer_accepted_when_enabled(self):
        # 0: "www" + ptr->6 ; 6: example.com.
        wire = b"\x03www\xc0\x06\x07example\x03com\x00"
        name, end = decode_name(wire, 0, allow_forward_pointers=True)
        self.assertEqual(name, "www.example.com.")
        self.assertEqual(end, 6)

    def test_forward_pointer_that_loops_still_rejected(self):
        wire = b"\xc0\x00"
        self.assertEqual(
            _err_code(decode_name, wire, 0, allow_forward_pointers=True),
            "pointer_loop",
        )

    def test_pointer_hop_limit(self):
        # Root name at offset 0, then 33 backward pointers, each pair pointing
        # at the pair two octets earlier (the chain terminates at the root).
        # Decoding starts at the final pair; the 33rd hop exceeds the limit.
        chain = bytearray(b"\x00")
        for start in range(1, 34):  # pointer pair occupies offsets 2*start-1, 2*start
            target = max(0, 2 * start - 3)  # previous pair's first octet; root for start=1
            chain.append(0xC0)
            chain.append(target)
        self.assertEqual(
            _err_code(decode_name, bytes(chain), len(chain) - 2), "pointer_limit"
        )

    def test_compression_can_be_forbidden(self):
        wire = b"\x07example\x03com\x00\xc0\x00"
        self.assertEqual(
            _err_code(decode_name, wire, 13, allow_compression=False),
            "forbidden_compression",
        )


class CanonicalNameTest(unittest.TestCase):
    def test_lowercases_only_ascii_letters(self):
        self.assertEqual(canonicalize_name("ExAmPLE.CoM."), "example.com.")

    def test_root_unchanged(self):
        self.assertEqual(canonicalize_name("."), ".")

    def test_canonical_wire_uncompressed_lowercase(self):
        self.assertEqual(
            canonical_name_wire("Example.COM."),
            b"\x07example\x03com\x00",
        )

    def test_canonical_wire_root(self):
        self.assertEqual(canonical_name_wire("."), b"\x00")


if __name__ == "__main__":
    unittest.main()