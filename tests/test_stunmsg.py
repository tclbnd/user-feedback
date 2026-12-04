import json
import struct
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from stunmsg.codec import (  # noqa: E402
    MAGIC_COOKIE,
    decode_message,
    encode_message,
    _pack_message_type,
    _split_message_type,
)


def _hex(header, body=b""):
    return (header + body).hex()


def _header(mtype=0x0001, length=0, cookie=MAGIC_COOKIE, txid=b"\x01" * 12):
    return struct.pack(">HHI", mtype, length, cookie) + txid


def _attr(atype, value, pad=None):
    pad = (-len(value)) & 3 if pad is None else pad
    return struct.pack(">HH", atype, len(value)) + value + b"\x00" * pad


TXID = "000102030405060708090a0b"


class TestHeaderBitLayout(unittest.TestCase):
    def test_method_class_split_known_values(self):
        # Binding request / success response / indication / error response.
        self.assertEqual(_split_message_type(0x0001), (0x001, 0x00))
        self.assertEqual(_split_message_type(0x0101), (0x001, 0x02))
        self.assertEqual(_split_message_type(0x0011), (0x001, 0x01))
        self.assertEqual(_split_message_type(0x0111), (0x001, 0x03))
        # A non-trivial method exercising all three bit groups.
        # 0x0BEF has class bits 0x02 and method bits 0x2FF (767).
        self.assertEqual(_split_message_type(0x0BEF), (0x2FF, 0x02))

    def test_method_class_roundtrip_all(self):
        for class_bits in range(4):
            for method in (0x000, 0x001, 0x002, 0x00F, 0x010, 0x07F,
                           0x080, 0x0FF, 0x800, 0xFFF):
                packed = _pack_message_type(method, class_bits)
                self.assertEqual(_split_message_type(packed), (method, class_bits))

    def test_encode_decode_all_classes(self):
        for cls in ("request", "indication", "success_response", "error_response"):
            res = encode_message(0xABC, cls, TXID, [])
            self.assertTrue(res["ok"], res)
            decoded = decode_message(res["hex"])
            self.assertEqual(decoded["msg_class"], cls)
            self.assertEqual(decoded["method"], 0xABC)
            self.assertEqual(decoded["transaction_id"], TXID)


