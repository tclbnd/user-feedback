"""Regression suite for bearerauth (RFC 6750 / RFC 8707).

Covers the strict extraction/arbitration rules from README.md:
b64token grammar, case-insensitive Bearer scheme and SP handling, the three
channels with their method/content-type/policy/duplicate/malformed rules,
strict mutual exclusion, missing-credential challenge shape, token
verification (store + HMAC-SHA256 JWT, signature/revocation/nbf/exp/RFC 8707
aud), 403 insufficient_scope arbitration and quoted-string escaping, plus
schema validation and the end-to-end ``strict_rfc6750.json`` scenario.
"""
import base64
import contextlib
import hashlib
import hmac
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from bearerauth import (
    BearerConfigError,
    authorize_request,
    build_www_authenticate,
    evaluate_case,
    extract_bearer_token,
    is_valid_b64token,
    verify_token,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"

STRICT_JWT = (
    "eyJhbGciOiAiSFMyNTYiLCAidHlwIjogIkpXVCJ9."
    "eyJzdWIiOiAic3ZjLWJvdCIsICJhdWQiOiBbImh0dHBzOi8vYXBpLmV4YW1wbGUuY29tL3YyIl0sICJzY29wZSI6ICJiaWxsaW5nOnJlYWQiLCAibmJmIjogMTAwMCwgImV4cCI6IDIwMDAsICJqdGkiOiAiai0xIn0."
    "Vycvi1V4P3m5n4b4go-8wf1NJrF-m5_lKWwr4rpZRxg"
)
STRICT_SECRET = "gw-secret-2026"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def make_hmac_token(claims, secret="s3cret", *, header_alg="HS256",
                    two_part=False, tamper_sig=False):
    """Mint a compact HMAC-SHA256 token (2-part or HS256 JWT)."""
    payload_segment = b64url(
        json.dumps(claims, separators=(",", ":")).encode("utf-8")
    )
    if two_part:
        signing_input = payload_segment.encode("ascii")
    else:
        header_segment = b64url(
            json.dumps({"alg": header_alg, "typ": "JWT"},
                       separators=(",", ":")).encode("utf-8")
        )
        signing_input = f"{header_segment}.{payload_segment}".encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input,
                         hashlib.sha256).digest()
    signature_segment = b64url(signature)
    if tamper_sig:
        signature_segment = signature_segment[::-1]
    if two_part:
        return f"{payload_segment}.{signature_segment}"
    return f"{header_segment}.{payload_segment}.{signature_segment}"


def extract(request, policy=None):
    return extract_bearer_token(request, policy=policy)


def authorize(request, token_store=None, policy=None):
    return authorize_request(request, token_store=token_store, policy=policy)


def case_report(operations, name="regression"):
    return evaluate_case({"name": name, "operations": operations})


def op_report(kind, **op_kwargs):
    return case_report([{"op": kind, **op_kwargs}])["results"][0]


# ---------------------------------------------------------------------------
# Original basic fixture coverage (kept from the initial suite)
# ---------------------------------------------------------------------------

