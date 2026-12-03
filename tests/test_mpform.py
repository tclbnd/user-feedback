"""Unit tests for the mpform multipart/form-data parser.

Covers the RFC 7578 / RFC 2046 / RFC 8187 rules called out in README.md:
boundary validation (quoting, length, bchars), delimiter framing and CRLF
ownership, chunk-invariant streaming, part-header casing/duplicates,
Content-Disposition validation, RFC 8187 filename* priority and filename
hardening, and the ``_charset_`` fallback.  Also locks the golden behaviour of
``fixtures/strict_rfc7578.json``.
"""
import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mpform import (  # noqa: E402
    MultipartError,
    MultipartStreamParser,
    evaluate_case,
    extract_boundary,
    parse_content_disposition,
    parse_multipart,
    parse_multipart_chunks,
    parse_part_headers,
    decode_ext_value,
    validate_filename,
)

FIXTURES = ROOT / "fixtures"


def build_body(parts, boundary="B", close=True):
    """Build a well-formed multipart body from ``(headers, body)`` pairs.

    ``headers`` is a list of ``(name, value)`` tuples (or a raw header block
    ``str``).  Header lines are joined with CRLF without a trailing line break;
    the following ``\\r\\n\\r\\n`` is the header/body separator whose first
    CRLF terminates the last header line.
    """
    out = [f"--{boundary}\r\n".encode("latin-1")]
    for index, (headers, body) in enumerate(parts):
        if isinstance(headers, str):
            head_bytes = headers.encode("latin-1")
        else:
            head_bytes = "\r\n".join(f"{k}: {v}" for k, v in headers).encode("latin-1")
        if isinstance(body, str):
            body = body.encode("utf-8")
        out.append(head_bytes)
        out.append(b"\r\n\r\n")
        out.append(body)
        if index < len(parts) - 1:
            out.append(f"\r\n--{boundary}\r\n".encode("latin-1"))
        else:
            tail = f"\r\n--{boundary}--\r\n" if close else f"\r\n--{boundary}\r\n"
            out.append(tail.encode("latin-1"))
    return b"".join(out)


def parse_body(body, boundary="B", policy="reject", max_parts=64, content_type=None):
    ct = content_type or f"multipart/form-data; boundary={boundary}"
    if isinstance(body, str):
        body = body.encode("utf-8")
    return parse_multipart(ct, body, filename_policy=policy, max_parts=max_parts)


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class BoundaryExtractionTests(unittest.TestCase):
    def test_plain_boundary(self):
        self.assertEqual(
            extract_boundary("multipart/form-data; boundary=BOUND1"), "BOUND1"
        )

    def test_quoted_boundary_is_unquoted(self):
        ct = 'multipart/form-data; boundary="bound (a/b): 1"'
        self.assertEqual(extract_boundary(ct), "bound (a/b): 1")

    def test_quoted_boundary_with_escapes(self):
        ct = 'multipart/form-data; boundary="a\\(b\\)c"'
        self.assertEqual(extract_boundary(ct), "a(b)c")

    def test_parameter_and_media_case_insensitive(self):
        self.assertEqual(
            extract_boundary("MULTIPART/FORM-DATA; BOUNDARY=XyZ"), "XyZ"
        )

    def test_semicolon_inside_quoted_boundary_is_parsed_then_rejected(self):
        # The quote-aware tokenizer must not split on the ';' inside quotes;
        # the whole unquoted value is then checked against RFC 2046 bchars,
        # which do not include ';'.
        ct = 'multipart/form-data; boundary="a;b=c"'
        with self.assertRaises(MultipartError) as ctx:
            extract_boundary(ct)
        self.assertEqual(ctx.exception.code, "INVALID_BOUNDARY")

    def test_missing_boundary(self):
        with self.assertRaises(MultipartError) as ctx:
            extract_boundary("multipart/form-data")
        self.assertEqual(ctx.exception.code, "INVALID_BOUNDARY")

    def test_empty_quoted_boundary(self):
        with self.assertRaises(MultipartError) as ctx:
            extract_boundary('multipart/form-data; boundary=""')
        self.assertEqual(ctx.exception.code, "INVALID_BOUNDARY")

    def test_duplicate_boundary(self):
        with self.assertRaises(MultipartError) as ctx:
            extract_boundary("multipart/form-data; boundary=A; boundary=B")
        self.assertEqual(ctx.exception.code, "INVALID_BOUNDARY")

    def test_non_form_data_media_type(self):
        with self.assertRaises(MultipartError) as ctx:
            extract_boundary("multipart/mixed; boundary=X")
        self.assertEqual(ctx.exception.code, "INVALID_CONTENT_TYPE")

    def test_length_limit_is_70(self):
        self.assertEqual(
            extract_boundary("multipart/form-data; boundary=" + "a" * 70),
            "a" * 70,
        )
        with self.assertRaises(MultipartError) as ctx:
            extract_boundary("multipart/form-data; boundary=" + "a" * 71)
        self.assertEqual(ctx.exception.code, "INVALID_BOUNDARY")

    def test_illegal_boundary_character(self):
        with self.assertRaises(MultipartError) as ctx:
            extract_boundary("multipart/form-data; boundary=bad@boundary")
        self.assertEqual(ctx.exception.code, "INVALID_BOUNDARY")

    def test_trailing_space_boundary_rejected(self):
        with self.assertRaises(MultipartError) as ctx:
            extract_boundary('multipart/form-data; boundary="abc "')
        self.assertEqual(ctx.exception.code, "INVALID_BOUNDARY")


