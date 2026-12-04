import json
import struct
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fcgistream import decode_nv, encode_nv, parse_stream  # noqa: E402


# --- Frame construction helpers --------------------------------------------

def frame(rec_type, request_id, body=b"", padding_len=0, version=1):
    """Build one FastCGI record (header + body + zeroed padding)."""
    header = struct.pack(">BBHHBB", version, rec_type, request_id,
                         len(body), padding_len, 0)
    return header + body + (b"\x00" * padding_len)


def nv_hex(pairs):
    return encode_nv(pairs)["hex"]


def begin(request_id, role=1, keep_conn=False, padding_len=0):
    flags = 1 if keep_conn else 0
    body = struct.pack(">HB5x", role, flags)
    return frame(1, request_id, body, padding_len)


def abort(request_id):
    return frame(2, request_id)


def end(request_id, app_status=0, protocol_status=1):
    body = struct.pack(">IB3x", app_status, protocol_status)
    return frame(3, request_id, body)


def params(request_id, data=b"", padding_len=0):
    return frame(4, request_id, data, padding_len)


def stdin(request_id, data=b"", padding_len=0):
    return frame(5, request_id, data, padding_len)


def stdout(request_id, data=b"", padding_len=0):
    return frame(6, request_id, data, padding_len)


def stderr(request_id, data=b""):
    return frame(7, request_id, data)


def data_rec(request_id, data=b""):
    return frame(8, request_id, data)


def get_values(pairs, request_id=0, padding_len=0):
    return frame(9, request_id, bytes.fromhex(nv_hex(pairs)), padding_len)


def unknown_type(bad_type):
    return frame(11, 0, struct.pack(">B7x", bad_type))


class TestNameValueCodec(unittest.TestCase):
    def test_short_lengths_one_byte(self):
        res = encode_nv([{"name": "AB", "value": "xy"}])
        self.assertTrue(res["ok"])
        self.assertEqual(res["hex"], "0202" + "4142" + "7879")
        self.assertEqual(decode_nv(bytes.fromhex(res["hex"])), {"AB": "xy"})

    def test_boundary_127_uses_one_byte(self):
        value = "v" * 127
        res = encode_nv([{"name": "K", "value": value}])
        raw = bytes.fromhex(res["hex"])
        # 1-byte name length, 1-byte value length (127 < 128).
        self.assertEqual(raw[:2], b"\x01\x7f")
        self.assertEqual(decode_nv(raw), {"K": value})

    def test_boundary_128_uses_four_bytes(self):
        value = "v" * 128
        res = encode_nv([{"name": "K", "value": value}])
        raw = bytes.fromhex(res["hex"])
        self.assertEqual(raw[:5], b"\x01\x80\x00\x00\x80")
        self.assertEqual(decode_nv(raw), {"K": value})

    def test_long_name_and_value(self):
        name = "n" * 200
        value = "x" * 300
        res = encode_nv([{"name": name, "value": value}])
        raw = bytes.fromhex(res["hex"])
        self.assertEqual(raw[:4], b"\x80\x00\x00\xc8")
        self.assertEqual(decode_nv(raw), {name: value})

    def test_empty_name_and_value(self):
        res = encode_nv([{"name": "", "value": ""}])
        self.assertEqual(res["hex"], "0000")
        self.assertEqual(decode_nv(b"\x00\x00"), {"": ""})

    def test_multiple_pairs_roundtrip(self):
        pairs = [{"name": "A", "value": "1"},
                 {"name": "LONG", "value": "z" * 200},
                 {"name": "B", "value": ""}]
        raw = bytes.fromhex(encode_nv(pairs)["hex"])
        self.assertEqual(decode_nv(raw),
                         {"A": "1", "LONG": "z" * 200, "B": ""})

    def test_invalid_pair_shapes(self):
        self.assertFalse(encode_nv("nope")["ok"])
        self.assertEqual(encode_nv([{"name": "A"}])["error_code"], "INVALID_NV")
        self.assertEqual(encode_nv([{"name": 1, "value": "v"}])["error_code"],
                         "INVALID_NV")

    def test_decode_truncated_length_word(self):
        # High bit set promises a 4-byte length word, only 2 bytes follow.
        with self.assertRaises(Exception):
            decode_nv(b"\x80\x00")

    def test_decode_pair_runs_past_buffer(self):
        # Claims a 10-byte value but none is present.
        with self.assertRaises(Exception):
            decode_nv(b"\x01\x0aK")

    def test_decode_non_utf8_payload(self):
        raw = b"\x01\x01K\xff"
        with self.assertRaises(Exception):
            decode_nv(raw)


