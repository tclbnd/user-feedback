import hashlib
import json
import unittest
from pathlib import Path
from urllib.parse import parse_qsl

from s3sigv4 import (
    SigV4Error,
    canonical_query,
    canonical_uri,
    evaluate_case,
    header_map,
    run_operation,
    uri_encode,
)
from s3sigv4.sigv4 import ALGORITHM, EMPTY_SHA256

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

AK = "AKIAIOSFODNN7EXAMPLE"
SK = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
CRED = {"access_key": AK, "secret_key": SK}
DATE = "20130524T000000Z"
KNOWN_PRESIGN_SIG = "aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"
S3_HOST = "examplebucket.s3.amazonaws.com"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def run_op(kind, request, **extra):
    """Run one operation through the schema/operation entry point."""
    doc = {"op": kind, "request": request}
    if kind != "canonical":
        doc["credentials"] = CRED
    doc.update(extra)
    return run_operation(doc)


def s3_request(method="GET", path="/test.txt", headers=None, query=None, payload="",
               service="s3", region="us-east-1", signed_headers=None, host=S3_HOST):
    if headers is None:
        headers = [["Host", host]]
    req = {
        "method": method,
        "path": path,
        "service": service,
        "region": region,
        "headers": headers,
        "query": list(query or []),
        "payload": payload,
    }
    if signed_headers is not None:
        req["signed_headers"] = signed_headers
    return req


def preset_query(expires="86400", signature=KNOWN_PRESIGN_SIG, access_key=AK,
                 region="us-east-1", service="s3", date=DATE, signed_headers="host",
                 algorithm=ALGORITHM):
    """Build the six X-Amz-* query pairs of a presigned URL."""
    return [
        ["X-Amz-Algorithm", algorithm],
        ["X-Amz-Credential", f"{access_key}/{date[:8]}/{region}/{service}/aws4_request"],
        ["X-Amz-Date", date],
        ["X-Amz-Expires", expires],
        ["X-Amz-SignedHeaders", signed_headers],
        ["X-Amz-Signature", signature],
    ]


def strict_report():
    return load("strict_s3sigv4.json")


class BasicSigV4Test(unittest.TestCase):
    def test_documented_signatures(self):
        rep = load("basic_s3sigv4.json")
        sigs = [r.get("signature") for r in rep["results"][:3]]
        self.assertEqual(sigs, [
            "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41",
            "5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7",
            "aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404",
        ])
        self.assertEqual(rep["results"][3]["mode"], "query")

    def test_uri_encode_unreserved(self):
        self.assertEqual(uri_encode("a-b_c.d~e f/é"), "a-b_c.d~e%20f%2F%C3%A9")