class BasicBearerAuthTest(unittest.TestCase):
    def test_basic_header_authorization(self):
        case = json.loads((FIXTURES / "basic_bearer.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["allowed"])
        self.assertEqual(r0["status"], 200)
        self.assertEqual(r0["sub"], "alice")

    def test_basic_query_extraction(self):
        case = json.loads((FIXTURES / "basic_bearer.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["source"], "query")
        self.assertEqual(r1["token"], "tok_basic_02")


# ---------------------------------------------------------------------------
# b64token grammar and challenge builder
# ---------------------------------------------------------------------------

class B64TokenGrammarTest(unittest.TestCase):
    def test_accepts_rfc6750_alphabet_and_padding(self):
        for token in [
            "tok_basic_01",
            "abcXYZ019",
            "A-Z_a-z.0~",
            "qJ9x+L/mN=",      # standard alphabet with one padding '='
            "qJ9x+L/mN==",     # double padding
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig-part",  # JWT shape
            "Vycvi1V4P3m5n4b4go-8wf1NJrF-m5_lKWwr4rpZRxg",
        ]:
            self.assertTrue(is_valid_b64token(token), token)

    def test_rejects_empty_and_malformed(self):
        for token in ["", " ", "   ", "bad token!", "a b", "a\tb",
                      "a=b", "ab=cd", "=", "==", "tok\x00", 123, None,
                      "tok\n"]:
            self.assertFalse(is_valid_b64token(token), repr(token))


class WwwAuthenticateBuilderTest(unittest.TestCase):
    def test_missing_credentials_challenge_has_no_error(self):
        header = build_www_authenticate("api")
        self.assertEqual(header, 'Bearer realm="api"')
        self.assertNotIn("error=", header)
        self.assertNotIn("scope=", header)

    def test_error_challenge_order(self):
        header = build_www_authenticate("billing", error="invalid_request")
        self.assertEqual(
            header, 'Bearer realm="billing", error="invalid_request"'
        )

    def test_quoted_string_escaping(self):
        header = build_www_authenticate('corp "orders"',
                                        error="insufficient_scope",
                                        scope="orders:write")
        self.assertEqual(
            header,
            'Bearer realm="corp \\"orders\\"", '
            'error="insufficient_scope", scope="orders:write"',
        )
        header2 = build_www_authenticate("a\\b", error="invalid_token")
        self.assertEqual(header2, 'Bearer realm="a\\\\b", error="invalid_token"')

    def test_scope_accepts_string_and_list(self):
        self.assertEqual(
            build_www_authenticate("r", error="insufficient_scope",
                                   scope="a b"),
            'Bearer realm="r", error="insufficient_scope", scope="a b"',
        )
        self.assertEqual(
            build_www_authenticate("r", error="insufficient_scope",
                                   scopes=["a", "b"]),
            'Bearer realm="r", error="insufficient_scope", scope="a b"',
        )


# ---------------------------------------------------------------------------
# Channel 1: Authorization header
# ---------------------------------------------------------------------------

class AuthorizationHeaderChannelTest(unittest.TestCase):
    def test_scheme_matched_case_insensitively(self):
        for scheme in ["Bearer", "bearer", "BEARER", "BeArEr"]:
            out = extract({"method": "GET",
                           "headers": {"Authorization": f"{scheme} tok_abc"}})
            self.assertTrue(out["ok"], (scheme, out))
            self.assertEqual(out["source"], "header")
            self.assertEqual(out["token"], "tok_abc")

    def test_multiple_ascii_spaces_accepted(self):
        out = extract({"method": "GET",
                       "headers": {"Authorization": "bearer   tok_multi"}})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["token"], "tok_multi")

    def test_tab_separator_is_malformed(self):
        out = extract({"method": "GET",
                       "headers": {"Authorization": "Bearer\ttok_tab"}})
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["error"], "invalid_request")
        self.assertEqual(out["reason"], "malformed_bearer_header")
        self.assertEqual(out["source"], "header")
        self.assertEqual(
            out["www_authenticate"],
            'Bearer realm="api", error="invalid_request"',
        )

    def test_whitespace_and_punctuation_in_credential_malformed(self):
        out = extract({"method": "GET",
                       "headers": {"Authorization": "Bearer bad token!"}},
                      policy={"realm": "billing"})
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["reason"], "malformed_bearer_header")
        self.assertEqual(
            out["www_authenticate"],
            'Bearer realm="billing", error="invalid_request"',
        )

    def test_empty_credentials_malformed(self):
        for value in ["Bearer", "Bearer ", "Bearer   "]:
            out = extract({"headers": {"Authorization": value}})
            self.assertEqual(out["status"], 400, value)
            self.assertEqual(out["reason"], "malformed_bearer_header", value)

    def test_trailing_garbage_malformed(self):
        out = extract({"headers": {"Authorization": "Bearer tok_good "}})
        self.assertEqual(out["reason"], "malformed_bearer_header")

    def test_non_bearer_schemes_ignored(self):
        for value in ["Basic dXNlcjpw", "DPoP eyJabc", "NotAScheme tok"]:
            out = extract({"method": "GET",
                           "headers": {"Authorization": value}})
            self.assertFalse(out["ok"], value)
            self.assertEqual(out["reason"], "missing_credentials", value)
            self.assertEqual(out["status"], 401)
            self.assertEqual(out["www_authenticate"], 'Bearer realm="api"')

    def test_one_bearer_among_other_schemes_wins(self):
        out = extract({"headers": {"Authorization": [
            "Basic dXNlcjpw", "Bearer tok_real"]}})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["token"], "tok_real")

    def test_multiple_bearer_values_rejected(self):
        out = extract({"headers": {"Authorization": ["Bearer tok_one",
                                                    "Bearer tok_two"]}})
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["reason"], "multiple_bearer_headers")
        self.assertEqual(out["source"], "header")

    def test_single_list_value_works(self):
        out = extract({"headers": {"Authorization": ["Bearer tok_list"]}})
        self.assertTrue(out["ok"])
        self.assertEqual(out["token"], "tok_list")