class FramingTests(unittest.TestCase):
    def test_preamble_epilogue_and_colliding_substrings(self):
        # Mirrors strict_rfc7578 op 0: quoted boundary with spaces, an inline
        # occurrence in the preamble/body and a ``--Bextra`` prefix collision.
        body = (
            "ignored preamble --B inline\r\n"
            "--B\r\n"
            'Content-Disposition: form-data; name="body"\r\n'
            "\r\n"
            "inline --B stays\r\n"
            "--Bextra\r\n"
            "\r\n"
            "--B--\r\n"
            "ignored epilogue\r\n"
            "--B\r\n"
        ).encode()
        result = parse_body(body, boundary="B")
        self.assertEqual(result["boundary"], "B")
        self.assertEqual(result["part_count"], 1)
        expected_body = "inline --B stays\r\n--Bextra\r\n"
        self.assertEqual(result["fields"]["body"], [expected_body])
        part = result["parts"][0]
        self.assertEqual(part["size"], len(expected_body.encode("utf-8")))
        self.assertEqual(
            part["sha256"],
            hashlib.sha256(expected_body.encode("utf-8")).hexdigest(),
        )

    def test_single_pre_boundary_crlf_is_delimiter_owned(self):
        body = build_body([
            ([("Content-Disposition", 'form-data; name="a"')], "hello"),
        ])
        result = parse_body(body)
        self.assertEqual(result["fields"]["a"], ["hello"])
        self.assertEqual(result["parts"][0]["size"], 5)

    def test_extra_trailing_newline_remains_in_body(self):
        body = (
            "--B\r\n"
            'Content-Disposition: form-data; name="a"\r\n'
            "\r\n"
            "line1\r\n"
            "\r\n"
            "--B--\r\n"
        ).encode()
        result = parse_body(body)
        self.assertEqual(result["fields"]["a"], ["line1\r\n"])

    def test_lf_line_endings_and_collision(self):
        body = (
            "preamble --B inline\n"
            "--B\n"
            'Content-Disposition: form-data; name="a"\n'
            "\n"
            "body line1\n"
            "--Bextra\n"
            "\n"
            "--B--\n"
            "epilogue\n"
        ).encode()
        result = parse_body(body)
        self.assertEqual(result["fields"]["a"], ["body line1\n--Bextra\n"])

    def test_transport_padding_after_delimiter(self):
        body = (
            "--B   \r\n"
            'Content-Disposition: form-data; name="a"\r\n'
            "\r\n"
            "x\r\n"
            "--B--\t \r\n"
        ).encode()
        result = parse_body(body)
        self.assertEqual(result["fields"]["a"], ["x"])

    def test_close_delimiter_at_eof_without_line_ending(self):
        body = b'--B\r\nContent-Disposition: form-data; name="a"\r\n\r\nx\r\n--B--'
        result = parse_body(body)
        self.assertEqual(result["fields"]["a"], ["x"])

    def test_missing_opening_boundary(self):
        with self.assertRaises(MultipartError) as ctx:
            parse_body(b"just plain text without any delimiter")
        self.assertEqual(ctx.exception.code, "MISSING_OPENING_BOUNDARY")

    def test_inline_marker_is_not_opening(self):
        body = b'prefix --B\r\nContent-Disposition: form-data; name="a"\r\n\r\nx'
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body)
        self.assertEqual(ctx.exception.code, "MISSING_OPENING_BOUNDARY")

    def test_missing_closing_boundary(self):
        body = b'--B\r\nContent-Disposition: form-data; name="k"\r\n\r\nval\r\n'
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body)
        self.assertEqual(ctx.exception.code, "MISSING_CLOSING_BOUNDARY")

    def test_too_many_parts(self):
        body = build_body([
            ([("Content-Disposition", 'form-data; name="a"')], "1"),
            ([("Content-Disposition", 'form-data; name="a"')], "2"),
        ])
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body, max_parts=1)
        self.assertEqual(ctx.exception.code, "TOO_MANY_PARTS")
        ok = parse_body(body, max_parts=2)
        self.assertEqual(ok["part_count"], 2)

    def test_empty_body_part(self):
        body = (
            "--B\r\n"
            'Content-Disposition: form-data; name="a"\r\n'
            "\r\n"
            "\r\n"
            "--B--\r\n"
        ).encode()
        result = parse_body(body)
        self.assertEqual(result["fields"]["a"], [""])
        self.assertEqual(result["parts"][0]["size"], 0)