class PathCanonicalizationTest(unittest.TestCase):
    def test_s3_normalizes_dot_segments_and_encodes_once(self):
        self.assertEqual(
            canonical_uri("/bucket/../photos/a b.jpg", "s3"),
            "/photos/a%20b.jpg",
        )
        # Literal '%' is percent-encoded once by the S3 variant.
        self.assertEqual(
            canonical_uri("/a//b/../c d/./x%y", "s3"),
            "/a/c%20d/x%25y",
        )
        self.assertEqual(canonical_uri("/é", "s3"), "/%C3%A9")

    def test_generic_service_encodes_path_twice(self):
        # After RFC 3986 normalization the raw path is /a/c d/x%y; the first
        # pass yields /a/c%20d/x%25y and the second pass escapes the '%'.
        self.assertEqual(
            canonical_uri("/a//b/../c d/./x%y", "execute-api"),
            "/a/c%2520d/x%2525y",
        )
        self.assertEqual(canonical_uri("/é", "iam"), "/%25C3%25A9")
        # A plain path with only unreserved characters is unchanged.
        self.assertEqual(canonical_uri("/v1/users/list", "iam"), "/v1/users/list")

    def test_canonical_op_uses_service_variant(self):
        generic = run_op("canonical", s3_request(path="/a b", service="execute-api",
                                                 region="ap-east-1",
                                                 headers=[["Host", "api.example.test"]]))
        self.assertTrue(generic["ok"], generic)
        self.assertEqual(generic["canonical_request"].split("\n")[1], "/a%2520b")

        s3 = run_op("canonical", s3_request(path="/a b", service="s3"))
        self.assertTrue(s3["ok"], s3)
        self.assertEqual(s3["canonical_request"].split("\n")[1], "/a%20b")

    def test_generic_header_sign_verify_roundtrip_with_double_encoding(self):
        req = s3_request(
            path="/a//b/../c d/./x%y", service="execute-api", region="ap-east-1",
            headers=[["Host", "api.example.test"], ["X-Amz-Date", DATE]],
            query=[["Action", "ListThings"], ["é", "2"]],
        )
        canon = run_op("canonical", req)
        self.assertTrue(canon["ok"], canon)
        self.assertIn("/a/c%2520d/x%2525y\n", canon["canonical_request"])
        signed = run_op("sign", req)
        self.assertTrue(signed["ok"], signed)
        verify_req = dict(req)
        verify_req["headers"] = req["headers"] + [["Authorization", signed["authorization"]]]
        verified = run_op("verify", verify_req, now=DATE)
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(verified["mode"], "header")
        self.assertEqual(verified["access_key"], AK)


class QueryCanonicalizationTest(unittest.TestCase):
    PAIRS = [("z", "1"), ("é", "2"), ("a", "b"), ("a", "a"), ("empty", "")]

    def test_non_ascii_duplicates_and_empty_values(self):
        self.assertEqual(
            canonical_query(self.PAIRS),
            "a=b&a=a&empty&z=1&%C3%A9=2",
        )

    def test_skip_parameter(self):
        pairs = self.PAIRS + [("X-Amz-Signature", "0" * 64)]
        self.assertEqual(
            canonical_query(pairs, skip=("X-Amz-Signature",)),
            "a=b&a=a&empty&z=1&%C3%A9=2",
        )

    def test_query_round_trips_through_presign_and_verify(self):
        req = s3_request(query=[
            ["é", "v"], ["a", "1"], ["a", "2"], ["empty", ""], ["z", "9"],
        ])
        presigned = run_op("presign", req, amz_date=DATE, expires=86400)
        self.assertTrue(presigned["ok"], presigned)
        self.assertRegex(presigned["query"], r"X-Amz-Signature=[0-9a-f]{64}$")

        # Simulate the wire: decode the emitted (percent-encoded) query back
        # into unencoded key/value pairs exactly as the Request schema sees it.
        wire_pairs = [list(p) for p in parse_qsl(presigned["query"], keep_blank_values=True)]
        verify_req = s3_request(query=wire_pairs)
        verified = run_op("verify", verify_req, now="20130524T120000Z")
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(verified["mode"], "query")
        self.assertEqual(verified["access_key"], AK)


