"""Regression tests for the RFC 7252 / RFC 7959 conformance fixes.

Covers the报文 cases that the protocol consistency suite flagged:

* Token Length 9..15 must be rejected (BAD_TOKEN_LENGTH);
* an Empty (0.00) message carrying a Token must be rejected (BAD_EMPTY);
* a trailing 0xFF payload marker with no payload bytes is rejected
  (BAD_PAYLOAD_MARKER);
* repeated non-repeatable options such as Uri-Host are rejected
  (BAD_OPTION) instead of silently keeping the last value;
* the two-byte option extension (nibble 14) uses the RFC 7252 base 269 in
  both decoding and encoding, so streams interoperate with other stacks;
* Block-wise reassembly (RFC 7959) follows ``NUM * block_size`` offsets,
  allowing SZX to shrink mid-transfer, and verifies Block2 ETag stability
  (ETAG_CHANGED).
"""
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from coapwire import CoapError, Reject, decode, encode, evaluate_case, reassemble  # noqa: E402
from coapwire.wire import EXT16_BASE, EXT8_BASE, _ext, _nibble  # noqa: E402
import coapwire_check  # noqa: E402

FIXTURES = ROOT / "fixtures"
CHECK = ROOT / "coapwire_check.py"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def run_case(case):
    return evaluate_case(case)


def result_for(case_index, report):
    return report["results"][case_index]


def reject_code(fn):
    try:
        fn()
    except Reject as exc:
        return exc.code
    raise AssertionError("expected Reject to be raised")


# Exact wire vectors taken from fixtures/strict_coapwire.json.
STRICT = fixture("strict_coapwire.json")
STRICT_HEX = [op["hex"] for op in STRICT["operations"] if op["op"] == "decode"]
STRICT_PARTS = [op["parts"] for op in STRICT["operations"] if op["op"] == "reassemble"][0]

LONG_LENGTH_HEX = STRICT_HEX[0]          # de 16 00 1f + 300 * 0x41
TKL9_HEX = STRICT_HEX[1]                 # 49 01 00 03 + 9 zero token bytes
EMPTY_WITH_TOKEN_HEX = STRICT_HEX[2]      # 41 00 00 04 aa
BARE_MARKER_HEX = STRICT_HEX[3]           # 40 01 00 05 ff
DUP_URI_HOST_HEX = STRICT_HEX[4]          # 40 01 00 06 31 61 01 62
LONG_DELTA_HEX = STRICT_HEX[5]            # 40 01 00 07 e1 00 01 01 ff 7a
DUP_MAX_AGE_HEX = STRICT_HEX[6]           # 40 01 00 08 d1 01 05 01 06