class TestPaddingAndFraming(unittest.TestCase):
    def test_padding_is_skipped_between_records(self):
        stream = begin(1, padding_len=5)
        stream += params(1, bytes.fromhex(nv_hex([{"name": "K", "value": "V"}])),
                         padding_len=7)
        stream += params(1)  # close params
        res = parse_stream(stream.hex())
        self.assertTrue(res["ok"], res["error_code"])
        self.assertEqual(res["record_count"], 3)
        req = res["requests"][0]
        self.assertEqual(req["params"], {"K": "V"})
        self.assertTrue(req["params_closed"])

    def test_truncated_header(self):
        res = parse_stream(b"\x01\x01\x00".hex())
        self.assertEqual(res["error_code"], "TRUNCATED")

    def test_truncated_body(self):
        # Header promises 8 bytes of body but only 4 bytes follow.
        header = struct.pack(">BBHHBB", 1, 1, 1, 8, 0, 0)
        res = parse_stream((header + b"\x00\x01\x01\x00").hex())
        self.assertEqual(res["error_code"], "TRUNCATED")

    def test_truncated_padding(self):
        good = begin(1, padding_len=4)
        res = parse_stream(good[:-2].hex())  # remove half the padding
        self.assertEqual(res["error_code"], "TRUNCATED")

    def test_invalid_hex(self):
        self.assertEqual(parse_stream("zzzz")["error_code"], "INVALID_HEX")
        self.assertEqual(parse_stream("abc")["error_code"], "INVALID_HEX")

    def test_empty_stream_is_valid(self):
        res = parse_stream("")
        self.assertTrue(res["ok"])
        self.assertEqual(res["record_count"], 0)
        self.assertEqual(res["requests"], [])
        self.assertEqual(res["management"], [])

    def test_invalid_version(self):
        res = parse_stream(frame(1, 1, struct.pack(">HB5x", 1, 0), version=2).hex())
        self.assertEqual(res["error_code"], "INVALID_VERSION")

    def test_unknown_record_type(self):
        res = parse_stream(frame(99, 1, b"").hex())
        self.assertEqual(res["error_code"], "INVALID_TYPE")

    def test_management_record_with_nonzero_request_id(self):
        res = parse_stream(get_values([{"name": "X", "value": "Y"}], request_id=7).hex())
        self.assertEqual(res["error_code"], "INVALID_REQUEST_ID")

    def test_application_record_with_zero_request_id(self):
        res = parse_stream(frame(4, 0, b"").hex())
        self.assertEqual(res["error_code"], "INVALID_REQUEST_ID")


class TestFixedBodyLengths(unittest.TestCase):
    def test_begin_request_wrong_body_length(self):
        res = parse_stream(frame(1, 1, b"\x00\x01").hex())
        self.assertEqual(res["error_code"], "INVALID_BODY_LENGTH")

    def test_end_request_wrong_body_length(self):
        stream = begin(1) + frame(3, 1, b"\x00" * 4)
        res = parse_stream(stream.hex())
        self.assertEqual(res["error_code"], "INVALID_BODY_LENGTH")

    def test_abort_with_nonempty_body(self):
        stream = begin(1) + frame(2, 1, b"\x01")
        res = parse_stream(stream.hex())
        self.assertEqual(res["error_code"], "INVALID_BODY_LENGTH")

    def test_unknown_type_wrong_body_length(self):
        res = parse_stream(frame(11, 0, b"\x05").hex())
        self.assertEqual(res["error_code"], "INVALID_BODY_LENGTH")