class TestBasicDecoding(unittest.TestCase):
    def test_basic_binding_request(self):
        rep = decode_message("000100082112a442000102030405060708090a0b0006000475736572")
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["method"], 1)
        self.assertEqual(rep["msg_class"], "request")
        self.assertEqual(rep["transaction_id"], TXID)
        self.assertEqual(rep["attributes"], [{"type": "USERNAME", "value": "user"}])

    def test_trailing_padding_is_ignored(self):
        body = _attr(0x0006, b"abc")  # length 3 + one zero pad byte
        rep = decode_message(_hex(_header(0x0001, len(body)), body))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["attributes"][0]["value"], "abc")

    def test_non_zero_padding_is_ignored(self):
        body = struct.pack(">HH", 0x0006, 3) + b"abc" + b"\xff"
        rep = decode_message(_hex(_header(0x0001, len(body)), body))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["attributes"][0]["value"], "abc")

    def test_empty_attribute_list(self):
        rep = decode_message(_hex(_header(0x0001, 0)))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["attributes"], [])

    def test_mapped_address_ipv4(self):
        value = b"\x00\x01" + struct.pack(">H", 3478) + bytes([192, 0, 2, 10])
        body = _attr(0x0001, value)
        rep = decode_message(_hex(_header(0x0001, len(body)), body))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["attributes"][0], {
            "type": "MAPPED-ADDRESS", "family": "ipv4",
            "ip": "192.0.2.10", "port": 3478,
        })

    def test_xor_mapped_address_ipv4(self):
        port = 32853
        addr = bytes([192, 0, 2, 1])
        cookie = struct.pack(">I", MAGIC_COOKIE)
        value = (b"\x00\x01" + struct.pack(">H", port ^ 0x2112)
                 + bytes(a ^ b for a, b in zip(addr, cookie)))
        body = _attr(0x0020, value)
        rep = decode_message(_hex(_header(0x0101, len(body)), body))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["attributes"][0]["ip"], "192.0.2.1")
        self.assertEqual(rep["attributes"][0]["port"], port)
        self.assertEqual(rep["attributes"][0]["family"], "ipv4")

    def test_xor_mapped_address_ipv6(self):
        port = 32853
        addr = bytes.fromhex("20010db8123456780011223344556677")
        txid = b"\x01" * 12
        key = struct.pack(">I", MAGIC_COOKIE) + txid
        value = (b"\x00\x02" + struct.pack(">H", port ^ 0x2112)
                 + bytes(a ^ b for a, b in zip(addr, key)))
        body = _attr(0x0020, value)
        rep = decode_message(_hex(_header(0x0101, len(body)), body))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["attributes"][0]["family"], "ipv6")
        self.assertEqual(rep["attributes"][0]["ip"], "2001:db8:1234:5678:11:2233:4455:6677")
        self.assertEqual(rep["attributes"][0]["port"], port)

    def test_error_code(self):
        value = b"\x00\x00\x04\x01Unauthorized"
        body = _attr(0x0009, value)
        rep = decode_message(_hex(_header(0x0111, len(body)), body))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["attributes"][0]["type"], "ERROR-CODE")
        self.assertEqual(rep["attributes"][0]["code"], 401)
        self.assertEqual(rep["attributes"][0]["reason"], "Unauthorized")

    def test_unknown_comprehension_required(self):
        body = _attr(0x0033, b"\x01\x02\x03") + _attr(0x8055, b"x")
        rep = decode_message(_hex(_header(0x0001, len(body)), body))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["unknown_comprehension_required"], ["0x0033"])

    def test_multiple_unknown_comprehension_required(self):
        body = _attr(0x000A, b"") + _attr(0x7FFF, b"") + _attr(0x000A, b"")
        rep = decode_message(_hex(_header(0x0001, len(body)), body))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["unknown_comprehension_required"], ["0x000a", "0x7fff", "0x000a"])

    def test_software(self):
        body = _attr(0x8022, "edge".encode())
        rep = decode_message(_hex(_header(0x0001, len(body)), body))
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["attributes"][0], {"type": "SOFTWARE", "value": "edge"})


class TestErrorPaths(unittest.TestCase):
    def assert_error(self, payload, code):
        rep = decode_message(payload)
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["error_code"], code, rep)

    def test_invalid_hex(self):
        self.assert_error("zzzz", "INVALID_HEX")

    def test_truncated_header(self):
        self.assert_error("0001", "TRUNCATED")

    def test_truncated_body(self):
        header = _header(0x0001, 8)
        self.assert_error(_hex(header, b"\x00\x06\x00\x04us"), "TRUNCATED")

    def test_trailing_bytes(self):
        body = _attr(0x0006, b"user")
        header = _header(0x0001, len(body))
        self.assert_error(_hex(header, body + b"\x00\x00\x00\x00"), "TRAILING_BYTES")

    def test_invalid_top_bits(self):
        self.assert_error(_hex(_header(0xC001, 0)), "INVALID_TOP_BITS")

    def test_unaligned_length(self):
        self.assert_error(_hex(_header(0x0001, 6), b"\x00\x00\x00\x00\x00\x00"),
                          "UNALIGNED_LENGTH")

    def test_invalid_cookie(self):
        self.assert_error(_hex(_header(0x0001, 0, cookie=0xDEADBEEF)), "INVALID_COOKIE")

    def test_attribute_exceeds_message(self):
        # Attribute claims 8 bytes but message length only covers 4 more bytes.
        body = struct.pack(">HH", 0x0006, 8) + b"abcd"
        self.assert_error(_hex(_header(0x0001, len(body)), body), "INVALID_ATTRIBUTE")

    def test_attribute_length_crosses_into_padding(self):
        # Value length 5 needs 12 bytes total, but the message only has 8.
        body = struct.pack(">HH", 0x0006, 5) + b"abcd"
        self.assert_error(_hex(_header(0x0001, len(body)), body), "INVALID_ATTRIBUTE")

    def test_malformed_mapped_address(self):
        body = _attr(0x0001, b"\x00\x01\x00\x50\xc0\x00\x02")
        self.assert_error(_hex(_header(0x0001, len(body)), body), "INVALID_ATTRIBUTE")

    def test_invalid_error_code_reserved_bits(self):
        body = _attr(0x0009, b"\x00\x00\x0c\x01bad")
        self.assert_error(_hex(_header(0x0111, len(body)), body), "INVALID_ATTRIBUTE")

    def test_message_integrity_wrong_length(self):
        body = _attr(0x0008, b"\x00" * 19)
        self.assert_error(_hex(_header(0x0001, len(body)), body), "INVALID_ATTRIBUTE")

    def test_fingerprint_wrong_length(self):
        body = _attr(0x8028, b"\x00\x00")
        self.assert_error(_hex(_header(0x0001, len(body)), body), "INVALID_ATTRIBUTE")

    def test_fingerprint_not_last(self):
        body = _attr(0x8028, b"\x00\x00\x00\x00") + _attr(0x0006, b"x")
        self.assert_error(_hex(_header(0x0001, len(body)), body), "MISPLACED_FINGERPRINT")

    def test_fingerprint_duplicate(self):
        first = b"\x00\x00\x00\x00"
        body = _attr(0x8028, first) + _attr(0x8028, first)
        self.assert_error(_hex(_header(0x0001, len(body)), body), "MISPLACED_FINGERPRINT")


