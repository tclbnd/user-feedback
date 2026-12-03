"""Unit tests for the RFC 7616 digestauth engine and header helpers."""
import hashlib
import json
import unittest
from pathlib import Path

from digestauth import (
    DigestAuthServer,
    DigestError,
    compute_digest,
    compute_ha1,
    decode_ext_value,
    evaluate_case,
    format_authentication_info,
    format_www_authenticate,
    normalize_uri,
    parse_auth_header,
    uri_in_domain,
    uris_equivalent,
)

ROOT = Path(__file__).resolve().parent.parent
REALM = 'api, "prod" v1'


def h(algorithm, data):
    name = "sha256" if algorithm.upper().startswith("SHA-256") else "md5"
    return hashlib.new(name, data.encode("utf-8")).hexdigest()


def q(value):
    """Quote a value for use inside an RFC 7230 quoted-string."""
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def make_authorization(server_nonce, username, password, realm=REALM, method="GET",
                       uri="/api/v1/orders", algorithm="SHA-256", qop="auth",
                       nc="00000001", cnonce="cn1", body="", opaque=None,
                       userhash=None, username_ext=None, extra=None):
    """Build a syntactically valid, digest-correct Authorization header."""
    ha1 = compute_ha1(username, realm, password, algorithm=algorithm,
                      nonce=server_nonce, cnonce=cnonce)
    response = compute_digest(ha1, server_nonce, method, uri, qop=qop, nc=nc,
                              cnonce=cnonce, body=body, algorithm=algorithm)
    if username_ext is not None:
        user_part = f"username*={username_ext}"
    elif userhash:
        digest = h(algorithm, f"{username}:{realm}")
        user_part = f'username="{digest}", userhash=true'
    else:
        user_part = f'username="{username}"'
    parts = [
        user_part,
        f"realm={q(realm)}",
        f"nonce={q(server_nonce)}",
        f"uri={q(uri)}",
        f"algorithm={algorithm}",
    ]
    if qop is not None:
        parts.append(f"qop={qop}")
        parts.append(f"nc={nc}")
        parts.append(f"cnonce={q(cnonce)}")
    if opaque is not None:
        parts.append(f"opaque={q(opaque)}")
    if extra:
        parts.extend(extra)
    parts.append(f'response="{response}"')
    return "Digest " + ", ".join(parts)


def make_server(**overrides):
    config = {
        "realm": REALM,
        "users": {"alice": "s3cr3t!", "bob": "b-pw"},
        "algorithm": "SHA-256",
        "qop": ["auth", "auth-int"],
        "domain": ["/api", "/admin/"],
        "opaque": "op,7616",
        "nonce_ttl": 60,
        "userhash": True,
        "charset_utf8": True,
    }
    config.update(overrides)
    return DigestAuthServer(**config)


class HeaderParsingTest(unittest.TestCase):
    def test_quoted_commas_escapes_and_ows(self):
        parsed = parse_auth_header(
            'diGeSt username="a,b", realm = "x\\"y" , qop=auth , nc=0000000A, x-trace="p,q"'
        )
        self.assertEqual(parsed["username"], "a,b")
        self.assertEqual(parsed["realm"], 'x"y')
        self.assertEqual(parsed["qop"], "auth")
        self.assertEqual(parsed["nc"], "0000000A")
        self.assertEqual(parsed["x-trace"], "p,q")

    def test_backslash_quoted_pair(self):
        parsed = parse_auth_header('Digest realm="a\\\\b", nonce="n"')
        self.assertEqual(parsed["realm"], "a\\b")

    def test_rejects_malformed_headers(self):
        bad = [
            "",
            "   ",
            "Basic realm=x",
            "Digest",
            "Digest ,",
            "Digest realm",
            "Digest =x",
            'Digest realm="unclosed',
            'Digest realm="dangle\\',
            "Digest realm=a,, nonce=n",
            "Digest realm=a,",
            "Digest Realm=a, realm=b",
            "Digest realm=a bad",
            "Digest realm=\"a\x01b\"",
        ]
        for header in bad:
            with self.subTest(header=header):
                with self.assertRaises(DigestError):
                    parse_auth_header(header)

    def test_control_characters_rejected(self):
        with self.assertRaises(DigestError):
            parse_auth_header('Digest realm="a\x00b", nonce=n')
        with self.assertRaises(DigestError):
            parse_auth_header("Digest realm=ab\x7f, nonce=n")

    def test_unknown_extension_params_ignored(self):
        parsed = parse_auth_header("Digest nonce=n, x-foo=bar, response=r")
        self.assertEqual(parsed["x-foo"], "bar")
        self.assertEqual(parsed["response"], "r")

    def test_expected_scheme_none(self):
        parsed = parse_auth_header("nonce=n, qop=auth", expected_scheme=None)
        self.assertEqual(parsed["nonce"], "n")