class StreamingEquivalenceTests(unittest.TestCase):
    def _stream9_body(self):
        case = load_fixture("strict_rfc7578.json")
        op = case["operations"][9]
        import base64
        chunks = [base64.b64decode(c) for c in op["chunks_b64"]]
        return "multipart/form-data; boundary=STREAM9", chunks

    def test_fixture_chunks_match_single_buffer(self):
        ct, chunks = self._stream9_body()
        single = parse_multipart(ct, b"".join(chunks))
        chunked = parse_multipart_chunks(ct, chunks)
        self.assertEqual(chunked, single)
        self.assertEqual(chunked["fields"]["item"], ["one", "", "two"])
        self.assertEqual([p["size"] for p in chunked["parts"]], [3, 0, 3])

    def test_byte_by_byte_feed_matches(self):
        ct, chunks = self._stream9_body()
        body = b"".join(chunks)
        expected = parse_multipart(ct, body)
        parser = MultipartStreamParser(ct)
        for byte in body:
            parser.feed(bytes([byte]))
        blocks = parser.finish()
        from mpform.parser import _assemble
        self.assertEqual(_assemble(parser.boundary, blocks), expected)

    def test_arbitrary_chunk_cuts_are_equivalent(self):
        import random
        ct, chunks = self._stream9_body()
        body = b"".join(chunks)
        expected = parse_multipart(ct, body)
        rng = random.Random(20261204)
        for _ in range(100):
            cuts = sorted(rng.sample(range(1, len(body)), rng.randint(1, 16)))
            split_chunks = []
            prev = 0
            for cut in cuts:
                split_chunks.append(body[prev:cut])
                prev = cut
            split_chunks.append(body[prev:])
            self.assertEqual(parse_multipart_chunks(ct, split_chunks), expected)

    def test_chunk_split_inside_header_separator(self):
        # The \r\n\r\n separator is cut as ``\r\n\r`` | ``\n`` between feeds,
        # exactly like fixture op 9's chunks 18/19.
        body = (
            b"--B\r\n"
            b'Content-Disposition: form-data; name="a"'
            b"\r\n\r"
            b"\npayload\r\n"
            b"--B--\r\n"
        )
        sep = body.index(b"\r\n\r\n")
        mid = sep + 3  # first feed ends right after the third separator byte
        parser = MultipartStreamParser("multipart/form-data; boundary=B")
        parser.feed(body[:mid])
        parser.feed(body[mid:])
        from mpform.parser import _assemble
        result = _assemble(parser.boundary, parser.finish())
        self.assertEqual(result["fields"]["a"], ["payload"])