# ---------------------------------------------------------------------------
# Channel 2: form-encoded body
# ---------------------------------------------------------------------------

class FormBodyChannelTest(unittest.TestCase):
    def _request(self, **overrides):
        req = {
            "method": "POST",
            "headers": {"Content-Type":
                         "application/x-www-form-urlencoded"},
            "body": "access_token=tok_form_1",
        }
        req.update(overrides)
        return req

    def test_form_token_extracted(self):
        out = extract(self._request())
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["source"], "form")
        self.assertEqual(out["token"], "tok_form_1")

    def test_content_type_parameters_and_case_ignored(self):
        for ct in [
            "application/x-www-form-urlencoded; charset=utf-8",
            "Application/X-WWW-FORM-URLENCODED",
            "application/x-www-form-urlencoded ; charset=UTF-8",
        ]:
            out = extract(self._request(headers={"Content-Type": ct}))
            self.assertTrue(out["ok"], ct)
            self.assertEqual(out["source"], "form", ct)

    def test_non_form_content_type_not_inspected(self):
        out = extract(self._request(
            headers={"Content-Type": "application/json"},
            body=json.dumps({"access_token": "tok_json"})))
        self.assertEqual(out["reason"], "missing_credentials")

    def test_missing_content_type_not_inspected(self):
        out = extract(self._request(headers={}))
        self.assertEqual(out["reason"], "missing_credentials")

    def test_empty_body_not_inspected(self):
        out = extract(self._request(body=""))
        self.assertEqual(out["reason"], "missing_credentials")

    def test_get_and_head_forbidden(self):
        for method in ["GET", "get", "Head", "HEAD"]:
            out = extract(self._request(method=method),
                          policy={"realm": "billing"})
            self.assertEqual(out["status"], 400, method)
            self.assertEqual(out["error"], "invalid_request", method)
            self.assertEqual(out["reason"], "form_method_not_allowed", method)
            self.assertEqual(out["source"], "form", method)
            self.assertEqual(
                out["www_authenticate"],
                'Bearer realm="billing", error="invalid_request"',
            )

    def test_form_transport_disabled(self):
        out = extract(self._request(), policy={"allow_form": False})
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["reason"], "form_transport_disabled")

    def test_duplicate_form_tokens(self):
        out = extract(self._request(
            body="access_token=tok_a&access_token=tok_b"))
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["reason"], "duplicate_form_token")

    def test_malformed_form_token(self):
        out = extract(self._request(body="access_token=bad%20token!"))
        # parse_qsl decodes %20 to a space and '!' stays -> bad charset.
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["reason"], "malformed_form_token")

    def test_blank_form_token_is_malformed(self):
        out = extract(self._request(body="access_token="))
        self.assertEqual(out["reason"], "malformed_form_token")


# ---------------------------------------------------------------------------
# Channel 3: URI query
# ---------------------------------------------------------------------------

class QueryChannelTest(unittest.TestCase):
    def test_leading_question_mark_stripped(self):
        out = extract({"method": "GET", "query": "?access_token=tok_q1"})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["source"], "query")
        self.assertEqual(out["token"], "tok_q1")

    def test_other_query_params_ignored(self):
        out = extract({"query": "page=1&access_token=tok_q2&x=2"})
        self.assertTrue(out["ok"])
        self.assertEqual(out["token"], "tok_q2")

    def test_query_transport_disabled(self):
        out = extract({"query": "access_token=tok_q3"},
                      policy={"allow_query": False})
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["reason"], "query_transport_disabled")

    def test_duplicate_query_tokens(self):
        out = extract({"query": "access_token=a&access_token=b"})
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["reason"], "duplicate_query_token")

    def test_malformed_query_token(self):
        out = extract({"query": "access_token=bad+token!"})
        # '+' decodes to a space -> charset violation.
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["reason"], "malformed_query_token")

    def test_blank_query_token_is_malformed(self):
        out = extract({"query": "access_token="})
        self.assertEqual(out["reason"], "malformed_query_token")


# ---------------------------------------------------------------------------
# Mutual exclusion and missing credentials
# ---------------------------------------------------------------------------

