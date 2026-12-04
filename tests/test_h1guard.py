"""Basic unit tests for h1guard."""
import base64
import json
import unittest
from pathlib import Path

from h1guard import (
    FORBIDDEN_TRAILERS,
    HTTPGuardError,
    evaluate_case,
    parse_http1_pipeline,
    parse_http1_request,
)

ROOT = Path(__file__).resolve().parent.parent


def _inspect(raw, **kwargs):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return parse_http1_request(raw, **kwargs)


class BasicH1GuardTest(unittest.TestCase):
    def test_basic_get_request(self):
        case = json.loads((ROOT / "fixtures/basic_h1guard.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["ok"])
        self.assertEqual((r0["method"], r0["target"], r0["host"]), ("GET", "/health", "api.example.com"))

    def test_basic_post_content_length(self):
        case = json.loads((ROOT / "fixtures/basic_h1guard.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual((r1["framing"], r1["body_length"], r1["body_text"]), ("content_length", 11, "hello world"))


class StrictFramingTest(unittest.TestCase):
    BASE = "GET / HTTP/1.1\r\nHost: a.example\r\n\r\n"

    def test_bare_lf_request_line_rejected(self):
        r = _inspect("GET / HTTP/1.1\nHost: a.example\r\n\r\n")
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], 400)

    def test_bare_lf_header_line_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a.example\nX: y\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_bare_cr_in_framing_rejected(self):
        r = _inspect("GET / HTTP/1.1\rX\nHost: a.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_unterminated_final_line_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a.example\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_request_line_double_space_rejected(self):
        r = _inspect("GET  / HTTP/1.1\r\nHost: a.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_request_line_tab_separator_rejected(self):
        r = _inspect("GET\t/ HTTP/1.1\r\nHost: a.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_request_line_two_parts_rejected(self):
        r = _inspect("GET /\r\nHost: a.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_method_must_be_token(self):
        r = _inspect("GE T / HTTP/1.1\r\nHost: a.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_target_visible_ascii_only(self):
        r = _inspect("GET /a b HTTP/1.1\r\nHost: a.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_malformed_version_is_400(self):
        r = _inspect("GET / HTTP/1.1x\r\nHost: a.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_http_1_0_is_505(self):
        r = _inspect("GET / HTTP/1.0\r\nHost: a.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 505))

    def test_http_2_0_is_505(self):
        r = _inspect("GET / HTTP/2.0\r\nHost: a.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 505))

    def test_obs_fold_space_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a.example\r\nX: a\r\n b\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_obs_fold_tab_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a.example\r\nX: a\r\n\tb\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_whitespace_before_colon_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost : a.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_header_without_colon_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a.example\r\nNotAHeader\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_ows_stripped_but_interior_tab_preserved(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a.example\r\nX: \ta b \t\r\n\r\n")
        self.assertTrue(r["ok"])
        self.assertEqual(r["headers"]["x"], ["a b"])

    def test_control_character_in_value_rejected(self):
        r = _inspect(b"GET / HTTP/1.1\r\nHost: a.example\r\nX: a\x01b\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_field_name_case_insensitive_multi_values(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a.example\r\nX-Multi: 1\r\nx-multi: 2\r\n\r\n")
        self.assertTrue(r["ok"])
        self.assertEqual(r["headers"]["x-multi"], ["1", "2"])


class HostHeaderTest(unittest.TestCase):
    def test_missing_host_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_duplicate_host_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a.example\r\nhost: b.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_empty_host_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost:\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_host_with_port_accepted(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: api.example.com:8443\r\n\r\n")
        self.assertTrue(r["ok"])
        self.assertEqual(r["host"], "api.example.com:8443")

    def test_bracketed_ipv6_accepted(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: [::1]:8080\r\n\r\n")
        self.assertTrue(r["ok"])

    def test_bare_ipv6_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: ::1\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_host_with_at_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a@b.example\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_host_with_slash_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a.example/\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_bad_port_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: a.example:70000\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_bad_ipv4_octet_rejected(self):
        r = _inspect("GET / HTTP/1.1\r\nHost: 999.1.1.1\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))


class ContentLengthTransferEncodingTest(unittest.TestCase):
    def test_cl_and_te_together_rejected(self):
        raw = (
            "POST /x HTTP/1.1\r\nHost: a.example\r\n"
            "Content-Length: 5\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"
        )
        r = _inspect(raw)
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_cl_and_te_reversed_order_still_rejected(self):
        raw = (
            "POST /x HTTP/1.1\r\nHost: a.example\r\n"
            "Transfer-Encoding: chunked\r\nContent-Length: 0\r\n\r\n0\r\n\r\n"
        )
        r = _inspect(raw)
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_conflicting_multiple_cl_rejected(self):
        r = _inspect(
            "POST /x HTTP/1.1\r\nHost: a.example\r\n"
            "Content-Length: 5\r\nContent-Length: 10\r\n\r\n1234567890"
        )
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_consistent_multiple_cl_accepted(self):
        r = _inspect(
            "POST /x HTTP/1.1\r\nHost: a.example\r\n"
            "Content-Length: 5\r\nContent-Length: 5\r\n\r\nabcde"
        )
        self.assertTrue(r["ok"])
        self.assertEqual(r["content_length"], 5)
        self.assertEqual(r["body_text"], "abcde")

    def test_comma_separated_consistent_cl_accepted(self):
        r = _inspect(
            "POST /x HTTP/1.1\r\nHost: a.example\r\nContent-Length: 5, 5\r\n\r\nabcde"
        )
        self.assertTrue(r["ok"])
        self.assertEqual(r["content_length"], 5)

    def test_cl_plus_sign_rejected(self):
        r = _inspect("POST /x HTTP/1.1\r\nHost: a.example\r\nContent-Length: +5\r\n\r\nabcde")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_cl_empty_list_item_rejected(self):
        r = _inspect("POST /x HTTP/1.1\r\nHost: a.example\r\nContent-Length: 5,\r\n\r\nabcde")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_cl_truncated_body_is_400(self):
        r = _inspect("POST /x HTTP/1.1\r\nHost: a.example\r\nContent-Length: 9\r\n\r\nabc")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_cl_oversized_body_is_413(self):
        r = _inspect(
            "POST /x HTTP/1.1\r\nHost: a.example\r\nContent-Length: 10\r\n\r\n0123456789",
            max_body_bytes=4,
        )
        self.assertEqual((r["ok"], r["status"]), (False, 413))

    def test_te_chunked_then_gzip_rejected(self):
        r = _inspect(
            "POST /x HTTP/1.1\r\nHost: a.example\r\n"
            "Transfer-Encoding: chunked, gzip\r\n\r\n0\r\n\r\n"
        )
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_te_double_chunked_rejected(self):
        r = _inspect(
            "POST /x HTTP/1.1\r\nHost: a.example\r\n"
            "Transfer-Encoding: chunked, chunked\r\n\r\n0\r\n\r\n"
        )
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_te_gzip_without_chunked_rejected(self):
        r = _inspect(
            "POST /x HTTP/1.1\r\nHost: a.example\r\nTransfer-Encoding: gzip\r\n\r\n0\r\n\r\n"
        )
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_te_unknown_coding_rejected(self):
        r = _inspect(
            "POST /x HTTP/1.1\r\nHost: a.example\r\n"
            "Transfer-Encoding: gzip, bogus, chunked\r\n\r\n0\r\n\r\n"
        )
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_te_empty_coding_item_rejected(self):
        r = _inspect(
            "POST /x HTTP/1.1\r\nHost: a.example\r\n"
            "Transfer-Encoding: ,chunked\r\n\r\n0\r\n\r\n"
        )
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_te_gzip_before_chunked_accepted(self):
        r = _inspect(
            "POST /x HTTP/1.1\r\nHost: a.example\r\n"
            "Transfer-Encoding: gzip, chunked\r\n\r\n0\r\n\r\n"
        )
        self.assertTrue(r["ok"])
        self.assertEqual(r["transfer_encodings"], ["gzip", "chunked"])


class ChunkedDecodingTest(unittest.TestCase):
    HEAD = "POST /up HTTP/1.1\r\nHost: a.example\r\nTransfer-Encoding: chunked\r\n\r\n"

    def test_basic_chunks_and_terminator(self):
        r = _inspect(self.HEAD + "4\r\nping\r\n4\r\npong\r\n0\r\n\r\n")
        self.assertTrue(r["ok"])
        self.assertEqual(r["body_text"], "pingpong")
        self.assertEqual([c["size"] for c in r["chunks"]], [4, 4, 0])
        self.assertEqual(r["framing"], "chunked")
        self.assertEqual(r["trailing_bytes"], 0)

    def test_uppercase_hex_and_zero_padding_accepted(self):
        r = _inspect(self.HEAD + "000A\r\n0123456789\r\n0\r\n\r\n")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["body_length"], 10)

    def test_signed_chunk_size_rejected(self):
        r = _inspect(self.HEAD + "+5\r\nhello\r\n0\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_0x_prefix_rejected(self):
        r = _inspect(self.HEAD + "0x5\r\nhello\r\n0\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_leading_whitespace_chunk_size_rejected(self):
        r = _inspect(self.HEAD + " 5\r\nhello\r\n0\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_trailing_whitespace_without_ext_rejected(self):
        r = _inspect(self.HEAD + "5 \r\nhello\r\n0\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_non_hex_chunk_size_rejected(self):
        r = _inspect(self.HEAD + "zz\r\nhello\r\n0\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_chunk_extensions_validated_and_ignored(self):
        r = _inspect(self.HEAD + '6;ext="v1;v2";flag\r\nHello!\r\n0;end=1\r\n\r\n')
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["body_text"], "Hello!")
        self.assertEqual(r["chunks"][0]["ext"], ';ext="v1;v2";flag')
        self.assertEqual(r["chunks"][1]["ext"], ";end=1")

    def test_malformed_chunk_extension_rejected(self):
        r = _inspect(self.HEAD + "5;=bad\r\nhello\r\n0\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_unterminated_quoted_extension_rejected(self):
        r = _inspect(self.HEAD + '5;x="abc\r\nhello\r\n0\r\n\r\n')
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_bare_lf_inside_chunk_data_allowed(self):
        r = _inspect(self.HEAD + "6\r\nHello\n\r\n0\r\n\r\n")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["body_text"], "Hello\n")

    def test_wrong_chunk_terminator_rejected(self):
        r = _inspect(self.HEAD + "1\r\na\n\r\n0\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_truncated_chunk_data_rejected(self):
        r = _inspect(self.HEAD + "5\r\nabc\r\n0\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_truncated_stream_before_terminator_rejected(self):
        r = _inspect(self.HEAD + "5\r\nhello")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_oversized_chunk_is_413(self):
        r = _inspect(self.HEAD + "5\r\nhello\r\n0\r\n\r\n", max_body_bytes=3)
        self.assertEqual((r["ok"], r["status"]), (False, 413))

    def test_trailer_merged_and_allowed(self):
        r = _inspect(self.HEAD + "1\r\na\r\n0\r\nX-Digest: abc\r\nX-Check: ok\r\n\r\n")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["trailers"]["x-digest"], ["abc"])
        self.assertEqual(r["merged_headers"]["x-check"], ["ok"])
        self.assertNotIn("x-digest", r["headers"])

    def test_trailer_does_not_overwrite_header(self):
        raw = (
            "POST /up HTTP/1.1\r\nHost: a.example\r\nTransfer-Encoding: chunked\r\n"
            "X-Trace: hdr\r\n\r\n1\r\na\r\n0\r\nX-Trace: tlr\r\n\r\n"
        )
        r = _inspect(raw)
        self.assertTrue(r["ok"])
        self.assertEqual(r["merged_headers"]["x-trace"], ["hdr", "tlr"])
        self.assertEqual(r["headers"]["x-trace"], ["hdr"])

    def test_forbidden_trailer_rejected(self):
        for name in FORBIDDEN_TRAILERS:
            r = _inspect(self.HEAD + "1\r\na\r\n0\r\n" + name + ": x\r\n\r\n")
            self.assertFalse(r["ok"], name)
            self.assertEqual(r["status"], 400, name)

    def test_trailer_obs_fold_rejected(self):
        r = _inspect(self.HEAD + "0\r\nX: a\r\n b\r\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))

    def test_trailer_bare_lf_rejected(self):
        r = _inspect(self.HEAD + "0\r\nX: a\n\r\n")
        self.assertEqual((r["ok"], r["status"]), (False, 400))


class PipelineTest(unittest.TestCase):
    def test_two_pipelined_requests_split(self):
        raw = (
            "POST /s1 HTTP/1.1\r\nHost: gw.example\r\nContent-Length: 4\r\n\r\nping"
            "POST /s2 HTTP/1.1\r\nHost: gw.example\r\nTransfer-Encoding: chunked\r\n\r\n"
            "4\r\npong\r\n0\r\n\r\n"
        )
        rep = parse_http1_pipeline(raw.encode("utf-8"))
        self.assertTrue(rep["ok"])
        self.assertEqual(len(rep["requests"]), 2)
        self.assertEqual(rep["requests"][0]["target"], "/s1")
        self.assertEqual(rep["requests"][1]["body_text"], "pong")
        self.assertEqual(rep["requests"][1]["trailers"], {})

    def test_empty_stream_rejected(self):
        rep = parse_http1_pipeline(b"")
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["requests"][0]["status"], 400)

    def test_pipeline_stops_at_first_rejection(self):
        raw = (
            "GET /good HTTP/1.1\r\nHost: a.example\r\n\r\n"
            "GET /bad HTTP/1.1\r\nhost: x.example\r\nHost: y.example\r\n\r\n"
            "GET /never HTTP/1.1\r\nHost: a.example\r\n\r\n"
        )
        rep = parse_http1_pipeline(raw.encode("utf-8"))
        self.assertFalse(rep["ok"])
        self.assertEqual(len(rep["requests"]), 2)
        self.assertTrue(rep["requests"][0]["ok"])
        self.assertFalse(rep["requests"][1]["ok"])

    def test_single_request_in_pipeline(self):
        rep = parse_http1_pipeline(b"GET / HTTP/1.1\r\nHost: a.example\r\n\r\n")
        self.assertTrue(rep["ok"])
        self.assertEqual(len(rep["requests"]), 1)


class EvaluatorSchemaTest(unittest.TestCase):
    def test_invalid_case_structure(self):
        rep = evaluate_case({"name": "x"})
        self.assertFalse(rep["valid"])
        self.assertEqual(rep["results"], [])

    def test_unknown_op_rejected(self):
        rep = evaluate_case({"operations": [{"op": "nope", "raw": ""}]})
        self.assertFalse(rep["valid"])

    def test_raw_and_b64_together_rejected(self):
        rep = evaluate_case({"operations": [{"op": "inspect", "raw": "x", "raw_b64": "eA=="}]})
        self.assertFalse(rep["valid"])

    def test_neither_raw_nor_b64_rejected(self):
        rep = evaluate_case({"operations": [{"op": "inspect"}]})
        self.assertFalse(rep["valid"])

    def test_bad_b64_rejected(self):
        rep = evaluate_case({"operations": [{"op": "inspect", "raw_b64": "###notb64###"}]})
        self.assertFalse(rep["valid"])

    def test_bad_max_body_bytes_rejected(self):
        rep = evaluate_case({
            "operations": [{
                "op": "inspect",
                "raw": "GET / HTTP/1.1\r\nHost: a.example\r\n\r\n",
                "max_body_bytes": -1,
            }]
        })
        self.assertFalse(rep["valid"])

    def test_bool_max_body_bytes_rejected(self):
        rep = evaluate_case({
            "operations": [{
                "op": "inspect",
                "raw": "GET / HTTP/1.1\r\nHost: a.example\r\n\r\n",
                "max_body_bytes": True,
            }]
        })
        self.assertFalse(rep["valid"])

    def test_b64_roundtrip_operation(self):
        raw = b"GET / HTTP/1.1\r\nHost: a.example\r\n\r\n"
        rep = evaluate_case({"operations": [{"op": "inspect", "raw_b64": base64.b64encode(raw).decode()}]})
        self.assertTrue(rep["valid"])
        self.assertTrue(rep["results"][0]["ok"])

    def test_http_rejection_keeps_case_valid(self):
        rep = evaluate_case({
            "operations": [{"op": "inspect", "raw": "GET / HTTP/1.1\r\n\r\n"}]
        })
        self.assertTrue(rep["valid"])
        self.assertFalse(rep["results"][0]["ok"])
        self.assertEqual(rep["results"][0]["status"], 400)

    def test_guard_error_carries_status(self):
        err = HTTPGuardError(413, "too large")
        self.assertEqual(err.status, 413)
        self.assertEqual(str(err), "too large")


if __name__ == "__main__":
    unittest.main()