class PartHeaderTests(unittest.TestCase):
    def test_names_lowercased_and_duplicates_preserved_in_order(self):
        headers = parse_part_headers(
            b"X-Meta: first\r\nx-meta: second\r\nCONTENT-TYPE: text/plain\r\n"
        )
        self.assertEqual(headers["x-meta"], ["first", "second"])
        self.assertEqual(headers["content-type"], ["text/plain"])

    def test_outer_ows_stripped(self):
        headers = parse_part_headers(b"X-Trace: \t  value with spaces  \t\r\n")
        self.assertEqual(headers["x-trace"], ["value with spaces"])

    def test_header_line_without_colon_rejected(self):
        with self.assertRaises(MultipartError) as ctx:
            parse_part_headers(b"not-a-header-line\r\n")
        self.assertEqual(ctx.exception.code, "MALFORMED_HEADERS")

    def test_invalid_token_name_rejected(self):
        with self.assertRaises(MultipartError) as ctx:
            parse_part_headers(b"Bad Name: value\r\n")
        self.assertEqual(ctx.exception.code, "MALFORMED_HEADERS")

    def test_duplicate_content_disposition_header_rejected(self):
        body = (
            b"--B\r\n"
            b'Content-Disposition: form-data; name="a"\r\n'
            b'Content-Disposition: form-data; name="a"\r\n'
            b"\r\nx\r\n--B--\r\n"
        )
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body)
        self.assertEqual(ctx.exception.code, "MALFORMED_HEADERS")

    def test_missing_header_separator_rejected(self):
        body = b'--B\r\nContent-Disposition: form-data; name="a"\r\nbody\r\n--B--\r\n'
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body)
        self.assertEqual(ctx.exception.code, "MALFORMED_HEADERS")

    def test_missing_content_disposition_rejected(self):
        body = build_body([([("Content-Type", "text/plain")], "x")])
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body)
        self.assertEqual(ctx.exception.code, "INVALID_DISPOSITION")


class ContentDispositionTests(unittest.TestCase):
    def test_basic_name(self):
        cd = parse_content_disposition('form-data; name="title"')
        self.assertEqual(cd, {"name": "title", "filename": None, "filename_source": None})

    def test_uppercase_type_and_names(self):
        cd = parse_content_disposition('FORM-DATA; NAME="upload"')
        self.assertEqual(cd["name"], "upload")

    def test_wrong_disposition_type(self):
        with self.assertRaises(MultipartError) as ctx:
            parse_content_disposition('attachment; filename="x.txt"')
        self.assertEqual(ctx.exception.code, "INVALID_DISPOSITION")

    def test_duplicate_parameter_rejected(self):
        with self.assertRaises(MultipartError) as ctx:
            parse_content_disposition('form-data; name="a"; name="b"')
        self.assertEqual(ctx.exception.code, "INVALID_DISPOSITION")

    def test_parameter_without_value_rejected(self):
        with self.assertRaises(MultipartError) as ctx:
            parse_content_disposition("form-data; name")
        self.assertEqual(ctx.exception.code, "INVALID_DISPOSITION")

    def test_semicolon_inside_quoted_value(self):
        cd = parse_content_disposition('form-data; name="a;b"; filename="x;y.txt"')
        self.assertEqual(cd["name"], "a;b")
        self.assertEqual(cd["filename"], "x;y.txt")
        self.assertEqual(cd["filename_source"], "filename")

    def test_missing_name_is_rejected_at_assembly(self):
        body = build_body([
            ([("Content-Disposition", 'form-data; filename="only.txt"')], "abc"),
        ])
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body)
        self.assertEqual(ctx.exception.code, "MISSING_FIELD_NAME")

    def test_empty_name_is_rejected(self):
        body = build_body([
            ([("Content-Disposition", 'form-data; name=""')], "abc"),
        ])
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body)
        self.assertEqual(ctx.exception.code, "MISSING_FIELD_NAME")


