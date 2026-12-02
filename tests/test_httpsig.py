"""Unit tests for RFC 9421 HTTP Message Signatures and RFC 8941 fields.

The file keeps the original smoke tests and adds coverage for:

* the shipped multi-label ``payment_callback`` fixture (exact base vectors);
* request/response signatures, ``@status`` and ``;req``;
* derived components (``@method``/``@target-uri``/``@authority``/``@path``/
  ``@query``/``@query-param``) and URI canonicalization;
* field parameter modifiers ``;sf`` and ``;name``;
* multiple labels in one dictionary header and across header lines, plus the
  ``labels`` filter and per-label failure isolation;
* metadata/security validation (time window, keyid, alg, secret, tampering);
* the RFC 8941 parser/serializer;
* the ``sigcheck.py`` CLI contract.

Signatures for the in-memory cases are produced by the independent line-based
signer below (it writes the signature base explicitly, rather than calling the
verifier's construction code).
"""

import base64
import contextlib
import copy
import hashlib
import hmac
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
sys.path.insert(0, str(ROOT))

from httpsig import verify_case  # noqa: E402
from httpsig import sf as sfmod  # noqa: E402
import sigcheck  # noqa: E402


# ---------------------------------------------------------------------------
# Independent signing helpers
# ---------------------------------------------------------------------------

def b64secret(secret):
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    return base64.b64encode(secret).decode("ascii")