class HeaderValidationTest(unittest.TestCase):
    def test_tkl_0_to_8_accepted(self):
        for tkl in range(9):
            data = bytes([0x40 | tkl, 0x01, 0x00, 0x01]) + b"\x5a" * tkl
            msg = decode(data)
            self.assertEqual(len(msg["token"]) // 2, tkl)
            self.assertEqual(msg["token"], "5a" * tkl)

    def test_tkl_9_to_15_rejected(self):
        for tkl in range(9, 16):
            data = bytes([0x40 | tkl, 0x01, 0x00, 0x01]) + b"\x00" * tkl
            self.assertEqual(reject_code(lambda data=data: decode(data)),
                             "BAD_TOKEN_LENGTH", msg=f"tkl={tkl}")

    def test_fixture_tkl9_vector(self):
        self.assertEqual(reject_code(lambda: decode(bytes.fromhex(TKL9_HEX))),
                         "BAD_TOKEN_LENGTH")
        report = run_case(STRICT)
        r = result_for(1, report)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "BAD_TOKEN_LENGTH")

    def test_valid_empty_message(self):
        msg = decode(bytes.fromhex("40000000"))  # CON 0.00, empty ACK-less header
        self.assertEqual(msg["code"], "0.00")
        self.assertEqual(msg["type"], "CON")
        self.assertEqual(msg["token"], "")
        self.assertEqual(msg["options"], [])
        self.assertEqual(msg["payload"], "")
        msg = decode(bytes.fromhex("60000001"))  # ACK 0.00 is the classic empty ACK
        self.assertEqual(msg["type"], "ACK")
        self.assertEqual(msg["code"], "0.00")
        self.assertEqual(msg["mid"], 1)

    def test_empty_with_token_rejected(self):
        self.assertEqual(reject_code(
            lambda: decode(bytes.fromhex(EMPTY_WITH_TOKEN_HEX))), "BAD_EMPTY")
        report = run_case(STRICT)
        r = result_for(2, report)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "BAD_EMPTY")

    def test_empty_with_trailing_bytes_rejected(self):
        # code 0.00 with an option byte / marker is not a legal Empty message
        self.assertEqual(reject_code(lambda: decode(bytes.fromhex("40000000ff"))),
                         "BAD_EMPTY")
        self.assertEqual(reject_code(lambda: decode(bytes.fromhex("40000000b101"))),
                         "BAD_EMPTY")

    def test_bare_payload_marker_rejected(self):
        self.assertEqual(reject_code(
            lambda: decode(bytes.fromhex(BARE_MARKER_HEX))), "BAD_PAYLOAD_MARKER")
        report = run_case(STRICT)
        r = result_for(3, report)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "BAD_PAYLOAD_MARKER")

    def test_marker_with_payload_still_accepted(self):
        # Basic fixture response: 60 45 7d 34 ff "22.3 C"
        msg = decode(bytes.fromhex("60457d34ff32322e332043"))
        self.assertEqual(msg["code"], "2.05")
        self.assertEqual(msg["payload"], "32322e332043")

    def test_version_and_truncation_order(self):
        self.assertEqual(reject_code(lambda: decode(b"\x40\x01")), "TRUNCATED")
        self.assertEqual(reject_code(lambda: decode(bytes.fromhex("00010001"))),
                         "BAD_VERSION")
        # TKL=1 but the Token byte is missing
        self.assertEqual(reject_code(lambda: decode(bytes.fromhex("41010001"))),
                         "TRUNCATED")
        # Option declares length 1 but its value byte is missing (31 = delta 3,
        # length 1)
        self.assertEqual(reject_code(lambda: decode(bytes.fromhex("4001000931"))),
                         "TRUNCATED")


class OptionValidationTest(unittest.TestCase):
    def test_duplicate_uri_host_rejected(self):
        self.assertEqual(reject_code(
            lambda: decode(bytes.fromhex(DUP_URI_HOST_HEX))), "BAD_OPTION")
        report = run_case(STRICT)
        r = result_for(4, report)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "BAD_OPTION")

    def test_duplicate_max_age_with_extended_delta_rejected(self):
        # d1 01 -> delta 13+1 == 14 (Max-Age); second 01 adds delta 0 -> 14 again
        self.assertEqual(reject_code(
            lambda: decode(bytes.fromhex(DUP_MAX_AGE_HEX))), "BAD_OPTION")
        report = run_case(STRICT)
        r = result_for(6, report)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "BAD_OPTION")

    def test_repeatable_options_may_repeat(self):
        # Two Uri-Path (11) values: b1 61 (delta 11, len 1, 'a'), 01 62 (delta 0)
        msg = decode(bytes.fromhex("40010009b1610162"))
        self.assertEqual([o["number"] for o in msg["options"]], [11, 11])
        self.assertEqual([o["value"] for o in msg["options"]], ["61", "62"])
        # Two ETag (4) values: 41 aa then 01 bb
        msg = decode(bytes.fromhex("4001000941aa01bb"))
        self.assertEqual([o["number"] for o in msg["options"]], [4, 4])
        self.assertEqual([o["value"] for o in msg["options"]], ["aa", "bb"])

    def test_option_length_out_of_range_rejected(self):
        # Uri-Host (3) requires at least 1 byte; head 0x30 = delta 3, length 0
        self.assertEqual(reject_code(lambda: decode(bytes.fromhex("4001000930"))),
                         "BAD_OPTION")
        # Content-Format (12) is at most 2 bytes
        self.assertEqual(reject_code(
            lambda: decode(bytes.fromhex("40010009c3010203"))), "BAD_OPTION")

    def test_unknown_critical_vs_elective(self):
        # Unknown odd number 61 with empty value: d0 30
        self.assertEqual(reject_code(
            lambda: decode(bytes.fromhex("40010009d030"))), "BAD_OPTION")
        # Strict op 5: two-byte delta extension e1 00 01 -> number 270 (even,
        # elective) with one value byte 01, then marker + payload 7a.
        msg = decode(bytes.fromhex(LONG_DELTA_HEX))
        self.assertEqual(msg["options"], [])
        self.assertEqual(msg["payload"], "7a")
        report = run_case(STRICT)
        r = result_for(5, report)
        self.assertTrue(r["ok"], r)
        self.assertIsNone(r["error_code"])
        self.assertEqual(r["message"]["payload"], "7a")