class TestRequestStateValidation(unittest.TestCase):
    def test_duplicate_begin_request(self):
        stream = begin(1) + begin(1)
        res = parse_stream(stream.hex())
        self.assertEqual(res["error_code"], "DUPLICATE_REQUEST")
        self.assertEqual(res["record_count"], 2)

    def test_record_for_unknown_request(self):
        res = parse_stream(params(42, b"\x00").hex())
        self.assertEqual(res["error_code"], "UNKNOWN_REQUEST")

    def test_abort_unknown_request(self):
        res = parse_stream(abort(9).hex())
        self.assertEqual(res["error_code"], "UNKNOWN_REQUEST")

    def test_stream_write_after_close(self):
        stream = begin(1) + stdin(1) + stdin(1, b"abc")
        res = parse_stream(stream.hex())
        self.assertEqual(res["error_code"], "STREAM_ALREADY_CLOSED")

    def test_double_close_is_error(self):
        stream = begin(1) + stdin(1) + stdin(1)
        res = parse_stream(stream.hex())
        self.assertEqual(res["error_code"], "STREAM_ALREADY_CLOSED")

    def test_params_write_after_close(self):
        stream = begin(1) + params(1) + params(1, b"\x00")
        res = parse_stream(stream.hex())
        self.assertEqual(res["error_code"], "STREAM_ALREADY_CLOSED")

    def test_write_after_end_request(self):
        stream = begin(1) + end(1) + stdout(1, b"hi")
        res = parse_stream(stream.hex())
        self.assertEqual(res["error_code"], "STREAM_ALREADY_CLOSED")

    def test_malformed_nv_on_params_close(self):
        # A length word promising data that never arrives, then close record.
        stream = begin(1) + params(1, b"\x01\x0aK") + params(1)
        res = parse_stream(stream.hex())
        self.assertEqual(res["error_code"], "INVALID_NV")


class TestMultiplexingAndReassembly(unittest.TestCase):
    def test_interleaved_streams_are_reassembled_per_request(self):
        stream = b"".join([
            begin(1, role=1),
            begin(2, role=3),
            stdin(1, b"aa"),
            stdin(2, b"111"),
            stdin(1, b"bb"),
            stdout(2, b"out2"),
            stdin(1),
            stdin(2),
            end(2, app_status=7, protocol_status=1),
            stdout(1, b"hello"),
            stdout(1),
            end(1, protocol_status=4),
        ])
        res = parse_stream(stream.hex())
        self.assertTrue(res["ok"], res["error_code"])
        self.assertEqual(res["record_count"], 12)
        r1, r2 = res["requests"]
        self.assertEqual(r1["request_id"], 1)
        self.assertEqual(r1["role"], "RESPONDER")
        self.assertEqual(bytes.fromhex(r1["stdin_hex"]), b"aabb")
        self.assertTrue(r1["stdin_closed"])
        self.assertEqual(bytes.fromhex(r1["stdout_hex"]), b"hello")
        self.assertTrue(r1["stdout_closed"])
        self.assertEqual(r1["end_request"]["protocol_status"], 4)
        self.assertEqual(r1["end_request"]["protocol_status_name"], "UNKNOWN_ROLE")
        self.assertEqual(r2["request_id"], 2)
        self.assertEqual(r2["role"], "FILTER")
        self.assertEqual(bytes.fromhex(r2["stdin_hex"]), b"111")
        self.assertEqual(bytes.fromhex(r2["stdout_hex"]), b"out2")
        self.assertEqual(r2["end_request"]["app_status"], 7)
        self.assertEqual(r2["end_request"]["protocol_status_name"], "REQUEST_COMPLETE")

    def test_params_pair_spanning_records_with_4byte_lengths(self):
        big_value = "z" * 300
        nv = bytes.fromhex(nv_hex([{"name": "BIG", "value": big_value}]))
        # Split the single NV pair across three PARAMS records.
        parts = [nv[:10], nv[10:100], nv[100:]]
        stream = begin(1)
        for part in parts:
            stream += params(1, part, padding_len=3)
        stream += params(1)
        res = parse_stream(stream.hex())
        self.assertTrue(res["ok"], res["error_code"])
        req = res["requests"][0]
        self.assertTrue(req["params_closed"])
        self.assertEqual(req["params"], {"BIG": big_value})

    def test_abort_request_marks_request(self):
        stream = begin(2) + abort(2)
        res = parse_stream(stream.hex())
        req = res["requests"][0]
        self.assertTrue(req["aborted"])
        self.assertIsNone(req["end_request"])

    def test_params_without_explicit_close_are_flushed(self):
        nv = bytes.fromhex(nv_hex([{"name": "K", "value": "V"}]))
        stream = begin(1) + params(1, nv)
        res = parse_stream(stream.hex())
        self.assertTrue(res["ok"], res["error_code"])
        req = res["requests"][0]
        self.assertEqual(req["params"], {"K": "V"})
        self.assertFalse(req["params_closed"])

    def test_stderr_and_data_closed_state_enforced(self):
        stream = begin(1) + stderr(1) + stderr(1, b"x")
        self.assertEqual(parse_stream(stream.hex())["error_code"],
                         "STREAM_ALREADY_CLOSED")
        stream = begin(1) + data_rec(1) + data_rec(1, b"x")
        self.assertEqual(parse_stream(stream.hex())["error_code"],
                         "STREAM_ALREADY_CLOSED")