class ExtValueTest(unittest.TestCase):
    def test_rfc8187_roundtrip(self):
        self.assertEqual(
            decode_ext_value("UTF-8''J%C3%A4s%C3%B8n%20Doe"),
            "Jäsøn Doe",
        )

    def test_language_tag_and_lowercase_charset(self):
        self.assertEqual(decode_ext_value("utf-8'zh'%E5%BC%A0%E4%B8%89"), "张三")

    def test_rejects_invalid_ext_values(self):
        bad = [
            "ISO-8859-1''x",
            "UTF-8'bad lang'x",
            "UTF-8''",
            "UTF-8''%",
            "UTF-8''%GG",
            "UTF-8''%E4",
            "UTF-8''a[b]",
            "UTF-8''a/b",
            "UTF-8''%FF%FF",
        ]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(DigestError):
                    decode_ext_value(value)


class UriNormalizationTest(unittest.TestCase):
    def test_remove_dot_segments_and_query_preservation(self):
        n = normalize_uri("/a/b/c/./../../g?x=1")
        self.assertEqual(n.path, "/a/g")
        self.assertEqual(n.query, "x=1")
        self.assertEqual(n.kind, "origin")

    def test_empty_query_vs_no_query(self):
        self.assertEqual(normalize_uri("/p?").query, "")
        self.assertIsNone(normalize_uri("/p").query)

    def test_absolute_form_origin(self):
        n = normalize_uri("https://API.Example.COM:443/a/b/../c")
        self.assertEqual(n.kind, "absolute")
        self.assertEqual(n.scheme, "https")
        self.assertEqual(n.host, "api.example.com")
        self.assertIsNone(n.port)
        self.assertEqual(n.path, "/a/c")
        n2 = normalize_uri("http://h:8080/x")
        self.assertEqual(n2.port, 8080)

    def test_rejects_bad_uris(self):
        for uri in ("", "/a#frag", "/a b", "/a\x01", "ftp://h/a", "https://h/a?q#f",
                    "https://user@h/a", "https://h:99999/a", "//h/a"):
            with self.subTest(uri=uri):
                with self.assertRaises(DigestError):
                    normalize_uri(uri)

    def test_equivalence_origin_and_absolute(self):
        self.assertTrue(
            uris_equivalent(
                "https://api.example.com:443/api/v1/sub/../orders?page=1",
                "/api/v1/orders?page=1",
                host="API.EXAMPLE.COM",
            )
        )
        self.assertFalse(
            uris_equivalent("https://other.example.com/api/x", "/api/x",
                            host="api.example.com")
        )
        self.assertFalse(
            uris_equivalent("/api/x?a=1", "/api/x?a=2")
        )
        with self.assertRaises(DigestError):
            uris_equivalent("https://api.example.com/api/x", "/api/x")

    def test_domain_prefix_isolation(self):
        self.assertTrue(uri_in_domain("/api/v1/x", ["/api"]))
        self.assertFalse(uri_in_domain("/apiv2/x", ["/api"]))
        self.assertTrue(uri_in_domain("/admin/panel", ["/admin/"]))
        self.assertFalse(uri_in_domain("/adminx", ["/admin/"]))
        self.assertTrue(uri_in_domain("/anything", ["/"]))
        self.assertTrue(
            uri_in_domain("https://h.example.com/api/x",
                          ["https://h.example.com/api"], host="h.example.com")
        )
        self.assertFalse(
            uri_in_domain("http://h.example.com/api/x",
                          ["https://h.example.com/api"], host="h.example.com")
        )