class ExtendedOptionTest(unittest.TestCase):
    def test_ext_decoder_uses_269_base_for_nibble_14(self):
        # nibble 13: 13 + ext8
        self.assertEqual(_ext(13, bytes([0x16]), 0), (EXT8_BASE + 0x16, 1))
        # nibble 14: 269 + ext16 (the buggy code used 256 here)
        self.assertEqual(_ext(14, bytes([0x00, 0x01]), 0), (270, 2))
        self.assertEqual(_ext(14, bytes([0x00, 0x1F]), 0), (300, 2))
        self.assertEqual(_ext(14, bytes([0xFF, 0xFF]), 0), (269 + 65535, 2))
        # truncated extension bytes
        self.assertEqual(reject_code(lambda: _ext(14, b"\x00", 0)), "TRUNCATED")
        self.assertEqual(reject_code(lambda: _ext(13, b"", 0)), "TRUNCATED")

    def test_nibble_encoder_shortest_forms(self):
        self.assertEqual(_nibble(0), (0, b""))
        self.assertEqual(_nibble(12), (12, b""))
        self.assertEqual(_nibble(13), (13, b"\x00"))
        self.assertEqual(_nibble(22), (13, b"\x09"))
        self.assertEqual(_nibble(268), (13, b"\xff"))
        self.assertEqual(_nibble(269), (14, b"\x00\x00"))
        self.assertEqual(_nibble(270), (14, b"\x00\x01"))
        self.assertEqual(_nibble(300), (14, b"\x00\x1f"))
        self.assertEqual(_nibble(65804), (14, b"\xff\xff"))

    def test_long_length_fixture_decodes_full_option(self):
        msg = decode(bytes.fromhex(LONG_LENGTH_HEX))
        self.assertEqual(msg["type"], "CON")
        self.assertEqual(msg["code"], "0.01")
        self.assertEqual(msg["mid"], 10)
        self.assertEqual(msg["token"], "")
        self.assertEqual([(o["number"], len(o["value"]) // 2) for o in msg["options"]],
                         [(35, 300)])
        self.assertEqual(msg["options"][0]["value"], "41" * 300)
        self.assertEqual(msg["payload"], "")
        report = run_case(STRICT)
        r = result_for(0, report)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["message"]["options"][0]["number"], 35)
        self.assertEqual(len(r["message"]["options"][0]["value"]), 600)

    def test_encoder_matches_rfc_vector_byte_for_byte(self):
        # Encoding option 35 (Proxy-Uri) with a 300-byte value must produce the
        # exact hand-crafted RFC 7252 framing stored in the strict fixture:
        # head de (delta=13/length=14), delta ext 16 -> 35, length ext
        # 00 1f -> 269+31 = 300.
        encoded = encode({
            "type": "CON", "code": "0.01", "mid": 10, "token": "",
            "options": [{"number": 35, "value": "41" * 300}],
            "payload": "",
        })
        self.assertEqual(encoded, LONG_LENGTH_HEX)

    def test_encoder_long_delta_is_interoperable(self):
        encoded = encode({
            "type": "CON", "code": "0.01", "mid": 1,
            "options": [{"number": 300, "value": "78"}],
        })
        # number 300 = 269 + 31 -> nibble 14 extension 00 1f; length 1 inline.
        self.assertIn("e1001f78", encoded)
        # An independent RFC-style parse of the emitted bytes agrees.
        data = bytes.fromhex(encoded)
        pos = 4 + (data[0] & 0x0F)
        number = 0
        head = data[pos]
        delta, length = head >> 4, head & 0x0F
        pos += 1
        if delta == 14:
            delta = EXT16_BASE + int.from_bytes(data[pos:pos + 2], "big")
            pos += 2
        length = head & 0x0F  # length nibble is 1 and carries no extension
        number += delta
        self.assertEqual(number, 300)
        self.assertEqual(length, 1)
        self.assertEqual(data[pos:pos + length], b"x")
        # The module's own decoder accepts the stream (unknown even option is
        # skipped) and keeps the message valid.
        msg = decode(data)
        self.assertEqual(msg["code"], "0.01")

    def test_encode_decode_round_trip_long_option(self):
        value = bytes(range(256)) * 2 + b"tail"  # 516 bytes -> 2-byte length ext
        encoded = encode({
            "type": "NON", "code": "2.03", "mid": 0x1234,
            "token": "deadbeef",
            "options": [{"number": 35, "value": value.hex()}],
            "payload": "00ff",
        })
        msg = decode(bytes.fromhex(encoded))
        self.assertEqual(msg["token"], "deadbeef")
        self.assertEqual(msg["payload"], "00ff")
        self.assertEqual([(o["number"], o["value"]) for o in msg["options"]],
                         [(35, value.hex())])

    def test_encode_bad_token_length_reported_as_reject(self):
        # TKL 9 cannot be a valid CoAP token; the encode self-decode surfaces
        # the same protocol error code as decode (README "行为约定").
        report = run_case({
            "name": "encode-tkl9",
            "operations": [{
                "op": "encode",
                "message": {"type": "CON", "code": "0.01", "mid": 1,
                            "token": "00" * 9, "options": [], "payload": ""},
            }],
        })
        r = report["results"][0]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "BAD_TOKEN_LENGTH")
        self.assertTrue(report["valid"])  # protocol rejection, not schema error