class MutualExclusionTest(unittest.TestCase):
    def test_header_and_form_mixed_rejected(self):
        req = {
            "method": "POST",
            "headers": {"Authorization": "Bearer tok_x",
                        "Content-Type":
                        "application/x-www-form-urlencoded"},
            "body": "access_token=tok_x",
        }
        out = extract(req)
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["reason"], "multiple_methods")
        self.assertEqual(out["source"], "multiple")

    def test_header_and_query_mixed_rejected_even_identical(self):
        out = extract({
            "headers": {"Authorization": "Bearer tok_dup"},
            "query": "access_token=tok_dup",
        }, policy={"realm": "billing"})
        self.assertEqual(out["status"], 400)
        self.assertEqual(out["error"], "invalid_request")
        self.assertEqual(out["reason"], "multiple_methods")
        self.assertEqual(
            out["www_authenticate"],
            'Bearer realm="billing", error="invalid_request"',
        )

    def test_form_and_query_mixed_rejected(self):
        out = extract({
            "method": "POST",
            "headers": {"Content-Type":
                        "application/x-www-form-urlencoded"},
            "body": "access_token=tok_f",
            "query": "access_token=tok_q",
        })
        self.assertEqual(out["reason"], "multiple_methods")

    def test_missing_credentials_bare_challenge(self):
        out = extract({"method": "GET", "headers": {}},
                      policy={"realm": "secret-api"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], 401)
        self.assertIsNone(out["error"])
        self.assertEqual(out["reason"], "missing_credentials")
        self.assertIsNone(out["source"])
        self.assertIsNone(out["token"])
        self.assertEqual(out["www_authenticate"],
                         'Bearer realm="secret-api"')

    def test_missing_with_only_non_bearer_scheme(self):
        out = extract({"headers": {"Authorization": "Basic abc"}})
        self.assertEqual(out["reason"], "missing_credentials")
        self.assertIsNone(out["error"])


# ---------------------------------------------------------------------------
# Token verification
# ---------------------------------------------------------------------------