class DigestVectorTest(unittest.TestCase):
    def test_md5_rfc2617_style_vector(self):
        ha1 = compute_ha1("Mufasa", "testrealm@host.com", "Circle Of Life", algorithm="MD5")
        self.assertEqual(ha1, "939e7578ed9e3c518a452acee763bce9")
        digest = compute_digest(
            ha1, "dcd98b7102dd2f0e8b11d0f600bfb0c093", "GET", "/dir/index.html",
            qop="auth", nc="00000001", cnonce="0a4f113b", algorithm="MD5",
        )
        self.assertEqual(digest, "6629fae49393a05397450978507c4ef1")

    def test_md5_sess_requires_cnonce(self):
        with self.assertRaises(DigestError):
            compute_ha1("u", "r", "p", algorithm="MD5-sess")

    def test_auth_int_includes_body_hash(self):
        ha1 = compute_ha1("alice", REALM, "s3cr3t!")
        plain = compute_digest(ha1, "n", "POST", "/u", qop="auth-int", nc="00000001",
                               cnonce="c", body="payload", algorithm="SHA-256")
        empty = compute_digest(ha1, "n", "POST", "/u", qop="auth-int", nc="00000001",
                               cnonce="c", body="", algorithm="SHA-256")
        self.assertNotEqual(plain, empty)

    def test_rspauth_omits_method(self):
        ha1 = compute_ha1("alice", REALM, "s3cr3t!")
        rspauth = compute_digest(ha1, "n", "POST", "/u", qop="auth", nc="00000001",
                                 cnonce="c", algorithm="SHA-256", is_response=True)
        ha2 = h("SHA-256", ":/u")
        self.assertEqual(
            rspauth,
            h("SHA-256", f"{ha1}:n:00000001:c:auth:{ha2}"),
        )