def block_part(mid, block_value_hex, payload: bytes, etag=None,
               number=23, mtype="ACK", code="2.05"):
    """Build a correctly-framed Block message via the module's encoder."""
    options = []
    if etag is not None:
        options.append({"number": 4, "value": etag})
    options.append({"number": number, "value": block_value_hex})
    return encode({"type": mtype, "code": code, "mid": mid,
                   "options": options, "payload": payload.hex()})


class BlockReassemblyTest(unittest.TestCase):
    def test_strict_fixture_szx_shrink_reassembles(self):
        # The three parts embed the exact server behaviour from the report:
        #   part 0: Block2 0x09 -> NUM=0 M=1 SZX=1 (32 B), 32 'x'
        #   part 1: Block2 0x28 -> NUM=2 M=1 SZX=0 (16 B), 16 'y'
        #   part 2: Block2 0x30 -> NUM=3 M=0 SZX=0 (16 B),   5 'z'
        # ETag is aa in every part.  Offsets 0 / 2*16=32 / 3*16=48 are
        # contiguous even though SZX shrank.
        parts = [bytes.fromhex(h) for h in STRICT_PARTS]
        result = reassemble("block2", parts)
        expected = b"x" * 32 + b"y" * 16 + b"z" * 5
        self.assertEqual(result["payload"], expected.hex())
        self.assertEqual(result["size"], 53)
        self.assertEqual(result["blocks"], 3)

        report = run_case(STRICT)
        r = result_for(7, report)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["payload"], expected.hex())
        self.assertEqual(r["size"], 53)
        self.assertEqual(r["blocks"], 3)

    def test_szx_shrink_accepts_hex_string_parts(self):
        result = reassemble("block2", list(STRICT_PARTS))
        self.assertEqual(result["size"], 53)

    def test_uniform_blocks_still_reassemble(self):
        # Classic RFC 7959 sequence with fixed 16-byte blocks.
        p0 = block_part(1, "08", b"A" * 16)   # NUM=0 M=1 SZX=0
        p1 = block_part(2, "10", b"tail")     # NUM=1 M=0 SZX=0
        result = reassemble("block2", [p0, p1])
        self.assertEqual(result["payload"], (b"A" * 16 + b"tail").hex())
        self.assertEqual(result["size"], 20)
        self.assertEqual(result["blocks"], 2)

    def test_block1_szx_shrink(self):
        parts = [
            block_part(1, "09", b"x" * 32, number=27, mtype="CON", code="0.01"),
            block_part(2, "28", b"y" * 16, number=27, mtype="CON", code="0.01"),
            block_part(3, "30", b"z" * 5, number=27, mtype="CON", code="0.01"),
        ]
        result = reassemble("block1", parts)
        self.assertEqual(result["size"], 53)
        self.assertEqual(result["blocks"], 3)

    def test_etag_change_rejected(self):
        p0 = block_part(1, "08", b"A" * 16, etag="aa")
        p1 = block_part(2, "10", b"BBBB", etag="bb")
        self.assertEqual(reject_code(lambda: reassemble("block2", [p0, p1])),
                         "ETAG_CHANGED")
        report = run_case({
            "name": "etag-change",
            "operations": [{"op": "reassemble", "block": "block2",
                            "parts": [p0, p1]}],
        })
        r = report["results"][0]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "ETAG_CHANGED")
        self.assertTrue(report["valid"])

    def test_etag_missing_then_present_is_change(self):
        p0 = block_part(1, "08", b"A" * 16, etag="aa")
        p1 = block_part(2, "10", b"BBBB")  # no ETag -> empty comparator value
        self.assertEqual(reject_code(lambda: reassemble("block2", [p0, p1])),
                         "ETAG_CHANGED")

    def test_etag_all_missing_or_all_equal_ok(self):
        r = reassemble("block2", [block_part(1, "08", b"A" * 16),
                                  block_part(2, "10", b"BBBB")])
        self.assertEqual(r["size"], 20)
        r = reassemble("block2", [block_part(1, "08", b"A" * 16, etag="cc"),
                                  block_part(2, "10", b"BBBB", etag="cc")])
        self.assertEqual(r["size"], 20)

    def test_block1_does_not_enforce_etag(self):
        p0 = block_part(1, "08", b"A" * 16, etag="aa", number=27,
                        mtype="CON", code="0.01")
        p1 = block_part(2, "10", b"BBBB", etag="bb", number=27,
                        mtype="CON", code="0.01")
        result = reassemble("block1", [p0, p1])
        self.assertEqual(result["size"], 20)

    def test_missing_block_option(self):
        self.assertEqual(reject_code(
            lambda: reassemble("block2", ["60450001ff6869"])), "BAD_BLOCK")

    def test_szx_seven_reserved(self):
        p = block_part(1, "07", b"x")  # SZX=7
        self.assertEqual(reject_code(lambda: reassemble("block2", [p])),
                         "BAD_BLOCK")

    def test_out_of_order_and_gap(self):
        # NUM=1 arriving before NUM=0 (offset 16 != 0)
        p_first = block_part(1, "10", b"BBBB")
        p_zero = block_part(2, "08", b"A" * 16)
        self.assertEqual(reject_code(
            lambda: reassemble("block2", [p_first, p_zero])), "OUT_OF_ORDER")
        # NUM 0 then NUM 2 with identical 16-byte granularity leaves a gap
        p0 = block_part(1, "08", b"A" * 16)
        p2 = block_part(2, "20", b"C" * 16)   # NUM=2, SZX=0 -> offset 32
        self.assertEqual(reject_code(
            lambda: reassemble("block2", [p0, p2])), "OUT_OF_ORDER")

    def test_extra_block_after_final(self):
        parts = [
            block_part(1, "08", b"A" * 16),
            block_part(2, "10", b"BBBB"),  # M=0 terminates
            block_part(3, "10", b"CC"),
        ]
        self.assertEqual(reject_code(lambda: reassemble("block2", parts)),
                         "EXTRA_BLOCK")

    def test_incomplete_transfer(self):
        self.assertEqual(reject_code(
            lambda: reassemble("block2", [block_part(1, "08", b"A" * 16)])),
            "INCOMPLETE")

    def test_block_size_mismatch(self):
        # M=1 declares a full 16-byte block but only 4 payload bytes follow
        self.assertEqual(reject_code(
            lambda: reassemble("block2", [block_part(1, "08", b"AAAA")])),
            "BLOCK_SIZE_MISMATCH")
        # Payload larger than the declared block size on the final block
        self.assertEqual(reject_code(
            lambda: reassemble("block2", [block_part(1, "00", b"A" * 17)])),
            "BLOCK_SIZE_MISMATCH")

    def test_reassemble_rejects_non_bytes_parts(self):
        with self.assertRaises(CoapError):
            reassemble("block2", [123])