def mac_b64(secret_b64, base):
    secret = base64.b64decode(secret_b64)
    digest = hmac.new(secret, base.encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


KEYS = {
    "k1": {"alg": "hmac-sha256", "secret_b64": b64secret("test-secret-key-01")},
    "k2": {"alg": "hmac-sha256", "secret_b64": b64secret("second-secret-key-02")},
    "resp-k1": {"alg": "hmac-sha256", "secret_b64": b64secret("resp-secret-key-01")},
}


def target_message(case):
    return case["response"] if case.get("response") is not None else case["request"]


def build_base(components, signature_params):
    lines = ["%s: %s" % (identifier, value) for identifier, value in components]
    lines.append('"@signature-params": ' + signature_params)
    return "\n".join(lines)


def sign_case(case, specs, combine=True):
    """Sign one or more labels and attach Signature-Input/Signature headers.

    Each spec is ``{"label", "sp", "components": [(identifier, value), ...],
    "secret_b64"}`` where ``sp`` is the exact canonical inner-list string used
    both in the Signature-Input header and as the ``@signature-params`` value.
    Returns ``(case, {label: signature_base})``.
    """
    target = target_message(case)
    headers = target.setdefault("headers", [])
    if isinstance(headers, dict):
        headers = [
            [name, value if isinstance(value, str) else ", ".join(value)]
            for name, value in headers.items()
        ]
        target["headers"] = headers

    bases = {}
    si_members = []
    sig_members = []
    for spec in specs:
        base = build_base(spec["components"], spec["sp"])
        bases[spec["label"]] = base
        signature = mac_b64(spec["secret_b64"], base)
        si_members.append("%s=%s" % (spec["label"], spec["sp"]))
        sig_members.append("%s=:%s:" % (spec["label"], signature))
        if not combine:
            headers.append(["Signature-Input", "%s=%s" % (spec["label"], spec["sp"])])
            headers.append(["Signature", "%s=:%s:" % (spec["label"], signature)])

    if combine:
        headers.append(["Signature-Input", ", ".join(si_members)])
        headers.append(["Signature", ", ".join(sig_members)])
    return case, bases


def sign_single(case, label, sp, components, secret_b64):
    case, bases = sign_case(case, [{
        "label": label, "sp": sp, "components": components,
        "secret_b64": secret_b64,
    }])
    return case, bases[label]


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def result_by_label(out):
    return {r["label"]: r for r in out["results"]}


# ---------------------------------------------------------------------------
# Original smoke tests (must keep passing unchanged in intent)
# ---------------------------------------------------------------------------

class TestHttpSigSmoke(unittest.TestCase):
    def test_valid_single_header_signature(self):
        case = load_fixture("webhook_post.json")
        out = verify_case(case)
        self.assertTrue(out["valid"])
        self.assertEqual(len(out["results"]), 1)
        self.assertEqual(out["results"][0]["label"], "sig1")
        self.assertTrue(out["results"][0]["valid"])

    def test_wrong_key_rejected(self):
        case = load_fixture("webhook_post.json")
        tampered = copy.deepcopy(case)
        tampered["keys"]["webhook-k1"]["secret_b64"] = b64secret("wrong-secret")
        out = verify_case(tampered)
        self.assertFalse(out["valid"])
        self.assertFalse(out["results"][0]["valid"])


# ---------------------------------------------------------------------------
# The task's main fixture: two labels, derived components, repeated headers
# ---------------------------------------------------------------------------

class TestPaymentCallbackFixture(unittest.TestCase):
    PARTNER_BASE = "\n".join([
        '"@method": POST',
        '"@authority": pay.example.com',
        '"@path": /v2/callbacks/settle',
        '"content-type": application/json',
        '"x-trace-hop": edge-sz-01, core-pay-02',
        '"@signature-params": ("@method" "@authority" "@path" "content-type" '
        '"x-trace-hop");created=1700000100;keyid="partner-k2";'
        'alg="hmac-sha256";nonce="cb-90812"',
    ])
    GATEWAY_BASE = "\n".join([
        '"@target-uri": https://pay.example.com/v2/callbacks/settle'
        '?channel=alipay&memo=order+paid',
        '"date": Tue, 14 Nov 2023 22:15:00 GMT',
        '"@signature-params": ("@target-uri" "date");created=1700000105;'
        'keyid="gw-edge-1";tag="payment-ingress"',
    ])

    def test_payment_callback_both_labels_valid(self):
        out = verify_case(load_fixture("payment_callback.json"))
        self.assertEqual(out["target"], "request")
        self.assertIsNone(out["error"])
        self.assertTrue(out["valid"], out)
        self.assertEqual([r["label"] for r in out["results"]], ["partner", "gateway"])
        by_label = result_by_label(out)
        self.assertTrue(by_label["partner"]["valid"], by_label["partner"]["error"])
        self.assertTrue(by_label["gateway"]["valid"], by_label["gateway"]["error"])
        self.assertEqual(by_label["partner"]["keyid"], "partner-k2")
        self.assertEqual(by_label["partner"]["alg"], "hmac-sha256")
        self.assertEqual(by_label["gateway"]["keyid"], "gw-edge-1")
        self.assertEqual(by_label["gateway"]["alg"], "hmac-sha256")
        # Exact signature-base vectors recovered from the precomputed MACs.
        self.assertEqual(by_label["partner"]["signature_base"], self.PARTNER_BASE)
        self.assertEqual(by_label["gateway"]["signature_base"], self.GATEWAY_BASE)

    def test_labels_filter_selects_one(self):
        case = load_fixture("payment_callback.json")
        case["labels"] = ["gateway"]
        out = verify_case(case)
        self.assertTrue(out["valid"])
        self.assertEqual([r["label"] for r in out["results"]], ["gateway"])
        self.assertTrue(out["results"][0]["valid"])

    def test_tampered_covered_header_breaks_only_covering_label(self):
        case = load_fixture("payment_callback.json")
        headers = case["request"]["headers"]
        for i, (name, _value) in enumerate(headers):
            if name == "Content-Type":
                headers[i][1] = "text/plain"
        out = verify_case(case)
        self.assertFalse(out["valid"])
        by_label = result_by_label(out)
        self.assertFalse(by_label["partner"]["valid"])
        self.assertEqual(by_label["partner"]["error"], "signature mismatch")
        # gateway covers @target-uri and date only -> unaffected.
        self.assertTrue(by_label["gateway"]["valid"], by_label["gateway"]["error"])

    def test_tampered_signature_breaks_single_label(self):
        case = load_fixture("payment_callback.json")
        headers = case["request"]["headers"]
        for i, (name, value) in enumerate(headers):
            if name == "Signature":
                # Flip the first base64 data character of the partner MAC so
                # the decoded digest changes (unlike a padding-adjacent bit).
                tampered = value.replace("partner=:4uru", "partner=:5uru", 1)
                self.assertNotEqual(tampered, value)
                headers[i][1] = tampered
        out = verify_case(case)
        self.assertFalse(out["valid"])
        by_label = result_by_label(out)
        self.assertFalse(by_label["partner"]["valid"])
        self.assertEqual(by_label["partner"]["error"], "signature mismatch")
        self.assertTrue(by_label["gateway"]["valid"], by_label["gateway"]["error"])


# ---------------------------------------------------------------------------
# RFC 8941 parser / serializer
# ---------------------------------------------------------------------------

class TestRFC8941(unittest.TestCase):
    def test_signature_input_dictionary_roundtrip(self):
        raw = ('sig1=("@method" "content-type" "date");created=1700000000;'
               'keyid="webhook-k1";alg="hmac-sha256"')
        dictionary = sfmod.parse_dictionary(raw)
        label, item = dictionary.members[0]
        self.assertEqual(label, "sig1")
        inner = item.value
        self.assertIsInstance(inner, sfmod.SFInnerList)
        self.assertEqual([c.value for c in inner.items],
                         ["@method", "content-type", "date"])
        self.assertEqual(item.params["created"], 1700000000)
        self.assertEqual(item.params["keyid"], "webhook-k1")
        self.assertEqual(item.params["alg"], "hmac-sha256")
        self.assertEqual(sfmod.serialize(dictionary), raw)
        self.assertEqual(
            sfmod.serialize_item(item),
            '("@method" "content-type" "date");created=1700000000;'
            'keyid="webhook-k1";alg="hmac-sha256"',
        )

    def test_bare_boolean_parameter_serializes_bare(self):
        item = sfmod.parse_item('"content-digest";sf')
        self.assertEqual(item.value, "content-digest")
        self.assertIs(item.params["sf"], True)
        self.assertEqual(sfmod.serialize_item(item), '"content-digest";sf')

    def test_query_param_component_parameter(self):
        item = sfmod.parse_item('"@query-param";name="pet"')
        self.assertEqual(item.value, "@query-param")
        self.assertEqual(item.params["name"], "pet")
        self.assertEqual(sfmod.serialize_item(item), '"@query-param";name="pet"')

    def test_byte_sequence(self):
        parsed = sfmod.parse_field("sha-256=:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=:")
        member_key, member_item = parsed.members[0]
        self.assertEqual(member_key, "sha-256")
        self.assertEqual(member_item.value,
                         hashlib.sha256(b"").digest())
        self.assertEqual(sfmod.serialize(parsed),
                         "sha-256=:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=:")

    def test_canonicalization_of_loose_spacing(self):
        parsed = sfmod.parse_field("a=1 , b=2")
        self.assertEqual(sfmod.serialize(parsed), "a=1, b=2")
        inner = sfmod.parse_field('( 1 2 );foo="bar"')
        self.assertEqual(sfmod.serialize(inner), '(1 2);foo="bar"')

    def test_string_escapes(self):
        item = sfmod.parse_item('"a\\"b\\\\c"')
        self.assertEqual(item.value, 'a"b\\c')
        self.assertEqual(sfmod.serialize_item(item), '"a\\"b\\\\c"')

    def test_malformed_values_rejected(self):
        for bad in ['"unterminated', 'a=@', 'a=:not base64!!:', 'a=?3',
                    '("x"', 'key without equals']:
            with self.assertRaises(sfmod.SFError):
                sfmod.parse_field(bad)


# ---------------------------------------------------------------------------
# Request signatures: derived components and URI canonicalization
# ---------------------------------------------------------------------------

class TestRequestDerivedComponents(unittest.TestCase):
    def test_all_derived_components_with_query_param(self):
        case = {
            "name": "derived_all",
            "now": 1700000400,
            "keys": KEYS,
            "request": {
                "method": "POST",
                "url": "https://Example.COM:443/v1/orders"
                       "?channel=alipay&memo=order+paid&n=2",
                "headers": [
                    ["Host", "Example.COM:443"],
                    ["Content-Type", "application/json"],
                ],
            },
        }
        sp = ('("@method" "@target-uri" "@authority" "@path" "@query" '
              '"@query-param";name="memo" "content-type");'
              'created=1700000300;keyid="k1";alg="hmac-sha256"')
        components = [
            ('"@method"', "POST"),
            ('"@target-uri"',
             "https://example.com/v1/orders?channel=alipay&memo=order+paid&n=2"),
            ('"@authority"', "example.com"),
            ('"@path"', "/v1/orders"),
            ('"@query"', "channel=alipay&memo=order+paid&n=2"),
            # application/x-www-form-urlencoded decoding: '+' -> space.
            ('"@query-param";name="memo"', "order paid"),
            ('"content-type"', "application/json"),
        ]
        case, base = sign_single(case, "sig1", sp, components, KEYS["k1"]["secret_b64"])
        out = verify_case(case)
        self.assertTrue(out["valid"], out)
        self.assertEqual(out["results"][0]["signature_base"], base)
        expected_base = "\n".join(
            ['"@method": POST',
             '"@target-uri": https://example.com/v1/orders?channel=alipay&memo=order+paid&n=2',
             '"@authority": example.com',
             '"@path": /v1/orders',
             '"@query": channel=alipay&memo=order+paid&n=2',
             '"@query-param";name="memo": order paid',
             '"content-type": application/json',
             '"@signature-params": ' + sp])
        self.assertEqual(base, expected_base)

    def test_relative_url_resolved_against_scheme_and_host(self):
        case = {
            "name": "relative_url", "now": 1700000400, "keys": KEYS,
            "request": {
                "method": "GET", "url": "/v1/health?x=1",
                "headers": [["Host", "api.example.com"]],
            },
        }
        sp = ('("@target-uri" "@authority");created=1700000301;'
              'keyid="k1";alg="hmac-sha256"')
        components = [
            ('"@target-uri"', "https://api.example.com/v1/health?x=1"),
            ('"@authority"', "api.example.com"),
        ]
        case, _base = sign_single(case, "sig1", sp, components, KEYS["k1"]["secret_b64"])
        self.assertTrue(verify_case(case)["valid"])

    def test_non_default_port_preserved_default_port_stripped(self):
        for scheme, host_header, expected_uri, expected_authority in [
            ("http", "api.example.com:8080",
             "http://api.example.com:8080/x", "api.example.com:8080"),
            ("http", "api.example.com:80",
             "http://api.example.com/x", "api.example.com"),
            ("https", "api.example.com:8443",
             "https://api.example.com:8443/x", "api.example.com:8443"),
            ("https", "api.example.com:443",
             "https://api.example.com/x", "api.example.com"),
        ]:
            with self.subTest(scheme=scheme, host=host_header):
                case = {
                    "name": "port", "now": 1700000400, "keys": KEYS,
                    "request": {
                        "method": "GET", "url": "/x", "scheme": scheme,
                        "headers": [["Host", host_header]],
                    },
                }
                sp = ('("@target-uri" "@authority");created=1700000302;'
                      'keyid="k1";alg="hmac-sha256"')
                components = [
                    ('"@target-uri"', expected_uri),
                    ('"@authority"', expected_authority),
                ]
                case, _base = sign_single(
                    case, "sig1", sp, components, KEYS["k1"]["secret_b64"])
                out = verify_case(case)
                self.assertTrue(out["valid"], out)

    def test_duplicate_header_values_trimmed_and_joined(self):
        case = {
            "name": "dup_headers", "now": 1700000400, "keys": KEYS,
            "request": {
                "method": "POST", "url": "https://api.example.com/hook",
                "headers": [
                    ["Host", "api.example.com"],
                    ["X-Trace-Hop", "  edge-a "],
                    ["X-Trace-Hop", "edge-b"],
                ],
            },
        }
        sp = ('("x-trace-hop");created=1700000303;keyid="k1";alg="hmac-sha256"')
        components = [('"x-trace-hop"', "edge-a, edge-b")]
        case, base = sign_single(case, "sig1", sp, components, KEYS["k1"]["secret_b64"])
        out = verify_case(case)
        self.assertTrue(out["valid"], out)
        self.assertIn(
            '"x-trace-hop": edge-a, edge-b\n"@signature-params":',
            out["results"][0]["signature_base"],
        )
        self.assertEqual(out["results"][0]["signature_base"], base)

    def test_dict_style_headers_representation(self):
        # Sign with list headers, then convert the whole header set (including
        # the signature fields) to the mapping form accepted by the CLI format.
        case = {
            "name": "dict_headers", "now": 1700000400, "keys": KEYS,
            "request": {
                "method": "GET", "url": "https://api.example.com/dict",
                "headers": [
                    ["Host", "api.example.com"],
                    ["X-Dict", "hello"],
                ],
            },
        }
        sp = ('("@method" "x-dict");created=1700000304;keyid="k1";'
              'alg="hmac-sha256"')
        components = [('"@method"', "GET"), ('"x-dict"', "hello")]
        case, _base = sign_single(case, "sig1", sp, components,
                                  KEYS["k1"]["secret_b64"])
        case["request"]["headers"] = {
            name: value for name, value in case["request"]["headers"]
        }
        out = verify_case(case)
        self.assertTrue(out["valid"], out)

    def test_dict_style_headers_with_list_values(self):
        case = {
            "name": "dict_headers_list", "now": 1700000400, "keys": KEYS,
            "request": {
                "method": "GET", "url": "https://api.example.com/dict",
                "headers": {"Host": "api.example.com", "X-Multi": ["a", "b"]},
            },
        }
        sp = ('("x-multi");created=1700000305;keyid="k1";alg="hmac-sha256"')
        components = [('"x-multi"', "a, b")]
        # Attach signatures directly in dict form via the list-based helper
        # on a parallel list case, then merge signature headers into the dict.
        list_case = copy.deepcopy(case)
        list_case["request"]["headers"] = [
            ["Host", "api.example.com"], ["X-Multi", "a"], ["X-Multi", "b"],
        ]
        list_case, _ = sign_single(list_case, "sig1", sp, components,
                                   KEYS["k1"]["secret_b64"])
        si = dict(list_case["request"]["headers"])["Signature-Input"]
        sig = dict(list_case["request"]["headers"])["Signature"]
        case["request"]["headers"]["Signature-Input"] = si
        case["request"]["headers"]["Signature"] = sig
        out = verify_case(case)
        self.assertTrue(out["valid"], out)


# ---------------------------------------------------------------------------
# Field parameter modifiers: ;sf structured fields
# ---------------------------------------------------------------------------

class TestFieldParameters(unittest.TestCase):
    def test_sf_dictionary_canonicalized(self):
        case = {
            "name": "sf_dict", "now": 1700000400, "keys": KEYS,
            "request": {
                "method": "GET", "url": "https://api.example.com/ratelimit",
                "headers": [
                    ["Host", "api.example.com"],
                    # Non-canonical whitespace around the comma.
                    ["X-Rate-Limit", "limit=100 , remaining=42"],
                ],
            },
        }
        sp = ('("x-rate-limit";sf);created=1700000310;keyid="k1";'
              'alg="hmac-sha256"')
        components = [('"x-rate-limit";sf', "limit=100, remaining=42")]
        case, base = sign_single(case, "sig1", sp, components, KEYS["k1"]["secret_b64"])
        out = verify_case(case)
        self.assertTrue(out["valid"], out)
        self.assertEqual(out["results"][0]["signature_base"], base)

    def test_sf_inner_list_with_parameters_canonicalized(self):
        case = {
            "name": "sf_inner", "now": 1700000400, "keys": KEYS,
            "request": {
                "method": "GET", "url": "https://api.example.com/sf",
                "headers": [
                    ["Host", "api.example.com"],
                    ['X-Sf', '( 1 2 );foo="bar"'],
                ],
            },
        }
        sp = ('("x-sf";sf);created=1700000311;keyid="k1";alg="hmac-sha256"')
        components = [('"x-sf";sf', '(1 2);foo="bar"')]
        case, _base = sign_single(case, "sig1", sp, components, KEYS["k1"]["secret_b64"])
        out = verify_case(case)
        self.assertTrue(out["valid"], out)

    def test_unknown_component_parameter_rejected(self):
        case = {
            "name": "bad_param", "now": 1700000400, "keys": KEYS,
            "request": {
                "method": "GET", "url": "https://api.example.com/x",
                "headers": [["Host", "api.example.com"], ["X-Foo", "v"]],
            },
        }
        sp = ('("x-foo";bogus=1);created=1700000312;keyid="k1";'
              'alg="hmac-sha256"')
        components = [('"x-foo";bogus=1', "v")]
        case, _ = sign_single(case, "sig1", sp, components, KEYS["k1"]["secret_b64"])
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("unsupported component parameter", out["results"][0]["error"])


# ---------------------------------------------------------------------------
# Response signatures: @status and ;req cross-message components
# ---------------------------------------------------------------------------

class TestResponseSigning(unittest.TestCase):
    def _response_case(self):
        digest = base64.b64encode(hashlib.sha256(b'{"ok":true}').digest()).decode()
        return {
            "name": "response_signed",
            "now": 1700000500,
            "keys": KEYS,
            "request": {
                "method": "GET",
                "url": "https://api.partner.example.com/v1/orders/7?include=items",
                "headers": [
                    ["Host", "api.partner.example.com"],
                    ["X-Request-Id", "req-abc"],
                ],
            },
            "response": {
                "status": 200,
                "headers": [
                    ["Content-Type", "application/json"],
                    ["X-Response-Id", "resp-xyz"],
                    ["Content-Digest", "sha-256=:%s:" % digest],
                    ["Date", "Tue, 14 Nov 2023 22:20:00 GMT"],
                ],
            },
        }, digest

    def test_response_with_status_sf_and_req(self):
        case, digest = self._response_case()
        sp1 = ('("@status" "content-type" "x-response-id" "content-digest";sf '
               '"x-request-id";req);created=1700000400;keyid="resp-k1";'
               'alg="hmac-sha256"')
        components1 = [
            ('"@status"', "200"),
            ('"content-type"', "application/json"),
            ('"x-response-id"', "resp-xyz"),
            ('"content-digest";sf', "sha-256=:%s:" % digest),
            ('"x-request-id";req', "req-abc"),
        ]
        sp2 = ('("@status" "@method" "@target-uri" "date");'
               'created=1700000401;keyid="k2";alg="hmac-sha256"')
        components2 = [
            ('"@status"', "200"),
            ('"@method"', "GET"),
            ('"@target-uri"',
             "https://api.partner.example.com/v1/orders/7?include=items"),
            ('"date"', "Tue, 14 Nov 2023 22:20:00 GMT"),
        ]
        case, bases = sign_case(case, [
            {"label": "resp1", "sp": sp1, "components": components1,
             "secret_b64": KEYS["resp-k1"]["secret_b64"]},
            {"label": "edge2", "sp": sp2, "components": components2,
             "secret_b64": KEYS["k2"]["secret_b64"]},
        ])
        out = verify_case(case)
        self.assertEqual(out["target"], "response")
        self.assertTrue(out["valid"], out)
        by_label = result_by_label(out)
        self.assertTrue(by_label["resp1"]["valid"], by_label["resp1"]["error"])
        self.assertTrue(by_label["edge2"]["valid"], by_label["edge2"]["error"])
        self.assertEqual(by_label["resp1"]["keyid"], "resp-k1")
        self.assertEqual(by_label["resp1"]["signature_base"], bases["resp1"])
        expected = "\n".join([
            '"@status": 200',
            '"content-type": application/json',
            '"x-response-id": resp-xyz',
            '"content-digest";sf: sha-256=:%s:' % digest,
            '"x-request-id";req: req-abc',
            '"@signature-params": ' + sp1,
        ])
        self.assertEqual(bases["resp1"], expected)

    def test_status_component_rejected_on_request(self):
        case = {
            "name": "status_in_request", "now": 1700000500, "keys": KEYS,
            "request": {
                "method": "GET", "url": "https://api.example.com/",
                "headers": [["Host", "api.example.com"]],
            },
        }
        sp = '("@status");created=1700000400;keyid="k1";alg="hmac-sha256"'
        case, _ = sign_single(case, "sig1", sp, [('"@status"', "200")],
                              KEYS["k1"]["secret_b64"])
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("@status", out["results"][0]["error"])


# ---------------------------------------------------------------------------
# Multiple labels: combined header, separate lines, label filter
# ---------------------------------------------------------------------------

class TestMultipleLabels(unittest.TestCase):
    def _two_label_case(self, combine=True):
        case = {
            "name": "multi", "now": 1700000600, "keys": KEYS,
            "request": {
                "method": "POST", "url": "https://api.example.com/hook",
                "headers": [
                    ["Host", "api.example.com"],
                    ["Content-Type", "application/json"],
                    ["X-One", "one"],
                    ["X-Two", "two"],
                ],
            },
        }
        sp_a = ('("@method" "x-one");created=1700000500;keyid="k1";'
                'alg="hmac-sha256"')
        sp_b = ('("content-type" "x-two");created=1700000501;keyid="k2";'
                'alg="hmac-sha256";tag="multi-test"')
        specs = [
            {"label": "alpha", "sp": sp_a,
             "components": [('"@method"', "POST"), ('"x-one"', "one")],
             "secret_b64": KEYS["k1"]["secret_b64"]},
            {"label": "beta", "sp": sp_b,
             "components": [('"content-type"', "application/json"),
                           ('"x-two"', "two")],
             "secret_b64": KEYS["k2"]["secret_b64"]},
        ]
        return sign_case(case, specs, combine=combine)

    def test_two_labels_in_one_dictionary_header(self):
        case, bases = self._two_label_case(combine=True)
        out = verify_case(case)
        self.assertTrue(out["valid"], out)
        self.assertEqual([r["label"] for r in out["results"]], ["alpha", "beta"])
        by_label = result_by_label(out)
        self.assertEqual(by_label["alpha"]["signature_base"], bases["alpha"])
        self.assertEqual(by_label["beta"]["signature_base"], bases["beta"])

    def test_two_labels_on_separate_header_lines(self):
        case, _ = self._two_label_case(combine=False)
        out = verify_case(case)
        self.assertTrue(out["valid"], out)
        self.assertEqual(len(out["results"]), 2)

    def test_labels_filter(self):
        case, _ = self._two_label_case()
        case["labels"] = ["beta"]
        out = verify_case(case)
        self.assertTrue(out["valid"])
        self.assertEqual([r["label"] for r in out["results"]], ["beta"])

    def test_unknown_requested_label_is_failed_result(self):
        case, _ = self._two_label_case()
        case["labels"] = ["alpha", "ghost"]
        out = verify_case(case)
        self.assertFalse(out["valid"])
        by_label = result_by_label(out)
        self.assertTrue(by_label["alpha"]["valid"])
        self.assertFalse(by_label["ghost"]["valid"])
        self.assertIn("not found", by_label["ghost"]["error"])

    def test_signature_label_without_input_label(self):
        case, _ = self._two_label_case()
        for i, (name, value) in enumerate(case["request"]["headers"]):
            if name == "Signature":
                case["request"]["headers"][i][1] = value.replace(
                    "alpha=:", "renamed=:", 1)
        out = verify_case(case)
        self.assertFalse(out["valid"])
        alpha = result_by_label(out)["alpha"]
        self.assertFalse(alpha["valid"])
        self.assertIn("missing Signature", alpha["error"])


# ---------------------------------------------------------------------------
# Metadata validation and security negatives
# ---------------------------------------------------------------------------

class TestMetadataAndSecurity(unittest.TestCase):
    def _signed_window_case(self, created=1700000100, expires=None, now=1700000120,
                            keyid="k1", alg="hmac-sha256"):
        params = "created=%d" % created
        if expires is not None:
            params += ";expires=%d" % expires
        params += ';keyid="%s";alg="%s"' % (keyid, alg)
        sp = '("@method" "content-type");' + params
        case = {
            "name": "window", "now": now, "keys": copy.deepcopy(KEYS),
            "request": {
                "method": "POST", "url": "https://api.example.com/hook",
                "headers": [
                    ["Host", "api.example.com"],
                    ["Content-Type", "application/json"],
                ],
            },
        }
        case, base = sign_single(
            case, "sig1", sp,
            [('"@method"', "POST"), ('"content-type"', "application/json")],
            case["keys"][keyid]["secret_b64"] if keyid in case["keys"]
            else KEYS["k1"]["secret_b64"])
        return case, base, sp

    def test_within_window_valid(self):
        case, _base, _sp = self._signed_window_case(
            created=1700000100, expires=1700000200, now=1700000150)
        out = verify_case(case)
        self.assertTrue(out["valid"], out)

    def test_created_boundary_inclusive(self):
        case, _b, _sp = self._signed_window_case(created=1700000120, now=1700000120)
        self.assertTrue(verify_case(case)["valid"])

    def test_created_in_future_rejected(self):
        case, _b, _sp = self._signed_window_case(created=1700000300, now=1700000120)
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("not yet valid", out["results"][0]["error"])

    def test_expiry_boundary_exclusive(self):
        # now == expires is already expired (requirement: now < expires).
        case, _b, _sp = self._signed_window_case(
            created=1700000100, expires=1700000120, now=1700000120)
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("expired", out["results"][0]["error"])

    def test_expired_rejected(self):
        case, _b, _sp = self._signed_window_case(
            created=1700000100, expires=1700000110, now=1700000120)
        out = verify_case(case)
        self.assertIn("expired", out["results"][0]["error"])

    def test_no_now_disables_window_check(self):
        case, _b, _sp = self._signed_window_case(
            created=1700000100, expires=1700000110, now=None)
        case.pop("now", None)
        self.assertTrue(verify_case(case)["valid"])

    def test_unknown_keyid_rejected(self):
        case, _b, _sp = self._signed_window_case(keyid="ghost")
        # The signer fell back to k1's secret; verification fails at key lookup.
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("unknown keyid", out["results"][0]["error"])
        self.assertEqual(out["results"][0]["keyid"], "ghost")

    def test_key_alg_mismatch_rejected(self):
        case, _b, _sp = self._signed_window_case()
        case["keys"]["k1"]["alg"] = "rsa-sha256"
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("algorithm mismatch", out["results"][0]["error"])

    def test_unsupported_algorithm_rejected(self):
        case, _b, _sp = self._signed_window_case(alg="rsa-pss")
        case["keys"]["k1"]["alg"] = "rsa-pss"
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("unsupported signature algorithm", out["results"][0]["error"])

    def test_wrong_secret_mismatch(self):
        case, _b, _sp = self._signed_window_case()
        case["keys"]["k1"]["secret_b64"] = b64secret("a-totally-different-secret")
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertEqual(out["results"][0]["error"], "signature mismatch")

    def test_invalid_secret_b64_rejected(self):
        case, _b, _sp = self._signed_window_case()
        case["keys"]["k1"]["secret_b64"] = "not valid base64!!"
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("invalid base64 secret", out["results"][0]["error"])

    def test_tampered_covered_header_mismatch(self):
        case, _b, _sp = self._signed_window_case()
        for i, (name, value) in enumerate(case["request"]["headers"]):
            if name == "Content-Type":
                case["request"]["headers"][i][1] = "text/html"
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertEqual(out["results"][0]["error"], "signature mismatch")

    def test_unknown_derived_component_rejected(self):
        case = {
            "name": "unknown_comp", "now": 1700000120, "keys": KEYS,
            "request": {
                "method": "GET", "url": "https://api.example.com/",
                "headers": [["Host", "api.example.com"]],
            },
        }
        sp = '("@bogus");created=1700000100;keyid="k1";alg="hmac-sha256"'
        case, _ = sign_single(case, "sig1", sp, [('"@bogus"', "x")],
                              KEYS["k1"]["secret_b64"])
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("unsupported derived component", out["results"][0]["error"])

    def test_missing_covered_header_rejected(self):
        case = {
            "name": "missing_header", "now": 1700000120, "keys": KEYS,
            "request": {
                "method": "GET", "url": "https://api.example.com/",
                "headers": [["Host", "api.example.com"]],
            },
        }
        sp = ('("x-missing");created=1700000100;keyid="k1";alg="hmac-sha256"')
        case, _ = sign_single(case, "sig1", sp, [('"x-missing"', "v")],
                              KEYS["k1"]["secret_b64"])
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("not present", out["results"][0]["error"])

    def test_missing_query_param_rejected(self):
        case = {
            "name": "missing_qp", "now": 1700000120, "keys": KEYS,
            "request": {
                "method": "GET", "url": "https://api.example.com/?a=1",
                "headers": [["Host", "api.example.com"]],
            },
        }
        sp = ('("@query-param";name="nope");created=1700000100;keyid="k1";'
              'alg="hmac-sha256"')
        case, _ = sign_single(
            case, "sig1", sp, [('"@query-param";name="nope"', "")],
            KEYS["k1"]["secret_b64"])
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertIn("not present", out["results"][0]["error"])

    def test_missing_signature_header_top_error(self):
        case = load_fixture("webhook_post.json")
        case["request"]["headers"] = [
            (n, v) for n, v in case["request"]["headers"]
            if n != "Signature"
        ]
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertEqual(out["results"], [])
        self.assertIn("missing Signature header", out["error"])

    def test_malformed_signature_input_top_error(self):
        case = load_fixture("webhook_post.json")
        for i, (name, _value) in enumerate(case["request"]["headers"]):
            if name == "Signature-Input":
                case["request"]["headers"][i][1] = "@@@ not a structured field"
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertEqual(out["results"], [])
        self.assertIn("malformed Signature-Input", out["error"])

    def test_timing_safe_comparison_used(self):
        # A structurally valid case with a wrong signature yields mismatch,
        # not an exception.
        case = load_fixture("webhook_post.json")
        case["request"]["headers"][-1][1] = (
            "sig1=:" + base64.b64encode(b"\x00" * 32).decode() + ":"
        )
        out = verify_case(case)
        self.assertFalse(out["valid"])
        self.assertEqual(out["results"][0]["error"], "signature mismatch")


# ---------------------------------------------------------------------------
# CLI contract
# ---------------------------------------------------------------------------

class TestCLI(unittest.TestCase):
    def _run_cli(self, paths):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = sigcheck.main([str(p) for p in paths])
        self.assertEqual(rc, 0)
        return json.loads(buf.getvalue())

    def test_cli_payment_fixture(self):
        outputs = self._run_cli([FIXTURES / "payment_callback.json"])
        self.assertEqual(len(outputs), 1)
        self.assertEqual(outputs[0]["name"], "payment_callback")
        self.assertTrue(outputs[0]["valid"], outputs[0])
        self.assertEqual(len(outputs[0]["results"]), 2)

    def test_cli_shipped_fixtures_valid(self):
        # Only the known-good fixtures shipped with the project are asserted
        # here; additional case files (including intentional negatives) may be
        # added by the harness and are exercised by their own tests.
        fixtures = [
            FIXTURES / "webhook_post.json",
            FIXTURES / "payment_callback.json",
            FIXTURES / "response_signed.json",
        ]
        outputs = self._run_cli(fixtures)
        self.assertEqual(len(outputs), len(fixtures))
        for out in outputs:
            self.assertTrue(out["valid"], out)


if __name__ == "__main__":
    unittest.main()