class ServerFlowTest(unittest.TestCase):
    def setUp(self):
        self.srv = make_server()
        self.srv.challenge(1000, nonce="n1")

    def _verify(self, **overrides):
        params = {
            "now": 1001,
            "method": "GET",
            "request_uri": "/api/v1/orders",
            "authorization": make_authorization("n1", "alice", "s3cr3t!", opaque="op,7616"),
        }
        params.update(overrides)
        return self.srv.verify(**params)

    def test_success_and_authentication_info(self):
        out = self._verify()
        self.assertEqual(out["status"], 200)
        self.assertEqual(out["user"], "alice")
        self.assertEqual(out["qop"], "auth")
        self.assertEqual(out["nc"], 1)
        self.assertEqual(out["reason"], "ok")
        self.assertIsNone(out["www_authenticate"])
        self.assertIn("rspauth=", out["authentication_info"])
        self.assertIn("cnonce=\"cn1\"", out["authentication_info"])
        self.assertIn("nc=00000001", out["authentication_info"])

    def test_auth_int_success_with_body_and_response_rspauth(self):
        body = '{"item":"book"}'
        header = make_authorization("n1", "alice", "s3cr3t!", method="POST",
                                    uri="/api/v1/orders", qop="auth-int",
                                    cnonce="cn1", body=body, opaque="op,7616")
        out = self.srv.verify(now=1001, method="POST", request_uri="/api/v1/orders",
                              authorization=header, body=body, response_body='{"id":1}',
                              nextnonce="n2")
        self.assertEqual(out["status"], 200)
        self.assertTrue(out["authentication_info"].startswith('nextnonce="n2", '))
        self.assertIn("qop=auth-int", out["authentication_info"])
        self.assertIn(self.srv._nonces["n2"]["nonce"], "n2")

    def test_auth_int_tampered_body_fails(self):
        body = '{"item":"book"}'
        header = make_authorization("n1", "alice", "s3cr3t!", method="POST",
                                    uri="/api/v1/orders", qop="auth-int",
                                    cnonce="cn1", body=body, opaque="op,7616")
        out = self.srv.verify(now=1001, method="POST", request_uri="/api/v1/orders",
                              authorization=header, body='{"item":"evil"}')
        self.assertEqual(out["status"], 401)
        self.assertEqual(out["reason"], "bad_credentials")

    def test_missing_and_malformed_authorization(self):
        self.assertEqual(self._verify(authorization=None)["reason"], "missing_auth")
        self.assertEqual(self._verify(authorization="Digest realm=")["reason"],
                         "malformed_header")

    def test_unknown_nonce_and_missing_parameters(self):
        self.assertEqual(
            self._verify(authorization='Digest username="alice", realm="r", nonce="nope", '
                                       'uri="/api/v1/orders", response="x"')["reason"],
            "unknown_nonce",
        )
        self.assertEqual(
            self._verify(authorization='Digest realm="other", nonce="n1", '
                                       'uri="/api/v1/orders", response="x"')["reason"],
            "realm_mismatch",
        )
        self.assertEqual(
            self._verify(authorization='Digest realm="r", uri="/u", response="x"')["reason"],
            "missing_parameter",
        )

    def test_realm_opaque_algorithm_mismatch(self):
        cases = [
            (make_authorization("n1", "alice", "s3cr3t!", realm="other", opaque="op,7616"),
             "realm_mismatch"),
            (make_authorization("n1", "alice", "s3cr3t!", opaque="wrong"), "opaque_mismatch"),
            (make_authorization("n1", "alice", "s3cr3t!", algorithm="MD5", opaque="op,7616"),
             "algorithm_mismatch"),
        ]
        for header, reason in cases:
            with self.subTest(reason=reason):
                out = self._verify(authorization=header)
                self.assertEqual(out["status"], 401)
                self.assertEqual(out["reason"], reason)

    def test_qop_downgrade_and_invalid_qop(self):
        header = make_authorization("n1", "alice", "s3cr3t!", qop=None, cnonce=None,
                                    nc=None, opaque="op,7616")
        # RFC 2069 style request against a qop-requiring nonce
        self.assertEqual(self._verify(authorization=header)["reason"], "qop_required")
        header2 = make_authorization("n1", "alice", "s3cr3t!", qop="auth-conf",
                                     opaque="op,7616")
        self.assertEqual(self._verify(authorization=header2)["reason"], "invalid_qop")

    def test_nc_format_and_replay_protection(self):
        first = self._verify()
        self.assertEqual(first["status"], 200)
        # exact replay of nc=1
        replay = self._verify()
        self.assertEqual(replay["reason"], "nonce_replay")
        bad_nc = make_authorization("n1", "alice", "s3cr3t!", nc="0000000X",
                                    opaque="op,7616")
        self.assertEqual(self._verify(authorization=bad_nc)["reason"], "invalid_nc")
        zero_nc = make_authorization("n1", "alice", "s3cr3t!", nc="00000000",
                                     opaque="op,7616")
        self.assertEqual(self._verify(authorization=zero_nc)["reason"], "invalid_nc")

    def test_uri_and_domain_isolation(self):
        other_uri = make_authorization("n1", "alice", "s3cr3t!", uri="/api/v1/orders?x=1",
                                       opaque="op,7616")
        out = self._verify(authorization=other_uri, request_uri="/api/v1/orders?x=2")
        self.assertEqual(out["reason"], "uri_mismatch")
        out = self._verify(request_uri="/apiv2/secret",
                           authorization=make_authorization(
                               "n1", "alice", "s3cr3t!", uri="/apiv2/secret",
                               opaque="op,7616"))
        self.assertEqual(out["reason"], "domain_mismatch")

    def test_userhash_lookup(self):
        header = make_authorization("n1", "alice", "s3cr3t!", userhash=True,
                                    opaque="op,7616")
        out = self._verify(authorization=header)
        self.assertEqual(out["status"], 200)
        self.assertEqual(out["user"], "alice")
        bad = ('Digest username="deadbeef", userhash=true, realm=' + q(REALM) +
               ', nonce="n1", uri="/api/v1/orders", algorithm=SHA-256, qop=auth, '
               'nc=00000002, cnonce="cnx", opaque="op,7616", response="' + "0" * 64 + '"')
        self.assertEqual(self._verify(authorization=bad)["reason"], "invalid_userhash")
        bad_flag = make_authorization("n1", "alice", "s3cr3t!", nc="00000003",
                                      cnonce="cny", extra=['userhash=maybe'],
                                      opaque="op,7616")
        self.assertEqual(self._verify(authorization=bad_flag)["reason"], "invalid_userhash")

    def test_username_ext_and_conflicts(self):
        header = make_authorization(
            "n1", "alice", "s3cr3t!",
            username_ext="UTF-8''alice",
            uri="/api/v1/orders",
            opaque="op,7616",
        )
        out = self._verify(authorization=header)
        self.assertEqual(out["status"], 200)
        self.assertEqual(out["user"], "alice")
        conflict = make_authorization(
            "n1", "alice", "s3cr3t!", username_ext="UTF-8''alice",
            nc="00000003", cnonce="cn3",
            extra=['username="alice"'], opaque="op,7616",
        )
        # remove the default username token by rebuilding manually
        conflict_header = (
            'Digest username="alice", username*=UTF-8\'\'alice, '
            "realm=" + q(REALM) + ", nonce=\"n1\", uri=\"/api/v1/orders\", "
            "algorithm=SHA-256, qop=auth, nc=00000002, cnonce=\"cn2\", "
            'opaque="op,7616", response="' + h("SHA-256", "x") + '"'
        )
        self.assertEqual(self._verify(authorization=conflict_header)["reason"],
                         "conflicting_username")
        self.assertEqual(self._verify(authorization=conflict)["reason"],
                         "conflicting_username")
        bad_ext = make_authorization("n1", "alice", "s3cr3t!",
                                     username_ext="UTF-8''%GG", nc="00000005",
                                     cnonce="cn5", opaque="op,7616")
        self.assertEqual(self._verify(authorization=bad_ext)["reason"],
                         "invalid_username_ext")
        uh_ext_header = (
            "Digest username*=UTF-8''alice, userhash=true, realm=" + q(REALM) +
            ", nonce=\"n1\", uri=\"/api/v1/orders\", algorithm=SHA-256, qop=auth, "
            "nc=00000004, cnonce=\"cn4\", opaque=\"op,7616\", response=\"" +
            "0" * 64 + "\""
        )
        self.assertEqual(self._verify(authorization=uh_ext_header)["reason"],
                         "userhash_with_ext_username")

    def test_stale_expired_nonce_does_not_advance_nc(self):
        ok = self._verify()
        self.assertEqual(ok["status"], 200)
        header = make_authorization("n1", "alice", "s3cr3t!", nc="00000002",
                                    cnonce="cn2", opaque="op,7616")
        out = self.srv.verify(now=10_000, method="GET", request_uri="/api/v1/orders",
                              authorization=header, retry_nonce="r1")
        self.assertEqual(out["status"], 401)
        self.assertTrue(out["stale"])
        self.assertEqual(out["reason"], "nonce_expired")
        self.assertIn("stale=true", out["www_authenticate"])
        self.assertIn('nonce="r1"', out["www_authenticate"])
        self.assertEqual(self.srv._nonces["n1"]["last_nc"], 1)

    def test_bad_credentials_on_expired_nonce_is_not_stale(self):
        header = make_authorization("n1", "alice", "wrong-password",
                                    opaque="op,7616")
        out = self.srv.verify(now=10_000, method="GET", request_uri="/api/v1/orders",
                              authorization=header, retry_nonce="r2")
        self.assertEqual(out["reason"], "bad_credentials")
        self.assertFalse(out["stale"])

    def test_retry_nonce_uses_matched_policy(self):
        # n1 requires opaque; the retry challenge must echo it
        out = self._verify(authorization="Digest nonce=\"n1\", realm=" + q(REALM))
        self.assertEqual(out["reason"], "missing_parameter")
        self.assertIn('opaque="op,7616"', out["www_authenticate"])
        self.assertIn("stale=false", out["www_authenticate"])

    def test_duplicate_nonce_rejected(self):
        with self.assertRaises(DigestError):
            self.srv.challenge(1002, nonce="n1")
        with self.assertRaises(DigestError):
            self.srv.verify(now=1003, method="GET", request_uri="/api/v1/orders",
                            authorization="Digest nonce=\"n1\", realm=" + q(REALM),
                            retry_nonce="n1")