class Rfc8187Tests(unittest.TestCase):
    EXT = "UTF-8''%E5%AD%A3%E5%BA%A6%E6%8A%A5%E8%A1%A8%202026.csv"

    def test_decode_utf8_ext_value(self):
        self.assertEqual(decode_ext_value(self.EXT), "季度报表 2026.csv")

    def test_decode_iso88591_ext_value(self):
        self.assertEqual(decode_ext_value("iso-8859-1''caf%E9"), "café")

    def test_decode_with_language_tag(self):
        self.assertEqual(decode_ext_value("UTF-8'en-US'%C3%A9%20x"), "é x")

    def test_filename_star_overrides_filename(self):
        cd = parse_content_disposition(
            f'form-data; name="u"; filename="fallback.csv"; filename*={self.EXT}'
        )
        self.assertEqual(cd["filename"], "季度报表 2026.csv")
        self.assertEqual(cd["filename_source"], "filename*")

    def test_filename_star_wins_when_it_comes_first(self):
        cd = parse_content_disposition(
            f'form-data; name="u"; filename*={self.EXT}; filename="fallback.csv"'
        )
        self.assertEqual(cd["filename"], "季度报表 2026.csv")
        self.assertEqual(cd["filename_source"], "filename*")

    def test_plain_filename_source(self):
        cd = parse_content_disposition('form-data; name="u"; filename="report.txt"')
        self.assertEqual(cd["filename"], "report.txt")
        self.assertEqual(cd["filename_source"], "filename")

    def test_unsupported_charset_rejected(self):
        with self.assertRaises(MultipartError) as ctx:
            decode_ext_value("UTF-16''abc")
        self.assertEqual(ctx.exception.code, "INVALID_FILENAME_STAR")

    def test_bad_percent_escape_rejected(self):
        for bad in ("UTF-8''%ZZ", "UTF-8''%E", "UTF-8''%E0%"):
            with self.assertRaises(MultipartError) as ctx:
                decode_ext_value(bad)
            self.assertEqual(ctx.exception.code, "INVALID_FILENAME_STAR", bad)

    def test_illegal_char_rejected(self):
        with self.assertRaises(MultipartError) as ctx:
            decode_ext_value("UTF-8''a b")  # raw space instead of %20
        self.assertEqual(ctx.exception.code, "INVALID_FILENAME_STAR")

    def test_invalid_utf8_bytes_rejected(self):
        with self.assertRaises(MultipartError) as ctx:
            decode_ext_value("UTF-8''%FF%FE")
        self.assertEqual(ctx.exception.code, "INVALID_FILENAME_STAR")

    def test_malformed_ext_structure_rejected(self):
        with self.assertRaises(MultipartError) as ctx:
            decode_ext_value("UTF-8-no-apostrophes")
        self.assertEqual(ctx.exception.code, "INVALID_FILENAME_STAR")

    def test_traversal_through_filename_star_still_blocked(self):
        # Decoded name contains a slash -> reject policy blocks it.
        ext = "UTF-8''..%2Fsecret.env"
        with self.assertRaises(MultipartError) as ctx:
            parse_content_disposition(f'form-data; name="f"; filename*={ext}')
        self.assertEqual(ctx.exception.code, "UNSAFE_FILENAME")