class HeaderNormalizationTest(unittest.TestCase):
    def test_whitespace_collapse_and_case_insensitive_merge(self):
        merged = header_map([
            ["Host", "  examplebucket.s3.amazonaws.com  "],
            ["X-Amz-Meta-Tag", "  a   b  "],
            ["x-amz-meta-tag", "c"],
        ])
        self.assertEqual(merged["host"], "examplebucket.s3.amazonaws.com")
        self.assertEqual(merged["x-amz-meta-tag"], "a b,c")

    def test_strict_fixture_duplicate_headers_and_content_sha(self):
        result = strict_report()["results"][3]
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["payload_hash"], "UNSIGNED-PAYLOAD")
        self.assertEqual(
            result["signed_headers"],
            "host;x-amz-content-sha256;x-amz-meta-tag",
        )
        self.assertEqual(
            result["canonical_request"],
            "PUT\n"
            "/k\n"
            "\n"
            "host:b.s3.amazonaws.com\n"
            "x-amz-content-sha256:UNSIGNED-PAYLOAD\n"
            "x-amz-meta-tag:a b,c\n"
            "\n"
            "host;x-amz-content-sha256;x-amz-meta-tag\n"
            "UNSIGNED-PAYLOAD",
        )

    def test_sign_and_verify_with_duplicate_case_headers(self):
        req = s3_request(method="PUT", path="/k", service="s3", region="ap-east-1",
                         payload="hello", headers=[
                             ["Host", "b.s3.amazonaws.com"],
                             ["X-Amz-Date", DATE],
                             ["X-Amz-Meta-Tag", "  a   b  "],
                             ["x-amz-meta-tag", "c"],
                             ["x-amz-content-sha256", "UNSIGNED-PAYLOAD"],
                         ])
        signed = run_op("sign", req)
        self.assertTrue(signed["ok"], signed)
        self.assertEqual(
            signed["authorization"].split("SignedHeaders=")[1].split(",")[0],
            "host;x-amz-content-sha256;x-amz-date;x-amz-meta-tag",
        )
        verify_req = dict(req)
        verify_req["headers"] = req["headers"] + [["Authorization", signed["authorization"]]]
        verified = run_op("verify", verify_req, now=DATE)
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(verified["mode"], "header")


class ContentSha256HeaderTest(unittest.TestCase):
    def upload_request(self, content_sha="UNSIGNED-PAYLOAD", payload="hello"):
        return s3_request(
            method="PUT", path="/upload", payload=payload,
            headers=[
                ["Host", "b.s3.amazonaws.com"],
                ["x-amz-date", DATE],
                ["x-amz-content-sha256", content_sha],
            ],
        )

    def test_canonical_uses_declared_header_value(self):
        result = run_op("canonical", self.upload_request())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["payload_hash"], "UNSIGNED-PAYLOAD")
        self.assertTrue(result["canonical_request"].endswith("\nUNSIGNED-PAYLOAD"))

    def test_sign_and_header_verify_with_unsigned_marker(self):
        req = self.upload_request()
        signed = run_op("sign", req)
        self.assertTrue(signed["ok"], signed)
        verify_req = dict(req)
        verify_req["headers"] = req["headers"] + [["Authorization", signed["authorization"]]]
        verified = run_op("verify", verify_req, now=DATE)
        self.assertEqual(
            verified,
            {"op": "verify", "ok": True, "error_code": None,
             "mode": "header", "access_key": AK},
        )

    def test_sign_and_header_verify_with_real_digest(self):
        digest = hashlib.sha256(b"hello").hexdigest()
        req = self.upload_request(content_sha=digest)
        signed = run_op("sign", req)
        self.assertTrue(signed["ok"], signed)
        verify_req = dict(req)
        verify_req["headers"] = req["headers"] + [["Authorization", signed["authorization"]]]
        verified = run_op("verify", verify_req, now=DATE)
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(verified["mode"], "header")

    def test_tampered_signed_header_fails(self):
        req = self.upload_request()
        signed = run_op("sign", req)
        bad = s3_request(method="PUT", path="/upload", payload="hello", headers=[
            ["Host", "evil.example.com"],
            ["x-amz-date", DATE],
            ["x-amz-content-sha256", "UNSIGNED-PAYLOAD"],
            ["Authorization", signed["authorization"]],
        ])
        result = run_op("verify", bad, now=DATE)
        self.assertEqual(result["error_code"], "SIGNATURE_MISMATCH")