class Rfc2069ModeTest(unittest.TestCase):
    def test_no_qop_and_sess_algorithm(self):
        srv = make_server(algorithm="MD5-sess", qop=[], domain=["/api"], opaque=None,
                          userhash=False, charset_utf8=False)
        srv.challenge(0, nonce="n2069")
        ha1 = compute_ha1("alice", REALM, "s3cr3t!", algorithm="MD5-sess",
                          nonce="n2069", cnonce="mcn")
        ha2 = hashlib.md5(b"GET:/api/legacy").hexdigest()
        response = hashlib.md5(f"{ha1}:n2069:{ha2}".encode()).hexdigest()
        header = ("Digest username=\"alice\", realm=" + q(REALM) +
                  ", nonce=\"n2069\", uri=\"/api/legacy\", algorithm=MD5-sess, "
                  'cnonce="mcn", response=' + q(response))
        out = srv.verify(now=1, method="GET", request_uri="/api/legacy",
                         authorization=header)
        self.assertEqual(out["status"], 200)
        self.assertIsNone(out["qop"])
        self.assertIsNone(out["nc"])
        expected_rsp = compute_digest(ha1, "n2069", "GET", "/api/legacy",
                                      algorithm="MD5-sess", is_response=True)
        self.assertEqual(out["authentication_info"], f'rspauth="{expected_rsp}"')

    def test_sess_without_cnonce_rejected(self):
        srv = make_server(algorithm="SHA-256-sess", qop=[], opaque=None, userhash=False)
        srv.challenge(0, nonce="ns")
        header = ("Digest username=\"alice\", realm=" + q(REALM) +
                  ", nonce=\"ns\", uri=\"/api/x\", algorithm=SHA-256-sess, "
                  'response="' + "0" * 64 + '"')
        out = srv.verify(now=1, method="GET", request_uri="/api/x", authorization=header)
        self.assertEqual(out["reason"], "missing_parameter")