class TokenVerificationTest(unittest.TestCase):
    STORE = {
        "tok_store_1": {
            "sub": "alice",
            "aud": ["https://api.example.com"],
            "scopes": ["orders:read", "orders:write"],
            "exp": 5000,
        },
        "tok_str_scope": {
            "sub": "carol",
            "aud": "https://api.example.com",
            "scopes": "orders:read orders:write",
            "exp": 5000,
        },
        "tok_bad_sig": {"sub": "x", "signature_valid": False},
        "tok_revoked_flag": {"sub": "r1", "revoked": True},
        "tok_revoked_raw": {"sub": "r2"},
        "tok_revoked_jti": {"sub": "r3", "jti": "jti-revoked"},
        "tok_nbf_future": {"sub": "n1", "nbf": 2000, "exp": 5000},
        "tok_expired": {"sub": "e1", "nbf": 0, "exp": 1000},
        "tok_aud_wrong": {"sub": "a1", "aud": "https://other.example.com"},
    }

    def policy(self, **overrides):
        pol = {"now": 1500, "clock_skew": 0,
               "resource": "https://api.example.com"}
        pol.update(overrides)
        return pol

    def test_store_success_list_scopes_and_aud(self):
        ok, reason, claims = verify_token(
            "tok_store_1", self.STORE, self.policy())
        self.assertTrue(ok, reason)
        self.assertEqual(reason, "ok")
        self.assertEqual(claims["sub"], "alice")
        self.assertEqual(claims["aud"], ["https://api.example.com"])
        self.assertEqual(claims["granted_scopes"],
                         ["orders:read", "orders:write"])

    def test_string_scope_split(self):
        ok, _, claims = verify_token("tok_str_scope", self.STORE,
                                      self.policy())
        self.assertTrue(ok)
        self.assertEqual(claims["granted_scopes"],
                         ["orders:read", "orders:write"])

    def test_unknown_token_without_secret(self):
        ok, reason, claims = verify_token("nope", self.STORE, self.policy())
        self.assertFalse(ok)
        self.assertEqual(reason, "unknown_token")
        self.assertIsNone(claims)

    def test_store_signature_valid_false(self):
        ok, reason, _ = verify_token("tok_bad_sig", self.STORE, self.policy())
        self.assertEqual(reason, "invalid_signature")

    def test_revocation_three_vectors(self):
        pol = self.policy(revoked_tokens=["tok_revoked_raw"],
                          revoked_jtis=["jti-revoked"])
        for token, reason in [
            ("tok_revoked_flag", "token_revoked"),
            ("tok_revoked_raw", "token_revoked"),
            ("tok_revoked_jti", "token_revoked"),
        ]:
            ok, got, _ = verify_token(token, self.STORE, pol)
            self.assertFalse(ok, token)
            self.assertEqual(got, reason, token)

    def test_nbf_not_yet_valid_and_skew_boundary(self):
        time_policy = self.policy(resource=None)
        ok, reason, _ = verify_token("tok_nbf_future", self.STORE,
                                     time_policy | {"now": 1500})
        self.assertEqual(reason, "token_not_yet_valid")
        # now + skew == nbf is allowed (strict '<').
        ok, reason, _ = verify_token("tok_nbf_future", self.STORE,
                                     time_policy | {"now": 1900,
                                                    "clock_skew": 100})
        self.assertTrue(ok, reason)

    def test_expiration_boundary(self):
        time_policy = self.policy(resource=None)
        # now - skew >= exp -> expired at equality.
        ok, reason, _ = verify_token("tok_expired", self.STORE,
                                     time_policy | {"now": 1000})
        self.assertEqual(reason, "token_expired")
        # Skew leeway pulls the effective clock below exp -> valid.
        ok, reason, _ = verify_token("tok_expired", self.STORE,
                                     time_policy | {"now": 1040,
                                                    "clock_skew": 50})
        self.assertTrue(ok, reason)

    def test_audience_exact_case_sensitive_match(self):
        ok, reason, _ = verify_token("tok_store_1", self.STORE,
                                     self.policy(resource="https://api.example.com"))
        self.assertTrue(ok, reason)
        ok, reason, _ = verify_token("tok_aud_wrong", self.STORE,
                                     self.policy(resource="https://api.example.com"))
        self.assertEqual(reason, "audience_mismatch")
        # Case sensitivity: scheme/host casing differs -> no match.
        ok, reason, _ = verify_token("tok_store_1", self.STORE, self.policy(
            resource="https://API.example.com"))
        self.assertEqual(reason, "audience_mismatch")
        # resource=None disables the RFC 8707 check.
        ok, reason, _ = verify_token("tok_aud_wrong", self.STORE,
                                     self.policy(resource=None))
        self.assertTrue(ok, reason)

    def test_hmac_jwt_fixture_token_verifies(self):
        ok, reason, claims = verify_token(
            STRICT_JWT, {}, {"hmac_secret": STRICT_SECRET, "now": 1500})
        self.assertTrue(ok, reason)
        self.assertEqual(claims["sub"], "svc-bot")
        self.assertEqual(claims["aud"], ["https://api.example.com/v2"])
        self.assertEqual(claims["granted_scopes"], ["billing:read"])
        self.assertEqual(claims["jti"], "j-1")

    def test_hmac_two_part_compact_token(self):
        token = make_hmac_token({"sub": "compact", "exp": 9999},
                                secret="k", two_part=True)
        ok, reason, claims = verify_token(
            token, {}, {"hmac_secret": "k", "now": 0})
        self.assertTrue(ok, reason)
        self.assertEqual(claims["sub"], "compact")

    def test_hmac_bad_signature_and_wrong_secret(self):
        good = make_hmac_token({"sub": "u"}, secret="right")
        tampered = make_hmac_token({"sub": "u"}, secret="right",
                                   tamper_sig=True)
        self.assertEqual(verify_token(good, {},
                                      {"hmac_secret": "wrong"})[1],
                         "invalid_signature")
        self.assertEqual(verify_token(tampered, {},
                                      {"hmac_secret": "right"})[1],
                         "invalid_signature")

    def test_hmac_malformed_tokens(self):
        for token in ["a.b.c.d", "not-a-jwt", "aaa.bbb",
                      "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.sig"]:
            ok, reason, _ = verify_token(
                token, {}, {"hmac_secret": "secret"})
            self.assertEqual(reason, "invalid_signature", token)

    def test_revocation_lists_apply_to_jwt_claims(self):
        token = make_hmac_token(
            {"sub": "j", "jti": "jwt-1", "nbf": 0, "exp": 9999},
            secret="s")
        ok, reason, _ = verify_token(
            token, {}, {"hmac_secret": "s", "now": 1,
                        "revoked_jtis": ["jwt-1"]})
        self.assertEqual(reason, "token_revoked")
        ok, reason, _ = verify_token(
            token, {}, {"hmac_secret": "s", "now": 1,
                        "revoked_tokens": [token]})
        self.assertEqual(reason, "token_revoked")

    def test_store_takes_precedence_over_hmac(self):
        token = make_hmac_token({"sub": "jwt-user"}, secret="s")
        store = {token: {"sub": "store-user", "scopes": ["read"]}}
        ok, _, claims = verify_token(
            token, store, {"hmac_secret": "s", "now": 0})
        self.assertTrue(ok)
        self.assertEqual(claims["sub"], "store-user")