class TestManagementRecords(unittest.TestCase):
    def test_get_values_and_result(self):
        stream = get_values([
            {"name": "FCGI_MAX_CONNS", "value": ""},
            {"name": "FCGI_MPXS_CONNS", "value": "1"},
        ], padding_len=2)
        stream += frame(10, 0, bytes.fromhex(nv_hex([
            {"name": "FCGI_MAX_CONNS", "value": "10"},
        ])))
        res = parse_stream(stream.hex())
        self.assertTrue(res["ok"], res["error_code"])
        self.assertEqual(res["record_count"], 2)
        self.assertEqual(res["management"][0], {
            "type": "GET_VALUES",
            "values": {"FCGI_MAX_CONNS": "", "FCGI_MPXS_CONNS": "1"},
        })
        self.assertEqual(res["management"][1]["type"], "GET_VALUES_RESULT")
        self.assertEqual(res["management"][1]["values"]["FCGI_MAX_CONNS"], "10")
        self.assertEqual(res["requests"], [])

    def test_unknown_type_record(self):
        res = parse_stream(unknown_type(77).hex())
        self.assertTrue(res["ok"])
        self.assertEqual(res["management"][0],
                         {"type": "UNKNOWN_TYPE", "values": {}, "unknown_type": 77})

    def test_malformed_management_nv(self):
        res = parse_stream(frame(9, 0, b"\x01\x09K").hex())
        self.assertEqual(res["error_code"], "INVALID_NV")


class TestCliFixtures(unittest.TestCase):
    def _run_cli(self, *paths):
        return subprocess.run(
            [sys.executable, "-B", "fcgistream_check.py", *paths],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )

    def test_basic_fixture(self):
        proc = self._run_cli("fixtures/basic_fcgistream.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        r0 = rep["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual(r0["record_count"], 4)
        self.assertEqual(r0["requests"][0]["role"], "RESPONDER")
        self.assertEqual(r0["requests"][0]["params"]["REQUEST_METHOD"], "GET")
        self.assertTrue(r0["requests"][0]["stdin_closed"])

    def test_strict_fixture_full_reassembly(self):
        proc = self._run_cli("fixtures/strict_fcgistream.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rep = json.loads(proc.stdout)[0]
        self.assertTrue(rep["valid"])
        parsed, encoded = rep["results"]

        self.assertEqual(parsed["record_count"], 8)
        self.assertEqual(parsed["management"], [
            {"type": "GET_VALUES", "values": {"FCGI_MAX_CONNS": ""}},
        ])
        r1, r2 = parsed["requests"]
        self.assertEqual(r1["request_id"], 1)
        self.assertEqual(r1["role"], "RESPONDER")
        self.assertTrue(r1["keep_conn"])
        self.assertTrue(r1["params_closed"])
        self.assertEqual(len(r1["params"]["COOKIE"]), 140)
        self.assertEqual(r1["params"]["PATH_INFO"], "/health")
        self.assertEqual(r1["end_request"]["app_status"], 0)
        self.assertEqual(r2["request_id"], 2)
        self.assertEqual(r2["role"], "FILTER")
        self.assertFalse(r2["keep_conn"])
        self.assertTrue(r2["aborted"])
        self.assertIsNone(r2["end_request"])

        # encode_nv must emit the 4-byte length for the 128-byte value.
        self.assertTrue(encoded["ok"])
        raw = bytes.fromhex(encoded["hex"])
        self.assertEqual(raw[:5], b"\x03\x80\x00\x00\x80")
        self.assertEqual(decode_nv(raw)["KEY"], "z" * 128)

    def test_both_fixtures_together_exit_zero(self):
        proc = self._run_cli("fixtures/basic_fcgistream.json",
                             "fixtures/strict_fcgistream.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_fcgistream", "strict_fcgistream"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_no_args_exit_2(self):
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
