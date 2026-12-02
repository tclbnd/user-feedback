"""Unit tests for jwsguard (RFC 7515 / 7519 / 7797 strict verification)."""
import base64
import hashlib
import hmac
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from jwsguard import JwsError, verify_case, verify_token
from jwsguard.verifier import HMAC_ALGS, _b64url_decode

ROOT = Path(__file__).resolve().parent.parent

B64URL_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
SECRET = b"unit-test-secret-key-material-0123456789"
KID = "k1"
KEYS = {KID: {"alg": "HS256", "secret_b64": base64.b64encode(SECRET).decode("ascii")}}
NOW = 1_700_000_000


def b64u(raw):
    """Unpadded Base64URL encode bytes."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def dirty_trailing_bits(segment):
    """Return a variant of a Base64URL segment that decodes identically but
    carries non-zero padding bits (and is therefore non-canonical)."""
    remainder = len(segment) % 4
    assert remainder in (2, 3), "segment has no partial final group"
    index = B64URL_ALPHABET.index(segment[-1])
    unused_bits = 2 if remainder == 3 else 4
    keep_mask = (0x3F << unused_bits) & 0x3F
    return segment[:-1] + B64URL_ALPHABET[(index & keep_mask) | 1]


def compact(header, payload, secret=SECRET, alg="HS256", b64=True):
    """Build a compact JWS. ``header`` may be a dict or pre-serialized bytes."""
    if isinstance(header, (dict, list)):
        header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    elif isinstance(header, str):
        header_bytes = header.encode("utf-8")
    else:
        header_bytes = header
    header_b64 = b64u(header_bytes)

    if b64:
        payload_bytes = payload.encode("utf-8") if isinstance(payload, str) else payload
        segment = b64u(payload_bytes)
        signing_input = header_b64.encode("ascii") + b"." + segment.encode("ascii")
    else:
        segment = payload if isinstance(payload, str) else payload.decode("utf-8")
        signing_input = header_b64.encode("ascii") + b"." + segment.encode("utf-8")

    signature = hmac.new(secret, signing_input, HMAC_ALGS[alg]).digest()
    return header_b64 + "." + segment + "." + b64u(signature)


def base_policy(**overrides):
    policy = {
        "allowed_algs": ["HS256"],
        "leeway": 0,
        "require_exp": False,
        "require_jti": False,
        "replay_protection": False,
        "supported_crit": ["b64"],
    }
    policy.update(overrides)
    return policy


def run_token(token, mode="jwt", now=NOW, keys=None, **policy_overrides):
    case = {
        "now": now,
        "keys": KEYS if keys is None else keys,
        "policy": base_policy(**policy_overrides),
        "tokens": [{"id": "t", "token": token, "mode": mode}],
    }
    report = verify_case(case)
    assert len(report["results"]) == 1, report
    return report["results"][0], report


def jwt_claims(**overrides):
    claims = {"iss": "gw", "aud": "svc", "exp": NOW + 600}
    claims.update(overrides)
    return json.dumps(claims, separators=(",", ":"))


HEADER = {"alg": "HS256", "typ": "JWT", "kid": KID}


class BasicJwsGuardTest(unittest.TestCase):
    def test_basic_session_passes(self):
        case = json.loads((ROOT / "fixtures/basic_session.json").read_text(encoding="utf-8"))
        report = verify_case(case)
        self.assertTrue(report["valid"])
        self.assertEqual(report["passed"], 2)
        self.assertEqual(report["failed"], 0)
        self.assertEqual(report["results"][0]["alg"], "HS256")
        self.assertEqual(report["results"][0]["kid"], "k-prod-1")
        self.assertEqual(report["results"][0]["claims"]["sub"], "user-42")
        self.assertEqual(report["results"][1]["claims"]["sub"], "user-99")

    def test_simple_jwt_passes(self):
        token = compact(HEADER, jwt_claims())
        result, report = run_token(token)
        self.assertTrue(result["valid"], result["error"])
        self.assertTrue(report["valid"])
        self.assertEqual(result["alg"], "HS256")
        self.assertEqual(result["kid"], KID)
        self.assertIs(result["b64"], True)
        self.assertEqual(result["claims"]["iss"], "gw")
        self.assertIsNone(result["error"])


class AuditBatchTest(unittest.TestCase):
    """The shipped audit batch must accept the good tokens and reject the bad."""

    @classmethod
    def setUpClass(cls):
        case = json.loads(
            (ROOT / "fixtures/audit_batch.json").read_text(encoding="utf-8")
        )
        cls.report = verify_case(case)
        cls.by_id = {item["id"]: item for item in cls.report["results"]}

    def test_counts(self):
        self.assertFalse(self.report["valid"])
        self.assertEqual(self.report["passed"], 3)
        self.assertEqual(self.report["failed"], 7)
        self.assertIsNone(self.report["error"])

    def test_ok_hs384_crit(self):
        item = self.by_id["ok_hs384_crit"]
        self.assertTrue(item["valid"], item["error"])
        self.assertEqual(item["alg"], "HS384")
        self.assertEqual(item["kid"], "k-hs384")
        self.assertIs(item["b64"], True)

    def test_ok_unencoded_jws(self):
        item = self.by_id["ok_unencoded_jws"]
        self.assertTrue(item["valid"], item["error"])
        self.assertIs(item["b64"], False)
        self.assertIsNone(item["claims"])
        self.assertEqual(
            item["payload_text"], "evt:order_paid|tenant:cn-east|amount:19900"
        )

    def test_ok_unencoded_jwt(self):
        item = self.by_id["ok_unencoded_jwt"]
        self.assertTrue(item["valid"], item["error"])
        self.assertIs(item["b64"], False)
        self.assertEqual(item["claims"]["sub"], "svc-billing")

    def test_bad_tokens_rejected(self):
        expectations = {
            "bad_alg_none": "none",
            "bad_dup_header_key": "duplicate",
            "bad_b64_trailing_bits": "trailing bits",
            "bad_b64_false_no_crit": "crit",
            "bad_exp_exact_boundary": "expired",
            "bad_aud_substring": "aud",
            "bad_jti_replay": "replay",
        }
        for token_id, needle in expectations.items():
            with self.subTest(token_id=token_id):
                item = self.by_id[token_id]
                self.assertFalse(item["valid"])
                self.assertIn(needle, item["error"])
                self.assertIsNone(item["claims"])
                self.assertIsNone(item["header"])


class Base64UrlStrictnessTest(unittest.TestCase):
    def test_rejects_padding(self):
        for bad in ("Iw=", "Ix==", "abc=", "YQ==="):
            with self.subTest(segment=bad):
                with self.assertRaises(JwsError) as ctx:
                    _b64url_decode(bad)
                self.assertIn("Base64URL", str(ctx.exception))

    def test_padded_token_rejected(self):
        token = compact(HEADER, jwt_claims())
        header, payload, sig = token.split(".")
        for position in range(3):
            with self.subTest(position=position):
                padding = "=" * ((4 - len(sig) % 4) % 4)
                parts = [header, payload, sig]
                parts[position] = parts[position] + padding
                bad = ".".join(parts)
                result, _ = run_token(bad)
                self.assertFalse(result["valid"])
                self.assertIn("Base64URL", result["error"])

    def test_rejects_standard_alphabet(self):
        for bad in ("ab+c", "ab/c", "ab c", "ab\nc", "ab.c"):
            with self.subTest(segment=bad):
                with self.assertRaises(JwsError):
                    _b64url_decode(bad)

    def test_rejects_impossible_length(self):
        with self.assertRaises(JwsError):
            _b64url_decode("abcde")
        with self.assertRaises(JwsError):
            _b64url_decode("A")

    def test_rejects_non_zero_trailing_bits(self):
        # "Iw" and "Ix" both decode to b"#", but only "Iw" is canonical.
        self.assertEqual(_b64url_decode("Iw"), b"#")
        with self.assertRaises(JwsError) as ctx:
            _b64url_decode("Ix")
        self.assertIn("trailing bits", str(ctx.exception))

    def test_non_canonical_signature_rejected(self):
        token = compact(HEADER, jwt_claims())
        header, payload, sig = token.split(".")
        self.assertIn(len(sig) % 4, (2, 3))
        tampered = header + "." + payload + "." + dirty_trailing_bits(sig)
        result, report = run_token(tampered)
        self.assertFalse(result["valid"])
        self.assertIn("trailing bits", result["error"])
        self.assertFalse(report["valid"])

    def test_non_canonical_payload_rejected_even_with_valid_signature(self):
        segment = None
        for pad in range(64):
            candidate = b64u(('{"exp":%d,"pad":%d}' % (NOW + 600, pad)).encode("utf-8"))
            if len(candidate) % 4 in (2, 3):
                segment = candidate
                break
        self.assertIsNotNone(segment, "could not build a partial Base64URL group")
        dirty = dirty_trailing_bits(segment)
        header_b64 = b64u(json.dumps(HEADER, separators=(",", ":")).encode("utf-8"))
        signing_input = header_b64.encode("ascii") + b"." + dirty.encode("ascii")
        signature = hmac.new(SECRET, signing_input, hashlib.sha256).digest()
        token = header_b64 + "." + dirty + "." + b64u(signature)
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("trailing bits", result["error"])

    def test_whitespace_wrapped_token_rejected(self):
        token = compact(HEADER, jwt_claims())
        result, _ = run_token("  " + token + "  ")
        self.assertFalse(result["valid"])


class JsonStrictnessTest(unittest.TestCase):
    def test_duplicate_header_key(self):
        raw = '{"alg":"HS256","alg":"none","kid":"%s"}' % KID
        token = compact(raw.encode("utf-8"), jwt_claims())
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("duplicate", result["error"])

    def test_duplicate_claims_key(self):
        claims = '{"exp":%d,"exp":%d}' % (NOW + 600, NOW + 900)
        token = compact(HEADER, claims)
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("duplicate", result["error"])

    def test_nan_and_infinity_claims_rejected(self):
        for literal in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(literal=literal):
                token = compact(HEADER, '{"exp":%s}' % literal)
                result, _ = run_token(token)
                self.assertFalse(result["valid"])
                self.assertIn("non-finite", result["error"])

    def test_header_must_be_object(self):
        token = compact("[1,2,3]", jwt_claims())
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("header must be a JSON object", result["error"])

    def test_claims_must_be_object(self):
        token = compact(HEADER, "[1,2,3]")
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("claims must be a JSON object", result["error"])

    def test_invalid_utf8_header_rejected(self):
        raw = b'{"alg":"HS256","kid":"\xff"}'
        token = compact(raw, jwt_claims())
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("UTF-8", result["error"])


class AlgorithmAndKeyTest(unittest.TestCase):
    def test_alg_none_variants_rejected(self):
        for alg in ("none", "None", "NONE", "nOnE", " none "):
            with self.subTest(alg=alg):
                header = {"alg": alg, "kid": KID}
                token = compact(header, jwt_claims()).rsplit(".", 1)[0] + "."
                result, _ = run_token(token, allowed_algs=["HS256"])
                self.assertFalse(result["valid"])
                self.assertIn("none", result["error"].lower())

    def test_alg_not_whitelisted(self):
        keys = {KID: {"alg": "HS384", "secret_b64": base64.b64encode(SECRET).decode()}}
        token = compact({"alg": "HS384", "kid": KID}, jwt_claims(), alg="HS384")
        result, _ = run_token(token, keys=keys, allowed_algs=["HS256"])
        self.assertFalse(result["valid"])
        self.assertIn("not allowed", result["error"])

    def test_alg_missing(self):
        token = compact({"kid": KID}, jwt_claims())
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("alg", result["error"])

    def test_alg_non_string(self):
        token = compact({"alg": 256, "kid": KID}, jwt_claims())
        result, _ = run_token(token)
        self.assertFalse(result["valid"])

    def test_key_bound_to_different_alg(self):
        keys = {KID: {"alg": "HS512", "secret_b64": base64.b64encode(SECRET).decode()}}
        token = compact(HEADER, jwt_claims())
        result, _ = run_token(token, keys=keys, allowed_algs=["HS256", "HS512"])
        self.assertFalse(result["valid"])
        self.assertIn("not bound", result["error"])

    def test_unknown_kid(self):
        token = compact({"alg": "HS256", "kid": "missing"}, jwt_claims())
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("unknown kid", result["error"])

    def test_missing_and_empty_kid(self):
        for header in ({"alg": "HS256"}, {"alg": "HS256", "kid": ""}):
            with self.subTest(header=header):
                token = compact(header, jwt_claims())
                result, _ = run_token(token)
                self.assertFalse(result["valid"])
                self.assertIn("kid", result["error"])

    def test_signature_mismatch(self):
        token = compact(HEADER, jwt_claims(), secret=b"a-different-secret")
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("signature mismatch", result["error"])

    def test_empty_signature_rejected(self):
        token = compact(HEADER, jwt_claims()).rsplit(".", 1)[0] + "."
        result, _ = run_token(token)
        self.assertFalse(result["valid"])

    def test_signature_uses_constant_time_comparison(self):
        token = compact(HEADER, jwt_claims())
        calls = []
        real_compare = hmac.compare_digest

        def spy(left, right):
            calls.append((left, right))
            return real_compare(left, right)

        with mock.patch("jwsguard.verifier.hmac.compare_digest", side_effect=spy):
            result, _ = run_token(token)
        self.assertTrue(result["valid"], result["error"])
        self.assertEqual(len(calls), 1)

    def test_hs384_and_hs512_supported(self):
        for alg in ("HS384", "HS512"):
            with self.subTest(alg=alg):
                keys = {
                    KID: {
                        "alg": alg,
                        "secret_b64": base64.b64encode(SECRET).decode("ascii"),
                    }
                }
                token = compact({"alg": alg, "kid": KID}, jwt_claims(), alg=alg)
                result, _ = run_token(token, keys=keys, allowed_algs=[alg])
                self.assertTrue(result["valid"], result["error"])
                self.assertEqual(result["alg"], alg)


class CritAndUnencodedPayloadTest(unittest.TestCase):
    def test_unencoded_jws_and_jwt(self):
        header = {"alg": "HS256", "kid": KID, "b64": False, "crit": ["b64"]}
        token = compact(header, "raw payload | with spaces: ✓", b64=False)
        result, _ = run_token(token, mode="jws")
        self.assertTrue(result["valid"], result["error"])
        self.assertIs(result["b64"], False)
        self.assertIsNone(result["claims"])
        self.assertEqual(result["payload_text"], "raw payload | with spaces: ✓")

    def test_unencoded_jwt_claims_verified(self):
        header = {"alg": "HS256", "kid": KID, "b64": False, "crit": ["b64"]}
        token = compact(header, jwt_claims(sub="svc"), b64=False)
        result, _ = run_token(token, mode="jwt")
        self.assertTrue(result["valid"], result["error"])
        self.assertEqual(result["claims"]["sub"], "svc")

    def test_b64_false_requires_crit_entry(self):
        header = {"alg": "HS256", "kid": KID, "b64": False}
        token = compact(header, "payload", b64=False)
        result, _ = run_token(token, mode="jws")
        self.assertFalse(result["valid"])
        self.assertIn("crit", result["error"])

    def test_b64_false_with_empty_crit_rejected(self):
        header = {"alg": "HS256", "kid": KID, "b64": False, "crit": []}
        token = compact(header, "payload", b64=False)
        result, _ = run_token(token, mode="jws")
        self.assertFalse(result["valid"])
        self.assertIn("crit", result["error"])

    def test_b64_must_be_boolean(self):
        for value in ("false", 0, 1, None):
            with self.subTest(value=value):
                header = {"alg": "HS256", "kid": KID, "b64": value, "crit": ["b64"]}
                token = compact(header, "payload", b64=False)
                result, _ = run_token(token, mode="jws")
                self.assertFalse(result["valid"])
                self.assertIn("boolean", result["error"])

    def test_crit_must_be_array_of_strings(self):
        for crit in ("b64", [1], [""], None):
            with self.subTest(crit=crit):
                header = {"alg": "HS256", "kid": KID, "crit": crit}
                token = compact(header, jwt_claims())
                result, _ = run_token(token)
                self.assertFalse(result["valid"])
                self.assertIn("crit", result["error"])

    def test_crit_duplicates_rejected(self):
        header = {"alg": "HS256", "kid": KID, "crit": ["b64", "b64"], "b64": True}
        token = compact(header, jwt_claims())
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("duplicate", result["error"])

    def test_crit_standard_header_names_rejected(self):
        for name in ("alg", "jku", "jwk", "kid", "x5u", "x5c", "x5t", "x5t#S256",
                     "typ", "cty", "crit"):
            with self.subTest(name=name):
                header = {"alg": "HS256", "kid": KID}
                if name not in ("alg", "crit"):
                    header[name] = "ignored-value"
                header["crit"] = [name]
                token = compact(header, jwt_claims())
                result, _ = run_token(token)
                self.assertFalse(result["valid"])
                self.assertIn("standard header", result["error"])

    def test_crit_name_must_be_present_in_header(self):
        header = {"alg": "HS256", "kid": KID, "crit": ["x-tenant"]}
        token = compact(header, jwt_claims())
        result, _ = run_token(token, supported_crit=["b64", "x-tenant"])
        self.assertFalse(result["valid"])
        self.assertIn("missing", result["error"])

    def test_crit_name_must_be_supported(self):
        header = {"alg": "HS256", "kid": KID, "crit": ["x-tenant"], "x-tenant": "a"}
        token = compact(header, jwt_claims())
        result, _ = run_token(token, supported_crit=["b64"])
        self.assertFalse(result["valid"])
        self.assertIn("unsupported", result["error"])

    def test_supported_crit_extension_accepted(self):
        header = {"alg": "HS256", "kid": KID, "crit": ["x-tenant"], "x-tenant": "cn"}
        token = compact(header, jwt_claims())
        result, _ = run_token(token, supported_crit=["b64", "x-tenant"])
        self.assertTrue(result["valid"], result["error"])


class TimeClaimTest(unittest.TestCase):
    def test_exp_boundary_is_expired(self):
        token = compact(HEADER, jwt_claims(exp=NOW))
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("expired", result["error"])

    def test_exp_within_leeway(self):
        token = compact(HEADER, jwt_claims(exp=NOW + 1))
        result, _ = run_token(token)
        self.assertTrue(result["valid"], result["error"])

    def test_exp_leeway_boundary_is_expired(self):
        token = compact(HEADER, jwt_claims(exp=NOW - 5))
        result, _ = run_token(token, leeway=5)
        self.assertFalse(result["valid"])
        self.assertIn("expired", result["error"])

    def test_nbf_boundary_with_leeway(self):
        token = compact(HEADER, jwt_claims(nbf=NOW + 5))
        result, _ = run_token(token, leeway=5)
        self.assertTrue(result["valid"], result["error"])
        token = compact(HEADER, jwt_claims(nbf=NOW + 6))
        result, _ = run_token(token, leeway=5)
        self.assertFalse(result["valid"])
        self.assertIn("not active", result["error"])

    def test_iat_in_future_rejected(self):
        token = compact(HEADER, jwt_claims(iat=NOW + 6))
        result, _ = run_token(token, leeway=5)
        self.assertFalse(result["valid"])
        self.assertIn("future", result["error"])

    def test_max_age(self):
        token = compact(HEADER, jwt_claims(iat=NOW - 500))
        result, _ = run_token(token, max_age=500)
        self.assertTrue(result["valid"], result["error"])
        token = compact(HEADER, jwt_claims(iat=NOW - 501))
        result, _ = run_token(token, max_age=500)
        self.assertFalse(result["valid"])
        self.assertIn("max_age", result["error"])

    def test_max_age_requires_iat(self):
        token = compact(HEADER, jwt_claims())
        result, _ = run_token(token, max_age=60)
        self.assertFalse(result["valid"])
        self.assertIn("iat", result["error"])

    def test_require_exp(self):
        token = compact(HEADER, json.dumps({"iss": "gw"}))
        result, _ = run_token(token, require_exp=True)
        self.assertFalse(result["valid"])
        self.assertIn("missing exp", result["error"])

    def test_numeric_date_must_be_number(self):
        for name in ("exp", "nbf", "iat"):
            for value in ("1700000600", True, False, None, [1], {"a": 1}):
                with self.subTest(name=name, value=value):
                    token = compact(HEADER, json.dumps({name: value}))
                    result, _ = run_token(token)
                    self.assertFalse(result["valid"])
                    self.assertIn("finite number", result["error"])

    def test_float_numeric_date_accepted(self):
        token = compact(HEADER, jwt_claims(exp=NOW + 0.5))
        result, _ = run_token(token)
        self.assertTrue(result["valid"], result["error"])


class IdentityClaimTest(unittest.TestCase):
    def test_issuer_exact_match(self):
        token = compact(HEADER, jwt_claims(iss="gw"))
        result, _ = run_token(token, issuer="gw")
        self.assertTrue(result["valid"], result["error"])
        token = compact(HEADER, jwt_claims(iss="gw-evil"))
        result, _ = run_token(token, issuer="gw")
        self.assertFalse(result["valid"])
        self.assertIn("issuer", result["error"])

    def test_subject_exact_match(self):
        token = compact(HEADER, jwt_claims(sub="svc"))
        result, _ = run_token(token, subject="svc")
        self.assertTrue(result["valid"], result["error"])
        token = compact(HEADER, jwt_claims(sub=42))
        result, _ = run_token(token, subject="42")
        self.assertFalse(result["valid"])
        self.assertIn("subject", result["error"])

    def test_audience_is_not_substring_matched(self):
        token = compact(HEADER, jwt_claims(aud="shadow-pay-api-v2"))
        result, _ = run_token(token, audiences=["pay-api"])
        self.assertFalse(result["valid"])
        self.assertIn("aud", result["error"])

    def test_audience_string_and_array(self):
        for aud in ("pay-api", ["other", "pay-api"]):
            with self.subTest(aud=aud):
                token = compact(HEADER, jwt_claims(aud=aud))
                result, _ = run_token(token, audiences=["pay-api", "audit-api"])
                self.assertTrue(result["valid"], result["error"])

    def test_audience_missing_or_wrong_type(self):
        for aud in (None, 5, ["pay-api", 5], {"a": "pay-api"}):
            with self.subTest(aud=aud):
                claims = {"exp": NOW + 600}
                if aud is not None:
                    claims["aud"] = aud
                token = compact(HEADER, json.dumps(claims))
                result, _ = run_token(token, audiences=["pay-api"])
                self.assertFalse(result["valid"])
                self.assertIn("aud", result["error"])


class ReplayProtectionTest(unittest.TestCase):
    def _case(self, tokens, **policy_overrides):
        return {
            "now": NOW,
            "keys": KEYS,
            "policy": base_policy(replay_protection=True, **policy_overrides),
            "tokens": tokens,
        }

    def test_duplicate_jti_in_session_rejected(self):
        token = compact(HEADER, jwt_claims(jti="j-1"))
        report = verify_case(
            self._case(
                [
                    {"id": "first", "token": token, "mode": "jwt"},
                    {"id": "second", "token": token, "mode": "jwt"},
                ]
            )
        )
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["failed"], 1)
        self.assertTrue(report["results"][0]["valid"])
        self.assertFalse(report["results"][1]["valid"])
        self.assertIn("replay", report["results"][1]["error"])

    def test_rejected_token_does_not_poison_replay_cache(self):
        bad = compact(HEADER, jwt_claims(jti="j-2", aud="wrong"))
        good = compact(HEADER, jwt_claims(jti="j-2"))
        report = verify_case(
            self._case(
                [
                    {"id": "bad", "token": bad, "mode": "jwt"},
                    {"id": "good", "token": good, "mode": "jwt"},
                ],
                audiences=["svc"],
            )
        )
        self.assertFalse(report["results"][0]["valid"])
        self.assertTrue(report["results"][1]["valid"], report["results"][1]["error"])

    def test_replay_cache_is_session_scoped(self):
        token = compact(HEADER, jwt_claims(jti="j-3"))
        first = verify_case(
            self._case([{"id": "a", "token": token, "mode": "jwt"}])
        )
        second = verify_case(
            self._case([{"id": "b", "token": token, "mode": "jwt"}])
        )
        self.assertTrue(first["valid"])
        self.assertTrue(second["valid"])

    def test_replay_protection_requires_jti(self):
        token = compact(HEADER, jwt_claims())
        report = verify_case(self._case([{"id": "a", "token": token, "mode": "jwt"}]))
        self.assertFalse(report["results"][0]["valid"])
        self.assertIn("jti", report["results"][0]["error"])

    def test_require_jti(self):
        token = compact(HEADER, jwt_claims())
        result, _ = run_token(token, require_jti=True)
        self.assertFalse(result["valid"])
        self.assertIn("jti", result["error"])
        token = compact(HEADER, jwt_claims(jti=""))
        result, _ = run_token(token, require_jti=True)
        self.assertFalse(result["valid"])
        token = compact(HEADER, jwt_claims(jti=123))
        result, _ = run_token(token)
        self.assertFalse(result["valid"])
        self.assertIn("jti", result["error"])

    def test_verify_token_accepts_shared_seen_set(self):
        token = compact(HEADER, jwt_claims(jti="j-4"))
        seen = set()
        policy = base_policy(replay_protection=True)
        verify_token(token, KEYS, policy, NOW, seen_jti=seen)
        with self.assertRaises(JwsError):
            verify_token(token, KEYS, policy, NOW, seen_jti=seen)


class MalformedTokenTest(unittest.TestCase):
    def test_bad_shapes(self):
        token = compact(HEADER, jwt_claims())
        header, payload, sig = token.split(".")
        bad_tokens = [
            None,
            123,
            "",
            "abc",
            header + "." + payload,
            header + "." + payload + "." + sig + ".extra",
            "..",
        ]
        for bad in bad_tokens:
            with self.subTest(token=bad):
                result, _ = run_token(bad)
                self.assertFalse(result["valid"])
                self.assertTrue(result["error"])

    def test_unsupported_mode(self):
        token = compact(HEADER, jwt_claims())
        case = {
            "now": NOW,
            "keys": KEYS,
            "policy": base_policy(),
            "tokens": [{"id": "t", "token": token, "mode": "jwe"}],
        }
        report = verify_case(case)
        self.assertFalse(report["results"][0]["valid"])
        self.assertIn("mode", report["results"][0]["error"])


class SessionConfigTest(unittest.TestCase):
    def _base(self):
        return {
            "name": "cfg",
            "now": NOW,
            "keys": KEYS,
            "policy": base_policy(),
            "tokens": [{"id": "t", "token": compact(HEADER, jwt_claims()), "mode": "jwt"}],
        }

    def assert_config_error(self, case, needle):
        report = verify_case(case)
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])
        self.assertIn(needle, report["error"])

    def test_invalid_case_object(self):
        report = verify_case(["not", "a", "dict"], default_name="fallback")
        self.assertEqual(report["name"], "fallback")
        self.assertFalse(report["valid"])
        self.assertIn("object", report["error"])

    def test_missing_or_invalid_now(self):
        for now in ("missing", True, "1700000000", float("nan")):
            with self.subTest(now=now):
                case = self._base()
                if now == "missing":
                    del case["now"]
                else:
                    case["now"] = now
                report = verify_case(case)
                self.assertFalse(report["valid"])
                self.assertEqual(report["results"], [])
                self.assertTrue(report["error"])

    def test_invalid_keys(self):
        case = self._base()
        case["keys"] = []
        self.assert_config_error(case, "keys")

    def test_invalid_policy(self):
        case = self._base()
        case["policy"] = []
        self.assert_config_error(case, "policy")

    def test_invalid_allowed_algs(self):
        for algs in ([], "HS256", [""], [1], ["none"], ["RS256"]):
            with self.subTest(algs=algs):
                case = self._base()
                case["policy"] = base_policy(allowed_algs=algs)
                report = verify_case(case)
                self.assertFalse(report["valid"])
                self.assertTrue(report["error"])

    def test_alg_none_in_whitelist_is_config_error(self):
        token = compact({"alg": "none", "kid": KID}, jwt_claims()).rsplit(".", 1)[0] + "."
        case = {
            "now": NOW,
            "keys": KEYS,
            "policy": base_policy(allowed_algs=["HS256", "none"]),
            "tokens": [{"id": "t", "token": token, "mode": "jwt"}],
        }
        report = verify_case(case)
        self.assertFalse(report["valid"])
        self.assertIn("none", report["error"])

    def test_invalid_leeway_and_max_age(self):
        for overrides in (
            {"leeway": -1},
            {"leeway": True},
            {"leeway": "5"},
            {"max_age": -1},
            {"max_age": "5"},
        ):
            with self.subTest(overrides=overrides):
                case = self._base()
                case["policy"] = base_policy(**overrides)
                report = verify_case(case)
                self.assertFalse(report["valid"])
                self.assertTrue(report["error"])

    def test_invalid_flag_types(self):
        for overrides in (
            {"require_exp": "yes"},
            {"require_jti": 1},
            {"replay_protection": "on"},
            {"audiences": "svc"},
            {"supported_crit": "b64"},
        ):
            with self.subTest(overrides=overrides):
                case = self._base()
                case["policy"] = base_policy(**overrides)
                report = verify_case(case)
                self.assertFalse(report["valid"])
                self.assertTrue(report["error"])

    def test_tokens_must_be_array(self):
        case = self._base()
        case["tokens"] = {}
        self.assert_config_error(case, "tokens")

    def test_empty_tokens_not_valid(self):
        case = self._base()
        case["tokens"] = []
        report = verify_case(case)
        self.assertFalse(report["valid"])
        self.assertEqual(report["passed"], 0)
        self.assertEqual(report["failed"], 0)

    def test_name_defaults(self):
        case = self._base()
        del case["name"]
        report = verify_case(case)
        self.assertEqual(report["name"], "case")
        report = verify_case(case, default_name="stem")
        self.assertEqual(report["name"], "stem")

    def test_report_contract(self):
        report = verify_case(self._base())
        self.assertEqual(
            set(report), {"name", "valid", "passed", "failed", "error", "results"}
        )
        item = report["results"][0]
        self.assertEqual(
            set(item),
            {
                "id",
                "valid",
                "alg",
                "kid",
                "b64",
                "header",
                "claims",
                "payload_text",
                "error",
            },
        )


class CliTest(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "jwt_verify.py", *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_no_arguments_exits_2(self):
        proc = self._run()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Usage", proc.stderr)

    def test_fixtures_report(self):
        proc = self._run("fixtures/basic_session.json", "fixtures/audit_batch.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports], ["basic_session", "audit_batch"])
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(reports[0]["passed"], 2)
        self.assertFalse(reports[1]["valid"])
        self.assertEqual(reports[1]["passed"], 3)
        self.assertEqual(reports[1]["failed"], 7)

    def test_unreadable_file_reports_error(self):
        proc = self._run("fixtures/does_not_exist.json")
        self.assertEqual(proc.returncode, 0)
        reports = json.loads(proc.stdout)
        self.assertEqual(reports[0]["name"], "does_not_exist")
        self.assertFalse(reports[0]["valid"])
        self.assertIn("failed to read JSON", reports[0]["error"])


if __name__ == "__main__":
    unittest.main()