class TestIntegrityAndFingerprint(unittest.TestCase):
    def test_encoded_integrity_and_fingerprint_roundtrip(self):
        res = encode_message(
            1, "success_response", TXID,
            [{"type": "XOR-MAPPED-ADDRESS", "family": "ipv4",
              "ip": "192.0.2.1", "port": 32853}],
            key="secret123", add_fingerprint=True,
        )
        self.assertTrue(res["ok"], res)
        decoded = decode_message(res["hex"], key="secret123")
        self.assertTrue(decoded["ok"], decoded)
        self.assertTrue(decoded["integrity_valid"])
        self.assertTrue(decoded["fingerprint_valid"])
        self.assertEqual(decoded["attributes"][-1]["type"], "FINGERPRINT")

    def test_wrong_key_fails_integrity(self):
        res = encode_message(1, "request", TXID, [{"type": "USERNAME", "value": "u"}],
                             key="secret123")
        decoded = decode_message(res["hex"], key="wrong")
        self.assertTrue(decoded["ok"], decoded)
        self.assertFalse(decoded["integrity_valid"])

    def test_no_key_reports_none(self):
        res = encode_message(1, "request", TXID, [{"type": "USERNAME", "value": "u"}],
                             key="secret123")
        decoded = decode_message(res["hex"])
        self.assertTrue(decoded["ok"], decoded)
        self.assertIsNone(decoded["integrity_valid"])

    def test_tampered_message_fails_integrity(self):
        res = encode_message(1, "request", TXID,
                             [{"type": "USERNAME", "value": "abcd"}],
                             key="secret123")
        raw = bytearray(bytes.fromhex(res["hex"]))
        raw[24] ^= 0x01  # corrupt USERNAME value
        self.assertFalse(decode_message(raw.hex(), key="secret123")["integrity_valid"])

    def test_fingerprint_invalid(self):
        res = encode_message(1, "request", TXID, [], add_fingerprint=True)
        raw = bytearray(bytes.fromhex(res["hex"]))
        raw[-1] ^= 0xFF
        decoded = decode_message(raw.hex())
        self.assertTrue(decoded["ok"], decoded)
        self.assertFalse(decoded["fingerprint_valid"])

    def test_fingerprint_absent_is_none(self):
        decoded = decode_message(encode_message(1, "request", TXID, [])["hex"])
        self.assertIsNone(decoded["fingerprint_valid"])

    def test_strict_fixture_message(self):
        payload = json.loads((ROOT / "fixtures" / "strict_stunmsg.json").read_text())
        first = decode_message(payload["operations"][0]["hex"], key="secret123")
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["msg_class"], "success_response")
        self.assertTrue(first["integrity_valid"])
        self.assertTrue(first["fingerprint_valid"])
        self.assertEqual(first["attributes"][1]["family"], "ipv6")