class StrictFixtureReportTest(unittest.TestCase):
    """The committed strict fixture is the full conformance batch."""

    def test_strict_report_sequence(self):
        report = run_case(STRICT)
        self.assertTrue(report["valid"])
        self.assertIsNone(report["error"])
        results = report["results"]
        self.assertEqual(len(results), 8)
        expected = [
            (True, None),            # 0: long two-byte length option decodes
            (False, "BAD_TOKEN_LENGTH"),
            (False, "BAD_EMPTY"),
            (False, "BAD_PAYLOAD_MARKER"),
            (False, "BAD_OPTION"),   # duplicate Uri-Host
            (True, None),            # long two-byte delta -> number 270
            (False, "BAD_OPTION"),   # duplicate Max-Age
            (True, None),            # SZX shrink reassembly
        ]
        for i, (ok, code) in enumerate(expected):
            self.assertEqual(results[i]["ok"], ok, msg=f"op {i}: {results[i]}")
            self.assertEqual(results[i]["error_code"], code, msg=f"op {i}")

    def test_basic_fixture_still_green(self):
        report = fixture("basic_coapwire.json")
        rep = run_case(report)
        self.assertTrue(all(r["ok"] for r in rep["results"]))
        self.assertEqual(rep["results"][3]["size"], 20)