class PresignExpiryTest(unittest.TestCase):
    def test_expires_below_minimum_rejected(self):
        result = run_op("presign", s3_request(), amz_date=DATE, expires=0)
        self.assertEqual(result, {"op": "presign", "ok": False, "error_code": "EXPIRES_OUT_OF_RANGE"})

    def test_expires_above_maximum_rejected(self):
        result = run_op("presign", s3_request(), amz_date=DATE, expires=604801)
        self.assertEqual(result["error_code"], "EXPIRES_OUT_OF_RANGE")

    def test_expires_negative_rejected(self):
        result = run_op("presign", s3_request(), amz_date=DATE, expires=-1)
        self.assertEqual(result["error_code"], "EXPIRES_OUT_OF_RANGE")

    def test_boundary_values_accepted(self):
        for expires in (1, 604800):
            result = run_op("presign", s3_request(), amz_date=DATE, expires=expires)
            self.assertTrue(result["ok"], result)
            self.assertIn(f"X-Amz-Expires={expires}", result["query"])
            self.assertRegex(result["signature"], r"^[0-9a-f]{64}$")

    def test_malformed_amz_date(self):
        result = run_op("presign", s3_request(), amz_date="20130524T000000", expires=86400)
        self.assertEqual(result["error_code"], "BAD_DATE")

    def test_impossible_calendar_date(self):
        result = run_op("presign", s3_request(), amz_date="20131340T000000Z", expires=86400)
        self.assertEqual(result["error_code"], "BAD_DATE")


class ExpiryVerificationTest(unittest.TestCase):
    def test_official_vector_boundary_is_inclusive(self):
        # X-Amz-Date=20130524T000000Z + 86400s == 20130525T000000Z.
        # The README says only a strictly later `now` is expired.
        req = s3_request(query=preset_query())
        at_boundary = run_op("verify", req, now="20130525T000000Z")
        self.assertTrue(at_boundary["ok"], at_boundary)
        self.assertEqual(at_boundary["mode"], "query")

        one_second_later = run_op("verify", req, now="20130525T000001Z")
        self.assertEqual(one_second_later["error_code"], "EXPIRED")

        one_second_before = run_op("verify", req, now="20130524T235959Z")
        self.assertTrue(one_second_before["ok"], one_second_before)

    def test_strict_fixture_expiry_results(self):
        rep = strict_report()
        self.assertEqual(rep["results"][4]["error_code"], "EXPIRES_OUT_OF_RANGE")
        self.assertTrue(rep["results"][5]["ok"], rep["results"][5])
        self.assertEqual(rep["results"][5]["mode"], "query")
        self.assertEqual(rep["results"][6],
                         {"op": "verify", "ok": False, "error_code": "EXPIRED"})