# ---------------------------------------------------------------------------
# End-to-end authorize arbitration and scope challenges
# ---------------------------------------------------------------------------

class AuthorizeArbitrationTest(unittest.TestCase):
    def test_full_success_header_jwt(self):
        result = authorize(
            {"method": "GET",
             "headers": {"authorization":
                          f"bearer   {STRICT_JWT}"}},
            policy={"realm": "billing", "hmac_secret": STRICT_SECRET,
                    "now": 1500,
                    "resource": "https://api.example.com/v2",
                    "required_scopes": ["billing:read"]},
        )
        self.assertTrue(result["allowed"])
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["reason"], "ok")
        self.assertEqual(result["source"], "header")
        self.assertEqual(result["sub"], "svc-bot")
        self.assertIsNone(result["www_authenticate"])

    def test_insufficient_scope_403_required_mode_header(self):
        store = {"tok_ro": {"sub": "bob",
                            "aud": "https://api.example.com/v2",
                            "scopes": ["orders:read"],
                            "nbf": 1000, "exp": 3000}}
        result = authorize(
            {"method": "POST",
             "headers": {"Authorization": "Bearer tok_ro"}},
            token_store=store,
            policy={"realm": "orders", "now": 1500,
                    "resource": "https://api.example.com/v2",
                    "required_scopes": ["orders:read", "orders:write"],
                    "scope_challenge_mode": "required"},
        )
        self.assertFalse(result["allowed"])
        self.assertEqual(result["status"], 403)
        self.assertEqual(result["error"], "insufficient_scope")
        self.assertEqual(result["reason"], "insufficient_scope")
        self.assertEqual(result["missing_scopes"], ["orders:write"])
        self.assertEqual(
            result["www_authenticate"],
            'Bearer realm="orders", error="insufficient_scope", '
            'scope="orders:read orders:write"',
        )

    def test_insufficient_scope_missing_mode_and_escaped_realm(self):
        store = {"tok_ro": {"sub": "bob",
                            "aud": "https://api.example.com/v2",
                            "scopes": ["orders:read"],
                            "nbf": 1000, "exp": 3000}}
        result = authorize(
            {"method": "POST",
             "headers": {"Authorization": "Bearer tok_ro"}},
            token_store=store,
            policy={"realm": 'corp "orders"', "now": 1500,
                    "resource": "https://api.example.com/v2",
                    "required_scopes": ["orders:read", "orders:write"],
                    "scope_challenge_mode": "missing"},
        )
        self.assertEqual(result["status"], 403)
        self.assertEqual(result["missing_scopes"], ["orders:write"])
        self.assertEqual(
            result["www_authenticate"],
            'Bearer realm="corp \\"orders\\"", '
            'error="insufficient_scope", scope="orders:write"',
        )

    def test_duplicate_required_scopes_deduped_in_challenge(self):
        store = {"t": {"scopes": ["a"]}}
        result = authorize(
            {"headers": {"Authorization": "Bearer t"}},
            token_store=store,
            policy={"required_scopes": ["a", "b", "b", "c"],
                    "scope_challenge_mode": "required"},
        )
        self.assertEqual(result["status"], 403)
        self.assertEqual(result["missing_scopes"], ["b", "c"])
        self.assertIn('scope="a b c"', result["www_authenticate"])

    def test_extraction_failure_short_circuits_verification(self):
        result = authorize(
            {"headers": {"Authorization": "Bearer bad token!"}},
            token_store={"bad token!": {"sub": "x"}},
        )
        self.assertEqual(result["status"], 400)
        self.assertEqual(result["error"], "invalid_request")
        self.assertEqual(result["reason"], "malformed_bearer_header")
        self.assertIsNone(result["sub"])

    def test_verification_failure_uses_invalid_token_challenge(self):
        result = authorize(
            {"headers": {"Authorization": "Bearer unknown"}},
        )
        self.assertEqual(result["status"], 401)
        self.assertEqual(result["error"], "invalid_token")
        self.assertEqual(result["reason"], "unknown_token")
        self.assertEqual(
            result["www_authenticate"],
            'Bearer realm="api", error="invalid_token"',
        )

    def test_form_channel_authorize_happy_path(self):
        store = {"tok_form": {"sub": "form-user", "scopes": ["form:write"]}}
        result = authorize(
            {"method": "POST",
             "headers": {"Content-Type":
                         "application/x-www-form-urlencoded"},
             "body": "access_token=tok_form"},
            token_store=store,
            policy={"required_scopes": ["form:write"]},
        )
        self.assertTrue(result["allowed"], result)
        self.assertEqual(result["source"], "form")
        self.assertEqual(result["sub"], "form-user")