class FormattingTest(unittest.TestCase):
    def test_www_authenticate_field_order_and_escaping(self):
        header = format_www_authenticate(
            REALM, "n1", domain=["/api", "/admin/"], opaque='o"p', stale=None,
            algorithm="SHA-256", qop=["auth", "auth-int"], charset_utf8=True,
            userhash=True,
        )
        self.assertEqual(
            header,
            'Digest realm="api, \\"prod\\" v1", domain="/api /admin/", nonce="n1", '
            'opaque="o\\"p", algorithm=SHA-256, qop="auth,auth-int", '
            "charset=UTF-8, userhash=true",
        )

    def test_www_authenticate_stale_and_no_qop(self):
        header = format_www_authenticate("r", "n", stale=True, algorithm="MD5", qop=[])
        self.assertEqual(header,
                         'Digest realm="r", domain="/", nonce="n", stale=true, algorithm=MD5')

    def test_authentication_info_variants(self):
        self.assertEqual(
            format_authentication_info("abc", qop="auth", cnonce="c", nc="00000001"),
            'qop=auth, rspauth="abc", cnonce="c", nc=00000001',
        )
        self.assertEqual(
            format_authentication_info("abc", nextnonce="nn"),
            'nextnonce="nn", rspauth="abc"',
        )


class AutoNonceAndPolicyTest(unittest.TestCase):
    def test_auto_generated_nonce_on_401(self):
        srv = make_server()
        srv.challenge(0, nonce="manual-1")
        out = srv.verify(now=1, method="GET", request_uri="/api/x",
                         authorization=None)
        self.assertEqual(out["reason"], "missing_auth")
        self.assertIn('nonce="n-0001"', out["www_authenticate"])
        self.assertIn("n-0001", srv._nonces)
        # subsequent auto nonces keep incrementing and never collide
        out2 = srv.verify(now=2, method="GET", request_uri="/api/x",
                          authorization="Digest malformed")
        self.assertEqual(out2["reason"], "malformed_header")
        self.assertIn('nonce="n-0002"', out2["www_authenticate"])

    def test_unknown_nonce_uses_server_default_policy(self):
        srv = make_server()
        out = srv.verify(now=1, method="GET", request_uri="/api/x",
                         authorization='Digest nonce="ghost", realm=' + q(REALM))
        self.assertEqual(out["reason"], "unknown_nonce")
        self.assertIn('opaque="op,7616"', out["www_authenticate"])
        self.assertEqual(out["algorithm"], "SHA-256")

    def test_explicit_null_opaque_clears_inherited_value(self):
        srv = make_server(opaque="inherited")
        out = srv.challenge(0, nonce="clear", opaque=None)
        self.assertNotIn("opaque=", out["www_authenticate"])
        self.assertIsNone(srv._nonces["clear"]["opaque"])
        inherited = srv.challenge(1, nonce="kept")
        self.assertIn('opaque="inherited"', inherited["www_authenticate"])

    def test_challenge_overrides_algorithm_qop_domain_and_flags(self):
        srv = make_server()
        out = srv.challenge(0, nonce="ov", algorithm="MD5-sess", qop=[],
                            domain=["/legacy"], opaque=None, userhash=False,
                            charset_utf8=False)
        self.assertEqual(out["algorithm"], "MD5-sess")
        self.assertEqual(out["qop"], [])
        self.assertNotIn("qop=", out["www_authenticate"])
        self.assertNotIn("userhash=", out["www_authenticate"])
        self.assertNotIn("charset=", out["www_authenticate"])