class HeaderVerifyErrorCodesTest(unittest.TestCase):
    def signed_request(self, date=DATE):
        req = s3_request(headers=[
            ["Host", S3_HOST],
            ["X-Amz-Date", date],
        ])
        signed = run_op("sign", req)
        self.assertTrue(signed["ok"], signed)
        req["headers"] = req["headers"] + [["Authorization", signed["authorization"]]]
        return req

    def auth(self, credential=f"{AK}/{DATE[:8]}/us-east-1/s3/aws4_request",
             headers="host;x-amz-date", signature="a" * 64, algorithm=ALGORITHM):
        return (f"{algorithm} Credential={credential}, "
                f"SignedHeaders={headers}, Signature={signature}")

    def test_missing_auth(self):
        result = run_op("verify", s3_request(), now=DATE)
        self.assertEqual(result["error_code"], "MISSING_AUTH")

    def test_malformed_auth_scheme(self):
        req = s3_request(headers=[
            ["Host", S3_HOST], ["X-Amz-Date", DATE], ["Authorization", "Bearer token"],
        ])
        self.assertEqual(run_op("verify", req, now=DATE)["error_code"], "MALFORMED_AUTH")

    def test_malformed_auth_algorithm(self):
        req = s3_request(headers=[
            ["Host", S3_HOST], ["X-Amz-Date", DATE],
            ["Authorization", self.auth(algorithm="AWS4-HMAC-SHA1")],
        ])
        self.assertEqual(run_op("verify", req, now=DATE)["error_code"], "MALFORMED_AUTH")

    def test_missing_date_header(self):
        req = s3_request(headers=[["Host", S3_HOST], ["Authorization", self.auth()]])
        self.assertEqual(run_op("verify", req, now=DATE)["error_code"], "MISSING_DATE")

    def test_bad_date_header(self):
        req = s3_request(headers=[
            ["Host", S3_HOST], ["X-Amz-Date", "2013-05-24T00:00:00Z"],
            ["Authorization", self.auth()],
        ])
        self.assertEqual(run_op("verify", req, now=DATE)["error_code"], "BAD_DATE")

    def test_bad_now(self):
        self.assertEqual(run_op("verify", s3_request(), now="2013-05-24")["error_code"], "BAD_DATE")

    def test_unknown_access_key(self):
        req = self.signed_request()
        auth_value = req["headers"][-1][1].replace(f"Credential={AK}/", "Credential=AKIAUNKNOWN/")
        req["headers"][-1] = ["Authorization", auth_value]
        self.assertEqual(run_op("verify", req, now=DATE)["error_code"], "UNKNOWN_ACCESS_KEY")

    def test_scope_mismatch_region(self):
        req = self.signed_request()
        auth_value = req["headers"][-1][1].replace("/us-east-1/s3/", "/us-west-2/s3/")
        req["headers"][-1] = ["Authorization", auth_value]
        self.assertEqual(run_op("verify", req, now=DATE)["error_code"], "SCOPE_MISMATCH")

    def test_malformed_credential_scope(self):
        req = s3_request(headers=[
            ["Host", S3_HOST], ["X-Amz-Date", DATE],
            ["Authorization", self.auth(credential="only/three/parts")],
        ])
        self.assertEqual(run_op("verify", req, now=DATE)["error_code"], "MALFORMED_AUTH")

    def test_time_skew_over_900_seconds(self):
        req = self.signed_request()
        self.assertEqual(
            run_op("verify", req, now="20130524T001501Z")["error_code"],
            "REQUEST_TIME_SKEWED",
        )

    def test_time_skew_exactly_900_seconds_allowed(self):
        req = self.signed_request()
        result = run_op("verify", req, now="20130524T001500Z")
        self.assertTrue(result["ok"], result)

    def test_signature_mismatch(self):
        req = self.signed_request()
        auth_value = req["headers"][-1][1]
        replacement = "b" if auth_value[-1] != "b" else "a"
        bad_auth = auth_value[:-1] + replacement
        req["headers"][-1] = ["Authorization", bad_auth]
        self.assertEqual(run_op("verify", req, now=DATE)["error_code"], "SIGNATURE_MISMATCH")

    def test_sign_missing_date(self):
        self.assertEqual(run_op("sign", s3_request(headers=[["Host", S3_HOST]]))["error_code"],
                         "MISSING_DATE")

    def test_sign_bad_date(self):
        req = s3_request(headers=[["Host", S3_HOST], ["x-amz-date", "nope"]])
        self.assertEqual(run_op("sign", req)["error_code"], "BAD_DATE")

    def test_explicit_signed_headers_subset_roundtrip(self):
        req = s3_request(headers=[
            ["Host", S3_HOST],
            ["X-Amz-Date", DATE],
            ["X-Custom", "unsigned-value"],
        ], signed_headers=["host", "x-amz-date"])
        signed = run_op("sign", req)
        self.assertTrue(signed["ok"], signed)
        self.assertIn("SignedHeaders=host;x-amz-date,", signed["authorization"])
        verify_req = dict(req)
        verify_req["headers"] = req["headers"] + [["Authorization", signed["authorization"]]]
        verified = run_op("verify", verify_req, now=DATE)
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(verified["mode"], "header")


class CanonicalHeaderRejectionTest(unittest.TestCase):
    def test_host_not_signed(self):
        req = s3_request(headers=[["X-Amz-Date", DATE]], signed_headers=["x-amz-date"])
        self.assertEqual(run_op("canonical", req)["error_code"], "HOST_NOT_SIGNED")

    def test_missing_header(self):
        req = s3_request(headers=[["Host", S3_HOST]], signed_headers=["host", "x-missing"])
        self.assertEqual(run_op("canonical", req)["error_code"], "MISSING_HEADER")