# ---------------------------------------------------------------------------
# Schema / configuration validation through evaluate_case
# ---------------------------------------------------------------------------

class SchemaValidationTest(unittest.TestCase):
    def test_all_fixture_cases_are_schema_valid(self):
        for path in sorted(FIXTURES.glob("*.json")):
            report = evaluate_case(
                json.loads(path.read_text(encoding="utf-8")),
                default_name=path.stem)
            self.assertTrue(report["valid"],
                            f"{path.name}: {report['error']}")

    def test_case_must_have_operations_list(self):
        self.assertFalse(evaluate_case({})["valid"])
        self.assertFalse(evaluate_case({"operations": "nope"})["valid"])
        self.assertFalse(evaluate_case(["not", "a", "case"])["valid"])
        self.assertFalse(evaluate_case(None)["valid"])

    def test_operation_must_be_object_and_known_op(self):
        report = case_report(["not-an-op"])
        self.assertFalse(report["valid"])
        report = case_report([{"op": "frobnicate"}])
        self.assertFalse(report["valid"])
        self.assertIn("unsupported op", report["error"])

    def test_duplicate_headers_differing_only_by_case(self):
        report = case_report([{
            "op": "extract",
            "request": {"headers": {
                "Authorization": "Bearer a",
                "authorization": "Bearer b"}}},
        ])
        self.assertFalse(report["valid"])
        self.assertIn("duplicate header name differing only by case",
                      report["error"])
        self.assertEqual(report["results"], [])

    def test_header_value_bad_type(self):
        report = case_report([{
            "op": "extract",
            "request": {"headers": {"Authorization": 123}},
        }])
        self.assertFalse(report["valid"])

    def test_invalid_realm_control_chars(self):
        for realm in ["bad\nrealm", "bad\x00realm", "del\x7f"]:
            report = case_report([{
                "op": "extract",
                "request": {"headers": {}},
                "policy": {"realm": realm},
            }])
            self.assertFalse(report["valid"], realm)
            self.assertIn("realm", report["error"])

    def test_valid_realm_allows_space_and_unicode(self):
        report = case_report([{
            "op": "extract",
            "request": {"headers": {}},
            "policy": {"realm": 'api gw-示例 "x"\\y'},
        }])
        self.assertTrue(report["valid"], report["error"])

    def test_invalid_scope_tokens(self):
        for bad in [["has space"], ['has"quote'], ["back\\slash"], [""],
                    ["bad\x01"]]:
            report = case_report([{
                "op": "authorize",
                "request": {"headers": {}},
                "policy": {"required_scopes": bad},
            }])
            self.assertFalse(report["valid"], bad)

    def test_invalid_mode_and_integer_types(self):
        bad_policies = [
            {"scope_challenge_mode": "all"},
            {"clock_skew": -1},
            {"clock_skew": True},
            {"now": False},
            {"now": "1500"},
            {"allow_form": "yes"},
            {"allow_query": 1},
            {"resource": 123},
            {"hmac_secret": 123},
            {"revoked_tokens": ["ok", 1]},
            {"required_scopes": "read"},
        ]
        for policy in bad_policies:
            report = case_report([{
                "op": "extract",
                "request": {"headers": {}},
                "policy": policy,
            }])
            self.assertFalse(report["valid"], policy)

    def test_direct_function_raises_config_error(self):
        with self.assertRaises(BearerConfigError):
            extract_bearer_token({"headers": {}}, {"realm": "bad\n"})
        with self.assertRaises(BearerConfigError):
            authorize_request({"headers": {}}, policy={"clock_skew": -2})


# ---------------------------------------------------------------------------
# End-to-end strict_rfc6750.json regression table
# ---------------------------------------------------------------------------