class PlainRfc2069Test(unittest.TestCase):
    def test_md5_without_qop_uses_legacy_formula(self):
        srv = DigestAuthServer(realm="r", users={"alice": "pw"}, algorithm="MD5",
                               qop=[], domain=["/"], nonce_ttl=10)
        srv.challenge(0, nonce="n")
        ha1 = compute_ha1("alice", "r", "pw", algorithm="MD5")
        ha2 = hashlib.md5(b"GET:/index.html").hexdigest()
        response = hashlib.md5(f"{ha1}:n:{ha2}".encode()).hexdigest()
        header = (f'Digest username="alice", realm="r", nonce="n", '
                  f'uri="/index.html", response="{response}"')
        out = srv.verify(now=1, method="GET", request_uri="/index.html",
                         authorization=header)
        self.assertEqual(out["status"], 200)
        self.assertIsNone(out["qop"])
        self.assertEqual(out["authentication_info"],
                         'rspauth="' + compute_digest(
                             ha1, "n", "GET", "/index.html",
                             algorithm="MD5", is_response=True) + '"')
        # last_nc must stay 0 because no qop was negotiated
        self.assertEqual(srv._nonces["n"]["last_nc"], 0)

    def test_missing_algorithm_defaults_to_md5(self):
        srv = DigestAuthServer(realm="r", users={"alice": "pw"}, algorithm="MD5",
                               qop=[], domain=["/"], nonce_ttl=10)
        srv.challenge(0, nonce="n")
        ha1 = compute_ha1("alice", "r", "pw", algorithm="MD5")
        ha2 = hashlib.md5(b"GET:/index.html").hexdigest()
        response = hashlib.md5(f"{ha1}:n:{ha2}".encode()).hexdigest()
        header = (f'Digest username="alice", realm="r", nonce="n", '
                  f'uri="/index.html", response="{response}"')
        out = srv.verify(now=1, method="GET", request_uri="/index.html",
                         authorization=header)
        self.assertEqual(out["status"], 200)


