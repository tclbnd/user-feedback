import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from oauth1a import evaluate_case, percent_encode  # noqa: E402
from oauth1a.signing import Reject, base_string, normalize, signature, signing_key, verify  # noqa: E402

FIXTURES = ROOT / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def fixture_case(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class BasicOAuthTest(unittest.TestCase):
    def test_rfc5849_photos_example(self):
        res = load("basic_oauth1a.json")["results"]
        self.assertEqual(res[1]["signature"], "MdpQcU8iPSUjWoN/UDMsK2sui9I=")
        self.assertEqual(res[0]["base_uri"], "http://photos.example.net/photos")
        self.assertTrue(res[2]["ok"])
        self.assertEqual(res[3]["error_code"], "NONCE_REUSED")

    def test_percent_encode_unreserved(self):
        self.assertEqual(percent_encode("Ab-._~ !*"), "Ab-._~%20%21%2A")
        self.assertEqual(percent_encode("é"), "%C3%A9")


class StrictFixtureRfc5849Test(unittest.TestCase):
    """Cross-check against fixtures/strict_oauth1a.json, which exercises the
    RFC 5849 normalization/URI rules and the retry (nonce) judgement."""

    @classmethod
    def setUpClass(cls):
        cls.report = evaluate_case(fixture_case("strict_oauth1a.json"))
        cls.results = cls.report["results"]

    def test_fixture_report_is_schema_valid(self):
        self.assertTrue(self.report["valid"])
        self.assertIsNone(self.report["error"])
        self.assertEqual(len(self.results), 6)

    def test_op1_normalization_sorts_encoded_pairs_like_rfc_5849(self):
        # RFC 5849 §3.4.1.3 / the canonical example.com vector: the encoded
        # name "c%40" (byte 0x25 after 'c') sorts BEFORE "c2" (byte 0x32).
        # Sorting decoded tuples would emit "c2=&c%40=" and mismatch every
        # RFC-conformant client.
        r = self.results[0]
        self.assertTrue(r["ok"])
        self.assertEqual(r["base_uri"], "http://example.com/request")
        self.assertEqual(
            r["normalized_params"],
            "a2=r%20b&a3=2%2Bq&a3=a&b5=%3D%253D&c%40=&c2="
            "&oauth_consumer_key=9djdj82h48djs9d2&oauth_nonce=7d8f3e4a"
            "&oauth_signature_method=HMAC-SHA1&oauth_timestamp=137131201"
            "&oauth_token=kkk9d7dh3k39sjv7",
        )
        self.assertEqual(
            r["base_string"],
            "POST&http%3A%2F%2Fexample.com%2Frequest&"
            "a2%3Dr%2520b%26a3%3D2%252Bq%26a3%3Da%26b5%3D%253D%25253D%26"
            "c%2540%3D%26c2%3D%26"
            "oauth_consumer_key%3D9djdj82h48djs9d2%26oauth_nonce%3D7d8f3e4a%26"
            "oauth_signature_method%3DHMAC-SHA1%26oauth_timestamp%3D137131201%26"
            "oauth_token%3Dkkk9d7dh3k39sjv7",
        )
        self.assertLess(r["normalized_params"].index("c%40="),
                         r["normalized_params"].index("c2="))

    def test_op2_base_uri_lowercases_host_and_strips_default_https_port(self):
        # RFC 5849 §3.4.1.2: Api.Example.COM:443 over https normalizes to
        # https://api.example.com/v1/Items (default port omitted).
        r = self.results[1]
        self.assertTrue(r["ok"])
        self.assertEqual(r["base_uri"], "https://api.example.com/v1/Items")
        self.assertNotIn("%3A443", r["base_string"])
        self.assertNotIn(":443", r["base_uri"])
        self.assertTrue(r["base_string"].startswith(
            "POST&https%3A%2F%2Fapi.example.com%2Fv1%2FItems&"))

    def test_op2_realm_in_query_is_signed_header_realm_is_excluded(self):
        # The query carries realm=eu while the Authorization header has no
        # realm: the query parameter is a normal signed parameter.  Only the
        # Authorization-header "realm" is excluded (RFC 5849 §3.5.1).
        r = self.results[1]
        self.assertIn("realm=eu", r["normalized_params"])
        self.assertEqual(
            r["normalized_params"],
            "oauth_consumer_key=key&oauth_nonce=n1&"
            "oauth_signature_method=HMAC-SHA1&oauth_timestamp=1700000000&"
            "q=a%2Fb&realm=eu",
        )
        # The classic photos vector carries realm="Photos" in the header and
        # its accepted signature proves header realm is not in the base string.
        basic_norm = load("basic_oauth1a.json")["results"][0]["normalized_params"]
        self.assertNotIn("realm", basic_norm)

    def test_op3_signature_matches_rfc_key_with_empty_token_secret(self):
        # token_secret is null: RFC 5849 §3.4.2 still builds the key as
        # consumer_secret + "&" + "" -> "sec&" (trailing ampersand).
        r = self.results[2]
        self.assertTrue(r["ok"])
        self.assertEqual(r["signature"], "0lCRj8ljSyavcrhKSq6WWfO8SZo=")
        self.assertEqual(signing_key("sec", None), "sec&")
        self.assertEqual(signing_key("sec", ""), "sec&")
        self.assertEqual(signing_key("a b", "t"), "a%20b&t")

    def test_strict_verify_sequence_reproduces_retry_judgement(self):
        # op4: garbage signature -> SIGNATURE_MISMATCH and the nonce must not
        # be consumed.  op5: the partner's correctly signed retry (the
        # oauth_version="1.0" vector, signature 1IAE9... ) must pass; the
        # old implementation registered the nonce before checking the
        # signature and wrongly returned NONCE_REUSED here.  op6: same
        # timestamp 301s away from `now` -> TIMESTAMP_EXPIRED.
        self.assertEqual(self.results[3]["error_code"], "SIGNATURE_MISMATCH")
        self.assertFalse(self.results[3]["ok"])
        good = self.results[4]
        self.assertTrue(good["ok"], good)
        self.assertEqual(good["consumer_key"], "dpf43f3p2l4k3l03")
        self.assertEqual(good["token"], "nnch734d00sl2jdk")
        self.assertEqual(self.results[5]["error_code"], "TIMESTAMP_EXPIRED")


PHOTO_CREDS = {
    "consumer_key": "dpf43f3p2l4k3l03",
    "consumer_secret": "kd94hf93k423kf44",
    "token": "nnch734d00sl2jdk",
    "token_secret": "pfkkdhi9sl3r4s00",
}
PHOTO_TS = "137131202"
PHOTO_NONCE = "chapoH"
PHOTO_GOOD_SIG = "1IAE9RzK+DqSqVTdQ/0zWANXVzs="  # HMAC over the request incl. oauth_version=1.0


def photos_request(sig, timestamp=PHOTO_TS, nonce=PHOTO_NONCE, version="1.0"):
    params = [
        ("realm", "Photos"),
        ("oauth_consumer_key", PHOTO_CREDS["consumer_key"]),
        ("oauth_token", PHOTO_CREDS["token"]),
        ("oauth_signature_method", "HMAC-SHA1"),
        ("oauth_timestamp", timestamp),
        ("oauth_nonce", nonce),
    ]
    if version is not None:
        params.append(("oauth_version", version))
    params.append(("oauth_signature", sig))
    header = "OAuth " + ", ".join(f'{name}="{value}"' for name, value in params)
    return {
        "method": "GET",
        "url": "http://photos.example.net/photos?file=vacation.jpg&size=original",
        "headers": [["Authorization", header]],
        "content_type": None,
        "body": "",
    }


class NonceLifecycleTest(unittest.TestCase):
    def test_failed_signature_does_not_consume_nonce_for_retry(self):
        seen = set()
        with self.assertRaises(Reject) as ctx:
            verify(photos_request("AAAA"), PHOTO_CREDS, 137131202, seen)
        self.assertEqual(ctx.exception.code, "SIGNATURE_MISMATCH")
        self.assertEqual(seen, set(), "failed verification must not register the nonce")

        out = verify(photos_request(PHOTO_GOOD_SIG), PHOTO_CREDS, 137131202, seen)
        self.assertEqual(out["token"], "nnch734d00sl2jdk")
        self.assertEqual(len(seen), 1)

        with self.assertRaises(Reject) as ctx2:
            verify(photos_request(PHOTO_GOOD_SIG), PHOTO_CREDS, 137131202, seen)
        self.assertEqual(ctx2.exception.code, "NONCE_REUSED")

    def test_signature_check_precedes_nonce_replay(self):
        # README check order: ... timestamp window, signature, nonce.  A bad
        # signature on a reused nonce must report SIGNATURE_MISMATCH.
        seen = set()
        verify(photos_request(PHOTO_GOOD_SIG), PHOTO_CREDS, 137131202, seen)
        with self.assertRaises(Reject) as ctx:
            verify(photos_request("AAAA"), PHOTO_CREDS, 137131202, seen)
        self.assertEqual(ctx.exception.code, "SIGNATURE_MISMATCH")

    def test_replay_record_is_shared_per_input_file(self):
        case = fixture_case("strict_oauth1a.json")
        first = evaluate_case(copy.deepcopy(case))
        self.assertTrue(first["results"][4]["ok"])
        # A second independent evaluation gets a fresh replay record.
        second = evaluate_case(copy.deepcopy(case))
        self.assertTrue(second["results"][4]["ok"])


class TimestampWindowTest(unittest.TestCase):
    def _signed_op(self, delta_seconds, nonce):
        timestamp = 137131202
        req = photos_request("placeholder", timestamp=timestamp, nonce=nonce)
        text, _norm, _uri, _params = base_string(req)
        req["headers"][0][1] = req["headers"][0][1].replace(
            'oauth_signature="placeholder"',
            f'oauth_signature="{signature("HMAC-SHA1", text, PHOTO_CREDS["consumer_secret"], PHOTO_CREDS["token_secret"])}"',
        )
        return {
            "op": "verify", "request": req, "credentials": PHOTO_CREDS,
            "now": timestamp + delta_seconds,
        }

    def test_window_boundary_is_300_seconds_inclusive(self):
        ok = evaluate_case({"name": "window-ok", "operations": [self._signed_op(300, "edge-ok")]})
        self.assertTrue(ok["results"][0]["ok"], ok["results"][0])

    def test_301_seconds_is_expired_in_both_directions(self):
        for delta in (301, -301):
            report = evaluate_case({"name": "window-exp", "operations": [self._signed_op(delta, f"edge-{delta}")]})
            self.assertEqual(report["results"][0]["error_code"], "TIMESTAMP_EXPIRED")

    def test_non_numeric_timestamp_is_bad_timestamp(self):
        op = {
            "op": "verify",
            "request": photos_request("x", timestamp="not-a-number"),
            "credentials": PHOTO_CREDS,
            "now": 137131202,
        }
        report = evaluate_case({"name": "bad-ts", "operations": [op]})
        self.assertEqual(report["results"][0]["error_code"], "BAD_TIMESTAMP")


class RfcUriAndRealmUnitTest(unittest.TestCase):
    def test_base_uri_default_ports_and_case(self):
        from oauth1a.signing import base_uri

        self.assertEqual(base_uri("http://Example.COM:80/a/b"), "http://example.com/a/b")
        self.assertEqual(base_uri("https://Example.COM:443/a/b"), "https://example.com/a/b")
        self.assertEqual(base_uri("http://example.com:8080/"), "http://example.com:8080/")
        self.assertEqual(base_uri("https://example.com:8443/x"), "https://example.com:8443/x")
        self.assertEqual(base_uri("http://example.com"), "http://example.com/")

    def test_normalize_sorts_encoded_pairs_bytewise(self):
        self.assertEqual(normalize([("c@", ""), ("c2", ""), ("a", "1")]),
                         "a=1&c%40=&c2=")
        # Duplicate names keep both values, ordered by encoded value.
        self.assertEqual(normalize([("a3", "a"), ("a3", "2+q")]),
                         "a3=2%2Bq&a3=a")

    def test_realm_excluded_only_from_authorization_header(self):
        from oauth1a.signing import collect

        req = {
            "method": "GET",
            "url": "http://example.com/p?realm=query-realm&x=1",
            "headers": [["Authorization", 'OAuth realm="header-realm", oauth_consumer_key="k"']],
            "content_type": None,
            "body": "",
        }
        norm = normalize(collect(req))
        self.assertIn("realm=query-realm", norm)
        self.assertNotIn("header-realm", norm)


class ErrorCodeContractTest(unittest.TestCase):
    CREDS = {"consumer_key": "k", "consumer_secret": "sec", "token": None, "token_secret": None}

    def _code(self, header, creds=None, now=1700000000):
        op = {
            "op": "verify",
            "request": {"method": "GET", "url": "http://example.com/",
                        "headers": [["Authorization", header]]},
            "credentials": creds or self.CREDS,
            "now": now,
        }
        return evaluate_case({"name": "errors", "operations": [op]})["results"][0]

    def test_documented_error_codes(self):
        full = ('OAuth oauth_consumer_key="k", oauth_signature_method="HMAC-SHA1", '
                'oauth_timestamp="1700000000", oauth_nonce="n1", oauth_signature="sig"')
        cases = [
            ("MALFORMED_HEADER", "OAuth oauth_consumer_key=k", None, None),
            ("DUPLICATE_PARAM",
             'OAuth oauth_consumer_key="k", oauth_signature_method="HMAC-SHA1", '
             'oauth_timestamp="1700000000", oauth_nonce="n1", oauth_nonce="n2", '
             'oauth_signature="sig"', None, None),
            ("MISSING_PARAM", 'OAuth oauth_consumer_key="k"', None, None),
            ("MISSING_PARAM",
             'OAuth oauth_consumer_key="k", oauth_signature_method="HMAC-SHA1", '
             'oauth_signature="sig"', None, None),
            ("BAD_VERSION",
             'OAuth oauth_consumer_key="k", oauth_signature_method="HMAC-SHA1", '
             'oauth_timestamp="1700000000", oauth_nonce="n1", oauth_version="2.0", '
             'oauth_signature="sig"', None, None),
            ("UNSUPPORTED_METHOD",
             'OAuth oauth_consumer_key="k", oauth_signature_method="RSA-SHA1", '
             'oauth_timestamp="1700000000", oauth_nonce="n1", oauth_signature="sig"',
             None, None),
            ("UNKNOWN_CONSUMER", full,
             {"consumer_key": "other", "consumer_secret": "sec", "token": None, "token_secret": None}, None),
            ("UNKNOWN_TOKEN",
             'OAuth oauth_consumer_key="k", oauth_token="t1", '
             'oauth_signature_method="HMAC-SHA1", oauth_timestamp="1700000000", '
             'oauth_nonce="n1", oauth_signature="sig"',
             {"consumer_key": "k", "consumer_secret": "sec", "token": "t2", "token_secret": None}, None),
            ("BAD_TIMESTAMP",
             'OAuth oauth_consumer_key="k", oauth_signature_method="HMAC-SHA1", '
             'oauth_timestamp="abc", oauth_nonce="n1", oauth_signature="sig"', None, None),
            ("TIMESTAMP_EXPIRED",
             'OAuth oauth_consumer_key="k", oauth_signature_method="HMAC-SHA1", '
             'oauth_timestamp="1000", oauth_nonce="n1", oauth_signature="sig"', None, 2000),
            ("SIGNATURE_MISMATCH", full, None, None),
        ]
        for expected, header, creds, now in cases:
            with self.subTest(expected=expected):
                result = self._code(header, creds=creds, now=now if now is not None else 1700000000)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error_code"], expected)
                self.assertEqual(set(result.keys()), {"op", "ok", "error_code"})

    def test_nonce_reused_through_shared_record(self):
        op = {
            "op": "verify",
            "request": photos_request(PHOTO_GOOD_SIG),
            "credentials": PHOTO_CREDS,
            "now": 137131202,
        }
        report = evaluate_case({"name": "replay", "operations": [copy.deepcopy(op), copy.deepcopy(op)]})
        self.assertTrue(report["results"][0]["ok"])
        self.assertEqual(report["results"][1]["error_code"], "NONCE_REUSED")

    def test_plaintext_without_token_secret_is_rfc_key(self):
        header = ('OAuth oauth_consumer_key="k", oauth_signature_method="PLAINTEXT", '
                  'oauth_timestamp="1700000000", oauth_nonce="p1", oauth_signature="sec&"')
        result = self._code(header)
        self.assertTrue(result["ok"], result)

    def test_null_token_secret_hmac_verify_accepts_strict_op3_signature(self):
        sign_op = fixture_case("strict_oauth1a.json")["operations"][2]
        signed_request = copy.deepcopy(sign_op["request"])
        signed_request["headers"][0][1] += ', oauth_signature="0lCRj8ljSyavcrhKSq6WWfO8SZo="'
        op = {
            "op": "verify",
            "request": signed_request,
            "credentials": {"consumer_key": "key", "consumer_secret": "sec",
                            "token": None, "token_secret": None},
            "now": 1700000000,
        }
        result = evaluate_case({"name": "null-token", "operations": [op]})["results"][0]
        self.assertTrue(result["ok"], result)


if __name__ == "__main__":
    unittest.main()