class StrictRfc6750FixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = json.loads(
            (FIXTURES / "strict_rfc6750.json").read_text(encoding="utf-8"))
        cls.report = evaluate_case(cls.case)
        cls.results = cls.report["results"]

    def test_case_schema_valid_and_seven_operations(self):
        self.assertTrue(self.report["valid"], self.report["error"])
        self.assertEqual(self.report["name"], "strict_rfc6750")
        self.assertEqual(len(self.results), 7)

    def test_op1_lowercase_scheme_multi_space_jwt_happy_path(self):
        r = self.results[0]
        self.assertEqual(r["op"], "authorize")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["reason"], "ok")
        self.assertEqual(r["source"], "header")
        self.assertEqual(r["sub"], "svc-bot")
        self.assertEqual(r["aud"], ["https://api.example.com/v2"])
        self.assertEqual(r["granted_scopes"], ["billing:read"])
        self.assertEqual(r["missing_scopes"], [])
        self.assertIsNone(r["www_authenticate"])

    def test_op2_malformed_bearer_header(self):
        r = self.results[1]
        self.assertEqual(r["op"], "extract")
        self.assertFalse(r["ok"])
        self.assertEqual((r["status"], r["error"], r["reason"]),
                         (400, "invalid_request", "malformed_bearer_header"))
        self.assertEqual(r["source"], "header")
        self.assertIsNone(r["token"])
        self.assertEqual(r["www_authenticate"],
                         'Bearer realm="billing", error="invalid_request"')

    def test_op3_header_query_mixed_multiple_methods(self):
        r = self.results[2]
        self.assertEqual(r["op"], "authorize")
        self.assertFalse(r["allowed"])
        self.assertEqual((r["status"], r["error"], r["reason"]),
                         (400, "invalid_request", "multiple_methods"))
        self.assertEqual(r["source"], "multiple")
        self.assertEqual(r["www_authenticate"],
                         'Bearer realm="billing", error="invalid_request"')

    def test_op4_get_form_method_not_allowed(self):
        r = self.results[3]
        self.assertEqual(r["op"], "extract")
        self.assertFalse(r["ok"])
        self.assertEqual((r["status"], r["error"], r["reason"]),
                         (400, "invalid_request", "form_method_not_allowed"))
        self.assertEqual(r["source"], "form")
        self.assertEqual(r["www_authenticate"],
                         'Bearer realm="billing", error="invalid_request"')

    def test_op5_missing_credentials_bare_challenge(self):
        r = self.results[4]
        self.assertEqual(r["op"], "authorize")
        self.assertFalse(r["allowed"])
        self.assertEqual((r["status"], r["error"], r["reason"]),
                         (401, None, "missing_credentials"))
        self.assertIsNone(r["source"])
        self.assertEqual(r["www_authenticate"], 'Bearer realm="billing"')

    def test_op6_rfc8707_audience_mismatch(self):
        r = self.results[5]
        self.assertEqual(r["op"], "authorize")
        self.assertFalse(r["allowed"])
        self.assertEqual((r["status"], r["error"], r["reason"]),
                         (401, "invalid_token", "audience_mismatch"))
        self.assertEqual(r["source"], "header")
        self.assertEqual(r["www_authenticate"],
                         'Bearer realm="billing", error="invalid_token"')

    def test_op7_insufficient_scope_escaped_challenge(self):
        r = self.results[6]
        self.assertEqual(r["op"], "authorize")
        self.assertFalse(r["allowed"])
        self.assertEqual((r["status"], r["error"], r["reason"]),
                         (403, "insufficient_scope", "insufficient_scope"))
        self.assertEqual(r["source"], "header")
        self.assertEqual(r["sub"], "bob")
        self.assertEqual(r["aud"], ["https://api.example.com/v2"])
        self.assertEqual(r["granted_scopes"], ["orders:read"])
        self.assertEqual(r["missing_scopes"], ["orders:write"])
        self.assertEqual(
            r["www_authenticate"],
            'Bearer realm="corp \\"orders\\"", '
            'error="insufficient_scope", scope="orders:write"',
        )


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

class CliTest(unittest.TestCase):
    def test_cli_strict_fixture_exits_zero_and_reports(self):
        import bearer_check

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = bearer_check.main(
                [str(FIXTURES / "strict_rfc6750.json")])
        self.assertEqual(code, 0)
        reports = json.loads(buf.getvalue())
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(len(reports[0]["results"]), 7)

    def test_cli_no_arguments_returns_2(self):
        import bearer_check

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = bearer_check.main([])
        self.assertEqual(code, 2)

    def test_cli_invalid_case_file_exits_one(self):
        import bearer_check

        fd, path = tempfile.mkstemp(suffix=".json", text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"name": "bad",
                           "operations": [{"op": "nope"}]}, fh)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = bearer_check.main([path])
            self.assertEqual(code, 1)
            reports = json.loads(buf.getvalue())
            self.assertFalse(reports[0]["valid"])
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()