class FilenameValidationTests(unittest.TestCase):
    def test_reject_policy_allows_plain_name(self):
        self.assertEqual(validate_filename("report.txt", "reject"), "report.txt")

    def test_reject_policy_blocks_path_traversal(self):
        for bad in ("../secret.env", "/uploads/q3.csv", "a/../b", ".", "..", ""):
            with self.assertRaises(MultipartError) as ctx:
                validate_filename(bad, "reject")
            self.assertEqual(ctx.exception.code, "UNSAFE_FILENAME", bad)

    def test_control_characters_always_blocked(self):
        for bad in ("a\x00b", "a\nb", "a\rb", "a\tb", "del\x7f", "\x01x"):
            with self.assertRaises(MultipartError) as ctx:
                validate_filename(bad, "reject")
            self.assertEqual(ctx.exception.code, "UNSAFE_FILENAME", repr(bad))
            with self.assertRaises(MultipartError) as ctx:
                validate_filename(bad, "sanitize")
            self.assertEqual(ctx.exception.code, "UNSAFE_FILENAME", repr(bad))

    def test_sanitize_reduces_to_basename(self):
        self.assertEqual(
            validate_filename("/uploads/reports/q3.csv", "sanitize"), "q3.csv"
        )
        self.assertEqual(validate_filename("a/b/c.txt", "sanitize"), "c.txt")
        self.assertEqual(validate_filename("q3.csv", "sanitize"), "q3.csv")
        self.assertEqual(validate_filename("/trailing/slash/", "sanitize"), "slash")

    def test_sanitize_blocks_dotdot_segments(self):
        for bad in ("../secret.env", "a/../../b", "dir/..", "..", "a/../.."):
            with self.assertRaises(MultipartError) as ctx:
                validate_filename(bad, "sanitize")
            self.assertEqual(ctx.exception.code, "UNSAFE_FILENAME", bad)

    def test_sanitize_rejects_empty_dot_results(self):
        for bad in ("/", ".", "", "/."):
            with self.assertRaises(MultipartError) as ctx:
                validate_filename(bad, "sanitize")
            self.assertEqual(ctx.exception.code, "UNSAFE_FILENAME", bad)

    def test_sanitize_end_to_end(self):
        body = build_body([
            ([("Content-Disposition", 'form-data; name="f"; filename="/uploads/reports/q3.csv"')], "1,2"),
        ])
        result = parse_body(body, policy="sanitize")
        self.assertEqual(result["parts"][0]["filename"], "q3.csv")
        self.assertEqual(result["parts"][0]["size"], 3)


class CharsetTests(unittest.TestCase):
    def test_charset_field_sets_default_for_earlier_parts(self):
        body = (
            b"--CS\r\n"
            b'Content-Disposition: form-data; name="note"\r\n'
            b"\r\n"
            b"caf\xe9\r\n"
            b"--CS\r\n"
            b'Content-Disposition: form-data; name="_charset_"\r\n'
            b"\r\n"
            b"ISO-8859-1\r\n"
            b"--CS--\r\n"
        )
        result = parse_body(body, boundary="CS")
        self.assertEqual(result["default_charset"], "iso-8859-1")
        self.assertEqual(result["fields"]["note"], ["café"])
        self.assertEqual(result["fields"]["_charset_"], ["ISO-8859-1"])
        self.assertEqual(result["parts"][0]["charset"], "iso-8859-1")

    def test_explicit_charset_overrides_default(self):
        body = build_body([
            ([
                ("Content-Disposition", 'form-data; name="u"'),
                ("Content-Type", "text/plain; charset=UTF-8"),
            ], "中文"),
        ])
        result = parse_body(body)
        self.assertEqual(result["fields"]["u"], ["中文"])
        self.assertEqual(result["parts"][0]["charset"], "utf-8")
        self.assertEqual(result["default_charset"], "utf-8")

    def test_default_utf8_strict_failure_is_decode_error(self):
        body = build_body([
            ([("Content-Disposition", 'form-data; name="bad"')], b"\xff\xfe"),
        ])
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body)
        self.assertEqual(ctx.exception.code, "DECODE_ERROR")

    def test_explicit_unknown_charset_is_invalid_charset(self):
        body = build_body([
            ([
                ("Content-Disposition", 'form-data; name="u"'),
                ("Content-Type", "text/plain; charset=BOGUS-CODEC"),
            ], "x"),
        ])
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body)
        self.assertEqual(ctx.exception.code, "INVALID_CHARSET")

    def test_explicit_charset_strict_failure_is_decode_error(self):
        body = build_body([
            ([
                ("Content-Disposition", 'form-data; name="u"'),
                ("Content-Type", "text/plain; charset=utf-8"),
            ], b"\xff"),
        ])
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body)
        self.assertEqual(ctx.exception.code, "DECODE_ERROR")

    def test_unknown_charset_field_codec_rejected(self):
        body = (
            b"--CS\r\n"
            b'Content-Disposition: form-data; name="_charset_"\r\n'
            b"\r\n"
            b"NOPE-CODEC\r\n"
            b"--CS--\r\n"
        )
        with self.assertRaises(MultipartError) as ctx:
            parse_body(body, boundary="CS")
        self.assertEqual(ctx.exception.code, "INVALID_CHARSET")

    def test_explicit_iso88591_decodes(self):
        body = build_body([
            ([
                ("Content-Disposition", 'form-data; name="u"'),
                ("Content-Type", "text/plain; charset=ISO-8859-1"),
            ], b"caf\xe9"),
        ])
        result = parse_body(body)
        self.assertEqual(result["fields"]["u"], ["café"])
        self.assertEqual(result["parts"][0]["charset"], "iso-8859-1")