class TestEncode(unittest.TestCase):
    def test_padding_and_zero_fill(self):
        res = encode_message(1, "request", TXID,
                             [{"type": "USERNAME", "value": "abc"},
                              {"type": "SOFTWARE", "value": "xy"}])
        self.assertTrue(res["ok"], res)
        raw = bytes.fromhex(res["hex"])
        self.assertEqual(struct.unpack(">H", raw[2:4])[0] % 4, 0)
        self.assertEqual(raw[20:24], struct.pack(">HH", 0x0006, 3))
        self.assertEqual(raw[27], 0x00)  # one padding byte
        decoded = decode_message(res["hex"])
        self.assertEqual([a["value"] for a in decoded["attributes"]], ["abc", "xy"])

    def test_ipv6_xor_roundtrip(self):
        ip = "2001:db8::1"
        res = encode_message(1, "indication", TXID,
                             [{"type": "XOR-MAPPED-ADDRESS", "family": "ipv6",
                               "ip": ip, "port": 443}])
        decoded = decode_message(res["hex"])
        self.assertTrue(decoded["ok"], decoded)
        self.assertEqual(decoded["attributes"][0]["ip"], ip)
        self.assertEqual(decoded["attributes"][0]["port"], 443)

    def test_error_code_roundtrip(self):
        res = encode_message(1, "error_response", TXID,
                             [{"type": "ERROR-CODE", "code": 401,
                               "reason": "Unauthorized"}])
        decoded = decode_message(res["hex"])
        self.assertEqual(decoded["msg_class"], "error_response")
        self.assertEqual(decoded["attributes"][0]["code"], 401)
        self.assertEqual(decoded["attributes"][0]["reason"], "Unauthorized")

    def test_invalid_transaction_id(self):
        for txid in ("00", "ZZ" * 12, "0" * 23):
            res = encode_message(1, "request", txid, [])
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_code"], "INVALID_TXID")

    def test_invalid_attributes(self):
        cases = [
            [{"type": "NOPE", "value": "x"}],
            [{"type": "XOR-MAPPED-ADDRESS", "family": "ipv6",
              "ip": "192.0.2.1", "port": 1}],
            [{"type": "XOR-MAPPED-ADDRESS", "family": "ipv4",
              "ip": "192.0.2.1", "port": 70000}],
            [{"type": "ERROR-CODE", "code": 200, "reason": "x"}],
            [{"type": "USERNAME", "value": 1}],
        ]
        for attrs in cases:
            res = encode_message(1, "request", TXID, attrs)
            self.assertFalse(res["ok"], attrs)
            self.assertEqual(res["error_code"], "INVALID_ATTRIBUTE")

    def test_invalid_method(self):
        for method in (-1, 0x1000, True, "1"):
            res = encode_message(method, "request", TXID, [])
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_code"], "INVALID_ATTRIBUTE")


class TestCli(unittest.TestCase):
    def test_basic_fixture(self):
        proc = subprocess.run(
            [sys.executable, "-B", "stunmsg_check.py", "fixtures/basic_stunmsg.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["method"], 1)
        self.assertEqual(r0["msg_class"], "request")
        self.assertEqual(r0["attributes"][0]["type"], "USERNAME")
        self.assertEqual(r0["attributes"][0]["value"], "user")

    def test_strict_fixture(self):
        proc = subprocess.run(
            [sys.executable, "-B", "stunmsg_check.py", "fixtures/strict_stunmsg.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        results = rep["results"]
        self.assertEqual(len(results), 4)
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["msg_class"], "success_response")
        self.assertTrue(results[0]["integrity_valid"])
        self.assertTrue(results[0]["fingerprint_valid"])
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["attributes"][0]["code"], 401)
        self.assertTrue(results[2]["ok"])
        self.assertIsNotNone(results[2]["hex"])
        self.assertFalse(results[3]["ok"])
        self.assertEqual(results[3]["error_code"], "INVALID_TOP_BITS")

    def test_no_args_exit_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "stunmsg_check.py"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 2)

    def test_invalid_schema_exit_1(self):
        proc = subprocess.run(
            [sys.executable, "-B", "stunmsg_check.py", "missing.json"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 1)
        rep = json.loads(proc.stdout)[0]
        self.assertFalse(rep["valid"])
        self.assertEqual(rep["results"], [])


if __name__ == "__main__":
    unittest.main()