class SnapshotTest(unittest.TestCase):
    def test_snapshot_sorted_with_expiry_flag(self):
        srv = make_server()
        srv.challenge(100, nonce="zb")
        srv.challenge(100, nonce="aa")
        snap = srv.snapshot(200)
        self.assertEqual(snap["count"], 2)
        self.assertEqual([n["nonce"] for n in snap["nonces"]], ["aa", "zb"])
        self.assertTrue(all(n["expired"] for n in snap["nonces"]))
        self.assertEqual(snap["nonces"][0]["last_nc"], 0)


class ConfigurationAndCaseTest(unittest.TestCase):
    def test_invalid_server_configuration(self):
        with self.assertRaises(DigestError):
            DigestAuthServer("", {"alice": "pw"})
        with self.assertRaises(DigestError):
            DigestAuthServer("r", {})
        with self.assertRaises(DigestError):
            DigestAuthServer("r", {"alice": "pw"}, algorithm="SHA-512")
        with self.assertRaises(DigestError):
            DigestAuthServer("r", {"alice": "pw"}, qop=["auth-conf"])
        with self.assertRaises(DigestError):
            DigestAuthServer("r", {"alice": "pw"}, domain=[])
        with self.assertRaises(DigestError):
            DigestAuthServer("r", {"alice": "pw"}, nonce_ttl=True)
        with self.assertRaises(DigestError):
            DigestAuthServer("r", {"alice": "pw"}, nonce_ttl=0)

    def test_invalid_now_and_method(self):
        srv = make_server()
        with self.assertRaises(DigestError):
            srv.challenge(-1)
        with self.assertRaises(DigestError):
            srv.challenge(True)
        srv.challenge(0, nonce="n")
        with self.assertRaises(DigestError):
            srv.verify(1, "GET /x", "/api/x")
        with self.assertRaises(DigestError):
            srv.verify(1, "GET", "/api x")

    def test_evaluate_case_reports_invalid_cases(self):
        report = evaluate_case({"server": {}}, default_name="x")
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])
        report = evaluate_case({
            "server": {"realm": "r", "users": {"u": "p"}},
            "operations": [{"op": "frobnicate"}],
        })
        self.assertFalse(report["valid"])

    def test_fixture_files(self):
        for fixture, expected_verifies in (
            ("basic_digest.json", [(200, "ok"), (401, "bad_credentials")]),
            ("strict_rfc7616.json", [
                (200, "ok"), (401, "bad_credentials"), (401, "nonce_replay"),
                (200, "ok"), (401, "nonce_replay"), (401, "qop_required"),
                (401, "uri_mismatch"), (401, "domain_mismatch"), (200, "ok"),
                (401, "conflicting_username"), (200, "ok"),
                (401, "nonce_expired"), (401, "bad_credentials"), (200, "ok"),
                (200, "ok"),
            ]),
        ):
            case = json.loads((ROOT / "fixtures" / fixture).read_text(encoding="utf-8"))
            report = evaluate_case(case)
            self.assertTrue(report["valid"], report["error"])
            verifies = [r for r in report["results"] if r["op"] == "verify"]
            actual = [(r["status"], r["reason"]) for r in verifies]
            self.assertEqual(actual, expected_verifies, fixture)


if __name__ == "__main__":
    unittest.main()