class StrictFixtureGoldenTests(unittest.TestCase):
    """Lock the corrected behaviour of fixtures/strict_rfc7578.json."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(load_fixture("strict_rfc7578.json"))
        cls.results = cls.report["results"]

    def test_case_schema_is_valid(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertEqual(len(self.results), 10)

    def test_op0_quoted_boundary_and_collision_framing(self):
        r = self.results[0]
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["boundary"], "bound (a/b): 1")
        self.assertEqual(r["part_count"], 1)
        self.assertEqual(
            r["fields"]["body"],
            ["inline --bound (a/b): 1 stays\r\n--bound (a/b): 1extra\r\n"],
        )
        self.assertEqual(r["parts"][0]["size"], 54)

    def test_op1_rfc8187_priority_and_duplicate_headers(self):
        r = self.results[1]
        self.assertTrue(r["ok"], r)
        p = r["parts"][0]
        self.assertEqual(p["name"], "upload")
        self.assertEqual(p["filename"], "季度报表 2026.csv")
        self.assertEqual(p["filename_source"], "filename*")
        self.assertTrue(p["is_file"])
        self.assertIsNone(p["text"])
        self.assertIsNone(p["charset"])
        self.assertEqual(p["size"], 14)
        self.assertEqual(p["headers"]["x-meta"], ["first", "second"])
        self.assertIn("content-disposition", p["headers"])
        self.assertEqual(
            p["headers"]["content-type"], ["text/csv; charset=utf-8"]
        )
        # Header names are all lowercased.
        self.assertTrue(all(k == k.lower() for k in p["headers"]))

    def test_op2_unclosed_boundary_rejected(self):
        r = self.results[2]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "MISSING_CLOSING_BOUNDARY")
        self.assertIsNone(r["boundary"])
        self.assertEqual(r["parts"], [])

    def test_op3_path_traversal_rejected(self):
        r = self.results[3]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "UNSAFE_FILENAME")

    def test_op4_sanitize_directory_path(self):
        r = self.results[4]
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["parts"][0]["filename"], "q3.csv")
        self.assertEqual(r["parts"][0]["filename_source"], "filename")

    def test_op5_charset_fallback(self):
        r = self.results[5]
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["default_charset"], "iso-8859-1")
        self.assertEqual(r["fields"]["note"], ["café"])
        self.assertEqual(r["fields"]["utf_note"], ["中文"])
        self.assertEqual(r["fields"]["_charset_"], ["ISO-8859-1"])
        self.assertEqual(r["parts"][0]["charset"], "iso-8859-1")
        self.assertEqual(r["parts"][1]["charset"], "utf-8")
        self.assertEqual(r["parts"][2]["charset"], "iso-8859-1")

    def test_op6_overlong_boundary_rejected(self):
        r = self.results[6]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "INVALID_BOUNDARY")

    def test_op7_missing_name_rejected(self):
        r = self.results[7]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "MISSING_FIELD_NAME")

    def test_op8_wrong_media_type_rejected(self):
        r = self.results[8]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "INVALID_CONTENT_TYPE")

    def test_op9_chunked_stream_matches(self):
        r = self.results[9]
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["part_count"], 3)
        self.assertEqual(r["fields"]["item"], ["one", "", "two"])


class BasicFixtureTests(unittest.TestCase):
    def test_basic_form_and_file_upload(self):
        report = evaluate_case(load_fixture("basic_upload.json"))
        self.assertTrue(report["valid"], report.get("error"))
        r0 = report["results"][0]
        self.assertTrue(r0["ok"], r0)
        self.assertEqual(r0["part_count"], 2)
        self.assertEqual(r0["fields"]["title"], ["quarterly-report"])
        self.assertEqual(r0["parts"][1]["filename"], "report.txt")
        self.assertEqual(r0["parts"][1]["size"], 11)
        self.assertEqual(
            r0["parts"][1]["sha256"],
            hashlib.sha256(b"hello world").hexdigest(),
        )

    def test_basic_chunked_upload(self):
        report = evaluate_case(load_fixture("basic_upload.json"))
        self.assertTrue(report["valid"], report.get("error"))
        r1 = report["results"][1]
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(r1["fields"]["tag"], ["v1", "v2"])


class SchemaValidationTests(unittest.TestCase):
    def _invalid(self, case):
        report = evaluate_case(case)
        self.assertFalse(report["valid"], case)
        self.assertEqual(report["results"], [])
        self.assertTrue(report["error"])

    def test_non_dict_case(self):
        self._invalid(["not", "an", "object"])

    def test_missing_and_empty_operations(self):
        self._invalid({})
        self._invalid({"operations": []})

    def test_unknown_op(self):
        self._invalid({
            "operations": [
                {"op": "explode", "content_type": "multipart/form-data; boundary=X"}
            ]
        })

    def test_content_type_must_be_string(self):
        self._invalid({
            "operations": [{"op": "parse", "content_type": 123, "body_text": "x"}]
        })
        self._invalid({
            "operations": [{"op": "parse", "content_type": "", "body_text": "x"}]
        })

    def test_body_exactly_one_source(self):
        ct = "multipart/form-data; boundary=X"
        self._invalid({"operations": [{"op": "parse", "content_type": ct}]})
        self._invalid({
            "operations": [
                {"op": "parse", "content_type": ct, "body_text": "x", "body_b64": "eA=="}
            ]
        })

    def test_invalid_base64(self):
        ct = "multipart/form-data; boundary=X"
        self._invalid({
            "operations": [{"op": "parse", "content_type": ct, "body_b64": "!!!notb64!!!"}]
        })
        self._invalid({
            "operations": [
                {"op": "parse_chunks", "content_type": ct, "chunks_b64": ["@@@"]}
            ]
        })

    def test_chunks_must_be_non_empty_list_of_strings(self):
        ct = "multipart/form-data; boundary=X"
        self._invalid({"operations": [{"op": "parse_chunks", "content_type": ct, "chunks_b64": []}]})
        self._invalid({"operations": [{"op": "parse_chunks", "content_type": ct, "chunks_b64": ["a", 2]}]})

    def test_filename_policy_and_max_parts(self):
        ct = "multipart/form-data; boundary=X"
        self._invalid({
            "operations": [{"op": "parse", "content_type": ct, "body_text": "x", "filename_policy": "maybe"}]
        })
        self._invalid({
            "operations": [{"op": "parse", "content_type": ct, "body_text": "x", "max_parts": 0}]
        })
        self._invalid({
            "operations": [{"op": "parse", "content_type": ct, "body_text": "x", "max_parts": True}]
        })
        self._invalid({
            "operations": [{"op": "parse", "content_type": ct, "body_text": "x", "max_parts": "64"}]
        })

    def test_protocol_error_keeps_case_valid(self):
        # A structurally valid case whose body violates the protocol is a
        # per-operation ok:false envelope, not a schema failure.
        report = evaluate_case({
            "operations": [
                {"op": "parse", "content_type": "multipart/form-data; boundary=X",
                 "body_text": "no boundary here"}
            ]
        })
        self.assertTrue(report["valid"])
        result = report["results"][0]
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "MISSING_OPENING_BOUNDARY")
        self.assertIsNone(result["boundary"])
        self.assertEqual(result["fields"], {})
        self.assertEqual(result["parts"], [])


class CliTests(unittest.TestCase):
    def test_cli_strict_fixture_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "mpform_check.py"),
             str(FIXTURES / "strict_rfc7578.json")],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(reports[0]["name"], "strict_rfc7578")
        self.assertTrue(reports[0]["valid"])

    def test_cli_no_arguments_exits_two(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "mpform_check.py")],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