class QueryVerifyErrorCodesTest(unittest.TestCase):
    def verify_query(self, pairs, now=DATE):
        return run_op("verify", s3_request(query=pairs), now=now)

    def test_missing_preset_parameters(self):
        pairs = [["X-Amz-Algorithm", ALGORITHM], ["X-Amz-Signature", "a" * 64]]
        self.assertEqual(self.verify_query(pairs)["error_code"], "MALFORMED_QUERY")

    def test_duplicate_preset_key(self):
        pairs = preset_query() + [["X-Amz-Date", "20130525T000000Z"]]
        self.assertEqual(self.verify_query(pairs)["error_code"], "MALFORMED_QUERY")

    def test_bad_algorithm(self):
        pairs = preset_query(algorithm="AWS4-HMAC-SHA1")
        self.assertEqual(self.verify_query(pairs)["error_code"], "MALFORMED_QUERY")

    def test_expires_above_range(self):
        pairs = preset_query(expires="604801")
        self.assertEqual(self.verify_query(pairs)["error_code"], "EXPIRES_OUT_OF_RANGE")

    def test_expires_not_numeric(self):
        pairs = preset_query(expires="soon")
        self.assertEqual(self.verify_query(pairs)["error_code"], "EXPIRES_OUT_OF_RANGE")

    def test_expires_zero(self):
        pairs = preset_query(expires="0")
        self.assertEqual(self.verify_query(pairs)["error_code"], "EXPIRES_OUT_OF_RANGE")

    def test_bad_query_date(self):
        pairs = preset_query(date="2013-05-24T00:00:00Z")
        self.assertEqual(self.verify_query(pairs)["error_code"], "BAD_DATE")

    def test_expired(self):
        pairs = preset_query()
        self.assertEqual(self.verify_query(pairs, now="20130525T000001Z")["error_code"], "EXPIRED")

    def test_unknown_access_key(self):
        pairs = preset_query(access_key="AKIAUNKNOWN")
        self.assertEqual(self.verify_query(pairs)["error_code"], "UNKNOWN_ACCESS_KEY")

    def test_scope_mismatch(self):
        pairs = preset_query(region="us-west-2")
        self.assertEqual(self.verify_query(pairs)["error_code"], "SCOPE_MISMATCH")

    def test_malformed_credential(self):
        pairs = preset_query()
        pairs[1][1] = "not-a-valid-scope"
        self.assertEqual(self.verify_query(pairs)["error_code"], "MALFORMED_QUERY")

    def test_signature_mismatch(self):
        pairs = preset_query(signature="0" * 64)
        result = self.verify_query(pairs, now="20130524T120000Z")
        self.assertEqual(result["error_code"], "SIGNATURE_MISMATCH")

    def test_genuine_vector_verifies_in_query_mode(self):
        result = self.verify_query(preset_query(), now="20130524T120000Z")
        self.assertEqual(
            result,
            {"op": "verify", "ok": True, "error_code": None,
             "mode": "query", "access_key": AK},
        )


class SchemaContractTest(unittest.TestCase):
    def test_schema_violation_raises(self):
        with self.assertRaises(SigV4Error):
            run_operation({"op": "canonical", "request": {"path": "missing-leading-slash"}})

    def test_null_payload_treated_as_empty(self):
        req = s3_request(payload=None)
        result = run_op("canonical", req)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["payload_hash"], EMPTY_SHA256)

    def test_reports_are_json_serializable(self):
        rep = strict_report()
        json.dumps(rep, ensure_ascii=False)
        self.assertEqual(rep["name"], "strict_s3sigv4")
        self.assertEqual(len(rep["results"]), 7)


if __name__ == "__main__":
    unittest.main()