class CliContractTest(unittest.TestCase):
    def test_no_args_exits_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(CHECK)],
            cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stderr)

    def test_fixture_cli_report_structure_and_exit_zero(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(CHECK),
             str(FIXTURES / "strict_coapwire.json")],
            cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        rep = reports[0]
        self.assertEqual(set(rep.keys()), {"file", "name", "valid", "error", "results"})
        self.assertEqual(rep["file"], "strict_coapwire.json")
        self.assertTrue(rep["valid"])
        self.assertIsNone(rep["error"])
        self.assertEqual(len(rep["results"]), 8)
        for r in rep["results"]:
            self.assertEqual(set(r.keys()),
                             {"op", "ok", "error_code", *self._success_keys(r)})

    @staticmethod
    def _success_keys(r):
        if not r["ok"]:
            return set()
        if r["op"] == "decode":
            return {"message"}
        if r["op"] == "encode":
            return {"hex"}
        return {"payload", "size", "blocks"}

    def test_missing_file_report_invalid_and_exit_one(self):
        missing = ROOT / "fixtures" / "does_not_exist.json"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = coapwire_check.main([str(missing)])
        self.assertEqual(rc, 1)
        rep = json.loads(buf.getvalue())[0]
        self.assertEqual(rep["file"], "does_not_exist.json")
        self.assertEqual(rep["name"], "does_not_exist")
        self.assertFalse(rep["valid"])
        self.assertIsNone(rep["results"])
        self.assertIn("No such file", rep["error"])

    def test_schema_violation_raises_coap_error(self):
        # Non-even hex is a Schema problem, not a per-operation rejection.
        with self.assertRaises(CoapError):
            evaluate_case({"name": "bad",
                          "operations": [{"op": "decode", "hex": "nope"}]})
        # Unknown operation is likewise a schema-level failure.
        with self.assertRaises(CoapError):
            evaluate_case({"name": "bad",
                          "operations": [{"op": "frobnicate"}]})

    def test_main_no_args_returns_2(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = coapwire_check.main([])
        self.assertEqual(rc, 2)
        self.assertEqual(buf.getvalue(), "")  # usage goes to stderr


if __name__ == "__main__":
    unittest.main()
