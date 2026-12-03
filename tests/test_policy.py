"""Unit tests for the Fetch Standard CORS policy engine in ``corsgate``."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from corsgate import evaluate_case, evaluate_cors, is_cors_safelisted_request  # noqa: E402
from corsgate.origin import CorsError  # noqa: E402

ORIGIN = "https://app.example.com"
API_ORIGIN = "https://api.example.com"
TRUSTED = "https://trusted.example.com"
WEB = "https://web.example.com"


def ev(policy=None, method="GET", headers=None):
    return evaluate_cors(
        policy or {},
        {"method": method, "headers": headers if headers is not None else {}},
    )


def origin_request(origin=ORIGIN, method="GET", extra_headers=None):
    headers = {"Origin": origin}
    if extra_headers:
        headers.update(extra_headers)
    return {"method": method, "headers": headers}


class ClassificationTest(unittest.TestCase):
    def test_missing_origin_is_no_origin(self):
        r = ev({"allowed_origins": ["*"]}, headers={"X-Custom": "1"})
        self.assertEqual(r["kind"], "no_origin")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertIsNone(r["origin"])
        self.assertEqual(r["headers"], {})
        self.assertEqual(r["vary"], [])

    def test_invalid_origin_string(self):
        r = ev({"allowed_origins": ["*"]}, headers={"Origin": "https://bad.example.com/"})
        self.assertEqual(r["kind"], "invalid_origin")
        self.assertFalse(r["allowed"])
        self.assertEqual(r["status"], 403)
        self.assertEqual(r["reason"], "invalid_origin")
        self.assertEqual(r["headers"], {})

    def test_multivalued_origin_is_invalid(self):
        r = ev(
            {"allowed_origins": ["*"]},
            headers={"Origin": ["https://a.example.com", "https://b.example.com"]},
        )
        self.assertEqual(r["kind"], "invalid_origin")
        self.assertEqual(r["reason"], "invalid_origin")

    def test_same_origin_fast_path(self):
        r = ev(
            {"target_origin": API_ORIGIN, "allowed_origins": ["*"]},
            method="GET",
            headers={"Origin": "HTTPS://API.Example.COM:443"},
        )
        self.assertEqual(r["kind"], "same_origin")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["origin"], API_ORIGIN)
        self.assertEqual(r["headers"], {})
        self.assertEqual(r["vary"], [])

    def test_options_without_acrm_is_actual_not_preflight(self):
        r = ev(
            {"allowed_origins": [WEB]},
            method="OPTIONS",
            headers={"Origin": WEB},
        )
        self.assertEqual(r["kind"], "cors_actual")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], WEB)
        self.assertNotIn("Access-Control-Allow-Methods", r["headers"])
        self.assertEqual(r["vary"], ["Origin"])

    def test_options_with_empty_acrm_is_actual(self):
        r = ev(
            {"allowed_origins": ["*"]},
            method="OPTIONS",
            headers={"Origin": WEB, "Access-Control-Request-Method": ""},
        )
        self.assertEqual(r["kind"], "cors_actual")

    def test_safelisted_post_text_plain_with_params(self):
        self.assertTrue(
            is_cors_safelisted_request(
                "POST", {"Content-Type": "text/plain; charset=utf-8"}
            )
        )
        r = ev(
            {"allowed_origins": ["*"]},
            method="POST",
            headers={"Origin": WEB, "Content-Type": "text/plain; charset=utf-8"},
        )
        self.assertEqual(r["kind"], "cors_simple")

    def test_safelisted_media_types(self):
        for ct in (
            "application/x-www-form-urlencoded",
            "multipart/form-data; boundary=abc",
            "TEXT/PLAIN",
            "text/plain ; charset=us-ascii",
        ):
            with self.subTest(ct=ct):
                self.assertTrue(is_cors_safelisted_request("POST", {"Content-Type": ct}))

    def test_json_content_type_is_not_simple(self):
        self.assertFalse(
            is_cors_safelisted_request(
                "POST", {"Content-Type": "application/json; charset=utf-8"}
            )
        )
        r = ev(
            {"allowed_origins": ["*"]},
            method="POST",
            headers={"Origin": WEB, "Content-Type": "application/json"},
        )
        self.assertEqual(r["kind"], "cors_actual")
        self.assertTrue(r["allowed"])  # wildcard still authorizes the actual request

    def test_unknown_header_makes_request_non_simple(self):
        self.assertFalse(is_cors_safelisted_request("GET", {"X-Custom": "1"}))
        r = ev(
            {"allowed_origins": ["*"]},
            headers={"Origin": WEB, "X-Custom": "1"},
        )
        self.assertEqual(r["kind"], "cors_actual")

    def test_language_header_character_restriction(self):
        self.assertTrue(
            is_cors_safelisted_request("GET", {"Accept-Language": "en-US, fr;q=0.9"})
        )
        self.assertFalse(
            is_cors_safelisted_request("GET", {"Accept-Language": "en@US"})
        )

    def test_header_value_byte_limit(self):
        self.assertTrue(
            is_cors_safelisted_request("GET", {"Accept": "a" * 128})
        )
        self.assertFalse(
            is_cors_safelisted_request("GET", {"Accept": "a" * 129})
        )

    def test_header_value_control_chars(self):
        self.assertFalse(
            is_cors_safelisted_request("GET", {"Accept": "bad\nvalue"})
        )
        self.assertFalse(
            is_cors_safelisted_request("GET", {"Accept": "bad\x7fvalue"})
        )
        # Horizontal tab is allowed.
        self.assertTrue(
            is_cors_safelisted_request("GET", {"Accept": "a\tb"})
        )

    def test_lowercase_method_is_not_exact_safe_method(self):
        # Methods are case-sensitive tokens; "post" is not the safelisted POST.
        self.assertFalse(is_cors_safelisted_request("post", {}))


class OriginAuthorizationTest(unittest.TestCase):
    def test_non_credentials_concrete_reflects_origin(self):
        r = ev({"allowed_origins": [ORIGIN]}, headers={"Origin": ORIGIN})
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 200)
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], ORIGIN)
        self.assertNotIn("Access-Control-Allow-Credentials", r["headers"])
        self.assertEqual(r["vary"], ["Origin"])

    def test_non_credentials_wildcard_emits_star(self):
        r = ev({"allowed_origins": ["*"]}, headers={"Origin": WEB})
        self.assertTrue(r["allowed"])
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], "*")
        self.assertEqual(r["vary"], [])
        self.assertNotIn("Vary", r["headers"])

    def test_non_credentials_denied(self):
        r = ev({"allowed_origins": [ORIGIN]}, headers={"Origin": WEB})
        self.assertFalse(r["allowed"])
        self.assertEqual(r["status"], 403)
        self.assertEqual(r["reason"], "origin_not_allowed")
        self.assertEqual(r["headers"], {"Vary": "Origin"})
        self.assertEqual(r["vary"], ["Origin"])

    def test_allowed_origin_entries_normalized(self):
        r = ev(
            {"allowed_origins": ["https://TRUSTED.example.com:443"]},
            headers={"Origin": "https://trusted.example.com"},
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], TRUSTED)

    def test_credentials_concrete_reflects_and_sets_credentials(self):
        r = ev(
            {"allowed_origins": [ORIGIN], "allow_credentials": True},
            headers={"Origin": ORIGIN},
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], ORIGIN)
        self.assertEqual(r["headers"]["Access-Control-Allow-Credentials"], "true")
        self.assertEqual(r["vary"], ["Origin"])

    def test_credentials_wildcard_only_never_emits_star(self):
        r = ev(
            {"allowed_origins": ["*"], "allow_credentials": True},
            headers={"Origin": WEB},
        )
        self.assertFalse(r["allowed"])
        self.assertEqual(r["status"], 403)
        self.assertEqual(r["reason"], "credentials_wildcard_forbidden")
        self.assertNotIn("Access-Control-Allow-Origin", r["headers"])
        self.assertNotIn("Access-Control-Allow-Credentials", r["headers"])

    def test_credentials_mixed_wildcard_and_trusted_hit_reflects_trusted(self):
        r = ev(
            {
                "allowed_origins": ["*", "https://TRUSTED.example.com:443"],
                "allow_credentials": True,
            },
            headers={"Origin": TRUSTED},
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], TRUSTED)
        self.assertNotEqual(r["headers"]["Access-Control-Allow-Origin"], "*")
        self.assertEqual(r["headers"]["Access-Control-Allow-Credentials"], "true")

    def test_credentials_mixed_wildcard_and_trusted_miss_rejected(self):
        r = ev(
            {
                "allowed_origins": ["*", TRUSTED],
                "allow_credentials": True,
            },
            headers={"Origin": "https://untrusted.example.com"},
        )
        self.assertFalse(r["allowed"])
        self.assertEqual(r["reason"], "credentials_wildcard_forbidden")

    def test_credentials_null_origin_always_forbidden(self):
        for origins in (["null"], ["null", "*"], ["*", TRUSTED]):
            with self.subTest(origins=origins):
                r = ev(
                    {"allowed_origins": origins, "allow_credentials": True},
                    headers={"Origin": "null"},
                )
                self.assertFalse(r["allowed"])
                self.assertEqual(r["status"], 403)
                self.assertEqual(r["reason"], "credentials_null_origin_forbidden")
                self.assertNotIn("Access-Control-Allow-Origin", r["headers"])

    def test_non_credentials_null_listed_reflects_null(self):
        r = ev(
            {"allowed_origins": ["null"]},
            headers={"Origin": "null"},
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], "null")

    def test_credentials_concrete_only_unknown_origin(self):
        r = ev(
            {"allowed_origins": [ORIGIN], "allow_credentials": True},
            headers={"Origin": WEB},
        )
        self.assertEqual(r["reason"], "origin_not_allowed")

    def test_mixed_policy_wildcard_hit_still_adds_origin_vary(self):
        r = ev(
            {"allowed_origins": ["*", ORIGIN]},
            headers={"Origin": WEB},
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], "*")
        self.assertEqual(r["vary"], ["Origin"])


class ExposeHeadersTest(unittest.TestCase):
    def test_expose_wildcard_without_credentials(self):
        r = ev(
            {"allowed_origins": ["*"], "exposed_headers": ["*"]},
            headers={"Origin": WEB},
        )
        self.assertEqual(r["headers"]["Access-Control-Expose-Headers"], "*")

    def test_expose_wildcard_suppressed_with_credentials(self):
        r = ev(
            {"allowed_origins": [WEB], "allow_credentials": True,
             "exposed_headers": ["*"]},
            headers={"Origin": WEB},
        )
        self.assertNotIn("Access-Control-Expose-Headers", r["headers"])

    def test_expose_wildcard_stripped_alongside_concrete_with_credentials(self):
        r = ev(
            {"allowed_origins": [TRUSTED], "allow_credentials": True,
             "exposed_headers": ["*", "X-Trace-Id"]},
            headers={"Origin": TRUSTED},
        )
        self.assertEqual(
            r["headers"]["Access-Control-Expose-Headers"], "x-trace-id"
        )

    def test_expose_deduped_lowercased_sorted(self):
        r = ev(
            {"allowed_origins": [ORIGIN],
             "exposed_headers": ["X-Zeta", "x-alpha", "X-Alpha", "Content-Type"]},
            headers={"Origin": ORIGIN},
        )
        self.assertEqual(
            r["headers"]["Access-Control-Expose-Headers"],
            "content-type, x-alpha, x-zeta",
        )

    def test_no_expose_header_when_empty(self):
        r = ev({"allowed_origins": [ORIGIN]}, headers={"Origin": ORIGIN})
        self.assertNotIn("Access-Control-Expose-Headers", r["headers"])


class PreflightTest(unittest.TestCase):
    def preflight(self, policy, acrm="PUT", acrh=None, origin=ORIGIN, method="OPTIONS"):
        headers = {"Origin": origin, "Access-Control-Request-Method": acrm}
        if acrh is not None:
            headers["Access-Control-Request-Headers"] = acrh
        return ev(policy, method=method, headers=headers)

    def test_basic_preflight_success(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN],
             "allowed_methods": ["GET", "POST", "PUT"],
             "allowed_headers": ["X-Token"],
             "max_age": 600},
            acrm="PUT", acrh="X-Token",
        )
        self.assertEqual(r["kind"], "cors_preflight")
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 204)
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], ORIGIN)
        self.assertEqual(r["headers"]["Access-Control-Allow-Methods"], "GET, POST, PUT")
        self.assertEqual(r["headers"]["Access-Control-Allow-Headers"], "x-token")
        self.assertEqual(r["headers"]["Access-Control-Max-Age"], "600")
        self.assertEqual(
            r["vary"],
            ["Origin", "Access-Control-Request-Method", "Access-Control-Request-Headers"],
        )

    def test_default_methods_cover_safelisted(self):
        r = self.preflight({"allowed_origins": [ORIGIN]}, acrm="GET")
        self.assertTrue(r["allowed"])
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Methods"], "GET, HEAD, POST"
        )

    def test_safelisted_method_allowed_even_if_not_configured_and_advertised(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN], "allowed_methods": ["PUT"]},
            acrm="GET",
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Methods"], "GET, PUT"
        )

    def test_method_not_allowed(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN], "allowed_methods": ["PATCH"]},
            acrm="DELETE",
        )
        self.assertFalse(r["allowed"])
        self.assertEqual(r["status"], 403)
        self.assertEqual(r["reason"], "method_not_allowed")
        # Concrete allowlist is non-empty, so Origin joins the Vary set even
        # on the arbitration failure; the preflight discriminators are always
        # present for a cors_preflight result.
        self.assertEqual(
            r["vary"],
            ["Origin", "Access-Control-Request-Method", "Access-Control-Request-Headers"],
        )

    def test_method_matching_is_case_sensitive(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN], "allowed_methods": ["patch"]},
            acrm="PATCH",
        )
        self.assertEqual(r["reason"], "method_not_allowed")

    def test_invalid_request_method_token(self):
        r = self.preflight({"allowed_origins": [ORIGIN]}, acrm="DELETE GET")
        self.assertEqual(r["reason"], "invalid_request_method")
        r2 = self.preflight({"allowed_origins": [ORIGIN]}, acrm="bad method")
        self.assertEqual(r2["reason"], "invalid_request_method")

    def test_request_method_list_is_invalid(self):
        r = ev(
            {"allowed_origins": [ORIGIN]},
            method="OPTIONS",
            headers={"Origin": ORIGIN, "Access-Control-Request-Method": ["DELETE"]},
        )
        self.assertEqual(r["kind"], "cors_preflight")
        self.assertEqual(r["reason"], "invalid_request_method")

    def test_wildcard_methods_without_credentials(self):
        r = self.preflight(
            {"allowed_origins": ["*"], "allowed_methods": ["*"]},
            acrm="DELETE",
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], "*")
        self.assertEqual(r["headers"]["Access-Control-Allow-Methods"], "*")

    def test_wildcard_methods_with_credentials_does_not_grant(self):
        r = self.preflight(
            {"allowed_origins": [WEB], "allow_credentials": True,
             "allowed_methods": ["*"]},
            acrm="DELETE", origin=WEB,
        )
        self.assertEqual(r["reason"], "method_not_allowed")

    def test_request_headers_case_insensitive_subset(self):
        r = self.preflight(
            {"allowed_origins": [WEB],
             "allowed_methods": ["PATCH"],
             "allowed_headers": ["X-Api-Key", "Content-Type"]},
            acrm="PATCH", acrh="x-api-key, CONTENT-TYPE", origin=WEB,
        )
        self.assertTrue(r["allowed"], r.get("reason"))
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Headers"], "content-type, x-api-key"
        )

    def test_request_headers_invalid_token(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN], "allowed_headers": ["X-Token"]},
            acrm="GET", acrh="X-Token, Bad Header",
        )
        self.assertEqual(r["reason"], "invalid_request_headers")

    def test_request_headers_empty_segment(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN], "allowed_headers": ["X-Token"]},
            acrm="GET", acrh="X-Token,,X-Other",
        )
        self.assertEqual(r["reason"], "invalid_request_headers")

    def test_request_headers_empty_value(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN]}, acrm="GET", acrh=""
        )
        self.assertEqual(r["reason"], "invalid_request_headers")

    def test_unknown_header_rejected(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN], "allowed_headers": ["X-Token"]},
            acrm="GET", acrh="X-Token, X-Evil",
        )
        self.assertEqual(r["reason"], "header_not_allowed")

    def test_authorization_not_covered_by_header_wildcard(self):
        r = self.preflight(
            {"allowed_origins": ["*"], "allowed_methods": ["*"],
             "allowed_headers": ["*"]},
            acrm="DELETE", acrh="X-Custom, Authorization",
            origin=WEB,
        )
        self.assertFalse(r["allowed"])
        self.assertEqual(r["status"], 403)
        self.assertEqual(r["reason"], "header_not_allowed")

    def test_authorization_explicitly_listed_with_wildcard_headers(self):
        r = self.preflight(
            {"allowed_origins": ["*"], "allowed_methods": ["*"],
             "allowed_headers": ["*", "Authorization"]},
            acrm="DELETE", acrh="X-Custom, Authorization", origin=WEB,
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Headers"], "*, authorization"
        )

    def test_authorization_explicitly_listed_without_wildcard(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN],
             "allowed_headers": ["Authorization", "X-Token"]},
            acrm="GET", acrh="Authorization, X-Token",
        )
        self.assertTrue(r["allowed"], r.get("reason"))
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Headers"],
            "authorization, x-token",
        )

    def test_content_type_not_auto_safelisted_in_preflight(self):
        # Simple requests may send text/plain CT without config, but a
        # preflight naming Content-Type still needs it in allowed_headers.
        r = self.preflight(
            {"allowed_origins": [ORIGIN]},
            acrm="POST", acrh="content-type",
        )
        self.assertEqual(r["reason"], "header_not_allowed")

    def test_accept_is_preflight_safelisted(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN]},
            acrm="GET", acrh="Accept, Accept-Language",
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(
            r["headers"]["Access-Control-Allow-Headers"],
            "accept, accept-language",
        )

    def test_header_wildcard_with_credentials_does_not_cover(self):
        r = self.preflight(
            {"allowed_origins": [WEB], "allow_credentials": True,
             "allowed_headers": ["*"]},
            acrm="GET", acrh="X-Custom", origin=WEB,
        )
        self.assertEqual(r["reason"], "header_not_allowed")

    def test_credentials_preflight_success(self):
        r = self.preflight(
            {"allowed_origins": [WEB], "allow_credentials": True,
             "allowed_methods": ["PATCH"], "allowed_headers": ["X-Api-Key"],
             "max_age": 30},
            acrm="PATCH", acrh="X-Api-Key", origin=WEB,
        )
        self.assertTrue(r["allowed"])
        self.assertEqual(r["status"], 204)
        self.assertEqual(r["headers"]["Access-Control-Allow-Origin"], WEB)
        self.assertEqual(r["headers"]["Access-Control-Allow-Credentials"], "true")
        self.assertEqual(r["headers"]["Access-Control-Max-Age"], "30")

    def test_max_age_clamped_to_cap(self):
        r = self.preflight(
            {"allowed_origins": [WEB], "max_age": 99999, "max_age_cap": 7200},
            acrm="GET", origin=WEB,
        )
        self.assertEqual(r["headers"]["Access-Control-Max-Age"], "7200")

    def test_max_age_below_cap_unchanged(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN], "max_age": 60}, acrm="GET"
        )
        self.assertEqual(r["headers"]["Access-Control-Max-Age"], "60")

    def test_max_age_omitted_when_none(self):
        r = self.preflight({"allowed_origins": [ORIGIN]}, acrm="GET")
        self.assertNotIn("Access-Control-Max-Age", r["headers"])

    def test_origin_authorization_checked_before_preflight_arbitration(self):
        r = self.preflight(
            {"allowed_origins": ["*"], "allow_credentials": True,
             "allowed_methods": ["*"]},
            acrm="DELETE", acrh="X-Y", origin=WEB,
        )
        self.assertEqual(r["reason"], "credentials_wildcard_forbidden")

    def test_existing_vary_merged_deduped_ordered(self):
        r = self.preflight(
            {"allowed_origins": [WEB],
             "allowed_methods": ["PATCH"],
             "allowed_headers": ["X-Api-Key", "Content-Type"],
             "max_age": 99999, "max_age_cap": 7200,
             "existing_vary": "accept-encoding, Origin"},
            acrm="PATCH", acrh="x-api-key, CONTENT-TYPE", origin=WEB,
        )
        self.assertEqual(
            r["vary"],
            [
                "Origin",
                "Access-Control-Request-Method",
                "Access-Control-Request-Headers",
                "Accept-Encoding",
            ],
        )
        self.assertEqual(
            r["headers"]["Vary"],
            "Origin, Access-Control-Request-Method, "
            "Access-Control-Request-Headers, Accept-Encoding",
        )

    def test_existing_vary_list_input(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN], "existing_vary": ["Accept-Encoding", "x-foo"]},
            acrm="GET",
        )
        self.assertEqual(
            r["vary"],
            ["Origin", "Access-Control-Request-Method",
             "Access-Control-Request-Headers", "Accept-Encoding", "X-Foo"],
        )

    def test_existing_vary_wildcard_collapses(self):
        r = self.preflight(
            {"allowed_origins": [ORIGIN], "existing_vary": ["*", "Accept-Encoding"]},
            acrm="GET",
        )
        self.assertEqual(r["vary"], ["*"])
        self.assertEqual(r["headers"]["Vary"], "*")

    def test_acrh_list_value_supported(self):
        r = ev(
            {"allowed_origins": [ORIGIN], "allowed_headers": ["X-Token"]},
            method="OPTIONS",
            headers={"Origin": ORIGIN, "Access-Control-Request-Method": "GET",
                     "Access-Control-Request-Headers": ["X-Token", "X-Other"]},
        )
        self.assertEqual(r["reason"], "header_not_allowed")
        r2 = ev(
            {"allowed_origins": [ORIGIN], "allowed_headers": ["X-Token", "X-Other"]},
            method="OPTIONS",
            headers={"Origin": ORIGIN, "Access-Control-Request-Method": "GET",
                     "Access-Control-Request-Headers": ["X-Token", "X-Other"]},
        )
        self.assertTrue(r2["allowed"])


class SchemaValidationTest(unittest.TestCase):
    def report(self, case):
        return evaluate_case(case, default_name="t")

    def test_valid_minimal_case(self):
        rep = self.report({"operations": []})
        self.assertTrue(rep["valid"], rep["error"])
        self.assertEqual(rep["results"], [])
        self.assertEqual(rep["name"], "t")

    def test_case_must_have_operations_list(self):
        rep = self.report({})
        self.assertFalse(rep["valid"])
        self.assertIn("operations", rep["error"])
        self.assertEqual(rep["results"], [])

    def test_unsupported_op(self):
        rep = self.report({"operations": [{"op": "frobnicate"}]})
        self.assertFalse(rep["valid"])
        self.assertIn("unsupported", rep["error"])

    def test_parse_origin_requires_string(self):
        rep = self.report({"operations": [{"op": "parse_origin", "origin": 7}]})
        self.assertFalse(rep["valid"])

    def test_parse_origin_bad_target(self):
        rep = self.report(
            {"operations": [
                {"op": "parse_origin", "origin": ORIGIN, "target_origin": "bad/"}
            ]}
        )
        self.assertFalse(rep["valid"])
        self.assertIn("target_origin", rep["error"])

    def test_evaluate_requires_dicts(self):
        rep = self.report({"operations": [{"op": "evaluate", "policy": {}, "request": []}]})
        self.assertFalse(rep["valid"])
        rep2 = self.report({"operations": [{"op": "evaluate", "policy": [], "request": {}}]})
        self.assertFalse(rep2["valid"])

    def test_request_method_must_be_token(self):
        rep = self.report(
            {"operations": [{"op": "evaluate",
                              "policy": {},
                              "request": {"method": "GET BAD", "headers": {}}}]}
        )
        self.assertFalse(rep["valid"])

    def test_headers_must_be_dict(self):
        rep = self.report(
            {"operations": [{"op": "evaluate", "policy": {},
                             "request": {"method": "GET", "headers": []}}]}
        )
        self.assertFalse(rep["valid"])

    def test_header_value_type(self):
        rep = self.report(
            {"operations": [{"op": "evaluate", "policy": {},
                             "request": {"method": "GET",
                                         "headers": {"X": [1, 2]}}}]}
        )
        self.assertFalse(rep["valid"])

    def test_duplicate_header_names_different_case(self):
        rep = self.report(
            {"operations": [{"op": "evaluate", "policy": {},
                             "request": {"method": "GET",
                                         "headers": {"Origin": ORIGIN,
                                                     "origin": ORIGIN}}}]}
        )
        self.assertFalse(rep["valid"])
        self.assertIn("duplicate", rep["error"])

    def test_bad_allowed_origin_entry(self):
        rep = self.report(
            {"operations": [{"op": "evaluate",
                             "policy": {"allowed_origins": ["https://bad.com/"]},
                             "request": {"method": "GET", "headers": {"Origin": ORIGIN}}}]}
        )
        self.assertFalse(rep["valid"])

    def test_target_origin_must_be_non_null_valid(self):
        rep = self.report(
            {"operations": [{"op": "evaluate",
                             "policy": {"target_origin": "null"},
                             "request": {"method": "GET", "headers": {}}}]}
        )
        self.assertFalse(rep["valid"])

    def test_max_age_negative(self):
        with self.assertRaises(CorsError):
            evaluate_cors({"max_age": -1}, {"method": "GET", "headers": {}})

    def test_max_age_bool_rejected(self):
        with self.assertRaises(CorsError):
            evaluate_cors({"max_age": True}, {"method": "GET", "headers": {}})

    def test_max_age_float_rejected(self):
        with self.assertRaises(CorsError):
            evaluate_cors({"max_age": 1.5}, {"method": "GET", "headers": {}})

    def test_max_age_cap_must_be_positive_int(self):
        with self.assertRaises(CorsError):
            evaluate_cors({"max_age_cap": 0}, {"method": "GET", "headers": {}})
        with self.assertRaises(CorsError):
            evaluate_cors({"max_age_cap": False}, {"method": "GET", "headers": {}})

    def test_allowed_methods_entry_must_be_token_or_star(self):
        with self.assertRaises(CorsError):
            evaluate_cors(
                {"allowed_methods": ["GET BAD"]},
                {"method": "OPTIONS", "headers": {}},
            )

    def test_existing_vary_bad_type(self):
        with self.assertRaises(CorsError):
            evaluate_cors(
                {"existing_vary": 123},
                {"method": "GET", "headers": {}},
            )

    def test_case_name_defaults_to_default(self):
        rep = evaluate_case({"operations": []}, default_name="fixture-stem")
        self.assertEqual(rep["name"], "fixture-stem")
        rep2 = evaluate_case({"name": 42, "operations": []}, default_name="stem")
        self.assertEqual(rep2["name"], "stem")


if __name__ == "__main__":
    unittest.main()
