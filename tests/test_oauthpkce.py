import json
import unittest
from pathlib import Path

from oauthpkce import OAuthSchemaError, evaluate_case, replay_flow


PUBLIC = {
    "client_id": "spa",
    "client_type": "public",
    "redirect_uris": ["https://spa.example/cb"],
    "allowed_scopes": ["read", "write", "admin"],
}

CONFIDENTIAL = {
    "client_id": "srv",
    "client_type": "confidential",
    "client_secret": "s3cret",
    "redirect_uris": ["https://srv.example/cb"],
    "allowed_scopes": ["read", "write"],
}

OTHER = {
    "client_id": "other",
    "client_type": "confidential",
    "client_secret": "other-secret",
    "redirect_uris": ["https://other.example/cb"],
    "allowed_scopes": ["read"],
}

# RFC 7636 appendix B test vector.
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
# SHA-256("abc"), base64url encoded without padding.
PADDED_CHALLENGE = "ungWv48Bz-pBQUDeXa4iI7ADYaOWF3qctBD_YfIAFa0="


def run(events, clients=None, config=None):
    return replay_flow(clients or [PUBLIC, CONFIDENTIAL, OTHER], events, config)


def authorize(client_id="spa", now=100, scope="read", **extra):
    ev = {
        "action": "authorize",
        "now": now,
        "client_id": client_id,
        "user_id": "u1",
        "scope": scope,
        "redirect_uris": None,
    }
    ev.pop("redirect_uris")
    ev["redirect_uri"] = extra.pop(
        "redirect_uri", "https://spa.example/cb" if client_id == "spa" else "https://srv.example/cb"
    )
    ev.update(extra)
    return ev


def token(client_id="spa", now=110, grant_type="authorization_code", **extra):
    ev = {"action": "token", "now": now, "client_id": client_id, "grant_type": grant_type}
    ev.update(extra)
    return ev


def introspect(tok, now=140):
    return {"action": "introspect", "now": now, "token": tok}


class BasicOAuthTest(unittest.TestCase):
    def test_basic_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/basic_oauth.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        self.assertTrue(rep["valid"])
        evs = rep["results"][0]["events"]
        self.assertTrue(evs[0]["ok"])
        self.assertTrue(evs[1]["ok"])
        self.assertTrue(evs[2]["active"])

    def test_strict_fixture(self):
        p = Path(__file__).resolve().parent.parent / "fixtures/strict_oauth.json"
        rep = evaluate_case(json.loads(p.read_text(encoding="utf-8")))
        evs = rep["results"][0]["events"]
        self.assertFalse(evs[0]["ok"])
        self.assertEqual(evs[0]["error"], "invalid_request")
        self.assertTrue(evs[2]["ok"])
        self.assertEqual(evs[3]["error"], "invalid_scope")
        self.assertTrue(evs[4]["ok"])
        self.assertEqual(evs[4]["scopes"], ["read"])
        self.assertTrue(evs[5]["ok"])
        self.assertFalse(evs[5]["revoked"])
        self.assertTrue(evs[6]["revoked_family"])
        self.assertEqual(evs[7], {"active": False})


class ClientValidationTest(unittest.TestCase):
    def assert_schema_error(self, clients=None, config=None):
        with self.assertRaises(OAuthSchemaError):
            replay_flow(clients or [], [], config)

    def test_public_client_requires_no_secret(self):
        good = dict(PUBLIC)
        self.assert_schema_error([dict(good, client_secret="oops")])

    def test_confidential_client_requires_secret(self):
        self.assert_schema_error([{k: v for k, v in CONFIDENTIAL.items() if k != "client_secret"}])

    def test_redirect_uri_must_have_no_fragment(self):
        self.assert_schema_error([dict(PUBLIC, redirect_uris=["https://spa.example/cb#frag"])])
        self.assert_schema_error([dict(PUBLIC, redirect_uris=["https://spa.example/cb#"])])

    def test_redirect_uri_must_be_absolute(self):
        self.assert_schema_error([dict(PUBLIC, redirect_uris=["/relative/cb"])])

    def test_duplicate_ids_and_scopes_rejected(self):
        self.assert_schema_error([PUBLIC, dict(PUBLIC, redirect_uris=["https://x.example/cb"])])
        self.assert_schema_error([dict(PUBLIC, allowed_scopes=["read", "read"])])

    def test_public_requires_pkce_by_default(self):
        evs = run([authorize()])
        self.assertEqual(evs[0]["error"], "invalid_request")

    def test_unknown_redirect_uri_rejected(self):
        evs = run([authorize(redirect_uri="https://evil.example/cb")])
        self.assertEqual(evs[0]["error"], "invalid_redirect_uri")

    def test_unknown_client_rejected(self):
        evs = run([authorize(client_id="ghost", redirect_uri="https://spa.example/cb")])
        self.assertEqual(evs[0]["error"], "invalid_client")

    def test_empty_redirect_uri_is_oauth_error(self):
        # An empty value is well-formed schema-wise but an invalid redirect.
        evs = run([authorize(redirect_uri="")])
        self.assertEqual(evs[0]["error"], "invalid_redirect_uri")

    def test_empty_client_id_is_oauth_error(self):
        evs = run([authorize(client_id="", redirect_uri="https://spa.example/cb")])
        self.assertEqual(evs[0]["error"], "invalid_client")

    def test_scope_outside_allowlist_rejected(self):
        evs = run([authorize(scope="read nope")])
        self.assertEqual(evs[0]["error"], "invalid_scope")

    def test_config_validates_ttls(self):
        self.assert_schema_error([PUBLIC], {"code_ttl": 0})
        self.assert_schema_error([PUBLIC], {"access_ttl": True})
        self.assert_schema_error([PUBLIC], {"bogus": 1})

    def test_confidential_secret_must_match(self):
        evs = run([authorize(client_id="srv", scope="read"), token(client_id="srv", client_secret="wrong", code="code_1", redirect_uri="https://srv.example/cb")])
        self.assertEqual(evs[1]["error"], "invalid_client")


class PkceTest(unittest.TestCase):
    def test_public_client_missing_challenge_rejected(self):
        evs = run([authorize(), token(code="code_1", redirect_uri="https://spa.example/cb", code_verifier=VERIFIER)])
        self.assertEqual(evs[0]["error"], "invalid_request")
        self.assertEqual(evs[1]["error"], "invalid_grant")

    def test_s256_round_trip(self):
        evs = run([
            authorize(code_challenge=CHALLENGE, code_challenge_method="S256"),
            token(code="code_1", redirect_uri="https://spa.example/cb", code_verifier=VERIFIER),
        ])
        self.assertTrue(evs[0]["ok"])
        self.assertTrue(evs[1]["ok"])

    def test_s256_wrong_verifier_rejected(self):
        evs = run([
            authorize(code_challenge=CHALLENGE, code_challenge_method="S256"),
            token(code="code_1", redirect_uri="https://spa.example/cb", code_verifier="x" * 43),
        ])
        self.assertEqual(evs[1]["error"], "invalid_grant")

    def test_padded_challenge_rejected(self):
        evs = run([authorize(code_challenge=PADDED_CHALLENGE, code_challenge_method="S256")])
        self.assertEqual(evs[0]["error"], "invalid_request")

    def test_non_base64url_challenge_rejected(self):
        bad = "A" * 42 + "+"
        evs = run([authorize(code_challenge=bad, code_challenge_method="S256")])
        self.assertEqual(evs[0]["error"], "invalid_request")

    def test_plain_requires_opt_in(self):
        evs = run([authorize(code_challenge=VERIFIER, code_challenge_method="plain")])
        self.assertEqual(evs[0]["error"], "invalid_request")

    def test_plain_allowed_when_configured(self):
        client = dict(PUBLIC, allow_plain_pkce=True)
        evs = run(
            [
                authorize(code_challenge=VERIFIER, code_challenge_method="plain"),
                token(code="code_1", redirect_uri="https://spa.example/cb", code_verifier=VERIFIER),
            ],
            clients=[client],
        )
        self.assertTrue(evs[1]["ok"])

    def test_challenge_without_method_defaults_to_plain(self):
        client = dict(PUBLIC, allow_plain_pkce=True)
        evs = run(
            [
                authorize(code_challenge=VERIFIER),
                token(code="code_1", redirect_uri="https://spa.example/cb", code_verifier=VERIFIER),
            ],
            clients=[client],
        )
        self.assertTrue(evs[1]["ok"])

    def test_method_without_challenge_rejected(self):
        evs = run([authorize(code_challenge_method="S256")])
        self.assertEqual(evs[0]["error"], "invalid_request")


class CodeReplayTest(unittest.TestCase):
    def test_code_replay_revokes_family(self):
        events = [
            authorize(now=100, code_challenge=CHALLENGE, code_challenge_method="S256"),
            token(now=110, code="code_1", redirect_uri="https://spa.example/cb", code_verifier=VERIFIER),
            token(now=120, code="code_1", redirect_uri="https://spa.example/cb", code_verifier=VERIFIER),
            introspect("at_1", now=130),
            introspect("rt_1", now=130),
        ]
        evs = run(events)
        self.assertTrue(evs[1]["ok"])
        self.assertEqual(evs[2]["error"], "invalid_grant")
        self.assertTrue(evs[2]["revoked_family"])
        self.assertEqual(evs[3], {"active": False})
        self.assertEqual(evs[4], {"active": False})

    def test_used_code_cannot_mint_tokens_after_replay(self):
        events = [
            authorize(now=100),
            token(now=110, code="code_1", redirect_uri="https://spa.example/cb"),
            token(now=120, code="code_1", redirect_uri="https://spa.example/cb"),
            token(now=130, code="code_1", redirect_uri="https://spa.example/cb"),
        ]
        evs = run(events, clients=[dict(PUBLIC, require_pkce=False)])
        self.assertTrue(evs[1]["ok"])
        self.assertFalse(evs[2]["ok"])
        self.assertFalse(evs[3]["ok"])
        self.assertTrue(evs[2]["revoked_family"])

    def test_code_expiry(self):
        evs = run([authorize(now=100), token(now=160, code="code_1", redirect_uri="https://spa.example/cb")],
                  clients=[dict(PUBLIC, require_pkce=False)])
        self.assertEqual(evs[1]["error"], "invalid_grant")

    def test_redirect_uri_must_match_authorization(self):
        evs = run([authorize(code_challenge=CHALLENGE, code_challenge_method="S256"),
                   token(code="code_1", redirect_uri="https://other.example/cb", code_verifier=VERIFIER)])
        self.assertEqual(evs[1]["error"], "invalid_grant")

    def test_code_issued_to_other_client_rejected(self):
        evs = run([
            authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://other.example/cb"),
        ])
        self.assertEqual(evs[1]["error"], "invalid_grant")

    def test_used_code_replay_by_other_client_still_revokes(self):
        # A stolen code presented by a different authenticated client is
        # still a replay and must trigger family revocation.
        evs = run([
            authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb"),
            token(client_id="other", client_secret="other-secret", code="code_1", redirect_uri="https://srv.example/cb"),
            introspect("at_1", now=200),
        ])
        self.assertTrue(evs[1]["ok"])
        self.assertFalse(evs[2]["ok"])
        self.assertTrue(evs[2]["revoked_family"])
        self.assertEqual(evs[3], {"active": False})


class RefreshRotationTest(unittest.TestCase):
    def _issue(self):
        return run([authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
                    token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb")])

    def test_refresh_rotation_issues_new_pair(self):
        evs = run([
            authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", grant_type="refresh_token", refresh_token="rt_1", now=200),
        ])
        self.assertTrue(evs[2]["ok"])
        self.assertEqual((evs[2]["access_token"], evs[2]["refresh_token"]), ("at_2", "rt_2"))

    def test_rotated_refresh_replay_revokes_family(self):
        events = [
            authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", grant_type="refresh_token", refresh_token="rt_1", now=200),
            token(client_id="srv", client_secret="s3cret", grant_type="refresh_token", refresh_token="rt_1", now=210),
            token(client_id="srv", client_secret="s3cret", grant_type="refresh_token", refresh_token="rt_2", now=220),
            introspect("at_2", now=230),
            introspect("rt_2", now=230),
        ]
        evs = run(events)
        self.assertTrue(evs[2]["ok"])
        self.assertFalse(evs[3]["ok"])
        self.assertTrue(evs[3]["revoked_family"])
        # The successor token was revoked, so it cannot refresh either.
        self.assertFalse(evs[4]["ok"])
        self.assertEqual(evs[5], {"active": False})
        self.assertEqual(evs[6], {"active": False})

    def test_scope_escalation_rejected(self):
        evs = run([
            authorize(),
            token(code="code_1", redirect_uri="https://spa.example/cb"),
            token(grant_type="refresh_token", refresh_token="rt_1", scope="read admin", now=200),
        ], clients=[dict(PUBLIC, require_pkce=False)])
        self.assertEqual(evs[2]["error"], "invalid_scope")

    def test_scope_narrowing_allowed(self):
        evs = run([
            authorize(scope="read write"),
            token(code="code_1", redirect_uri="https://spa.example/cb"),
            token(grant_type="refresh_token", refresh_token="rt_1", scope="read", now=200),
        ], clients=[dict(PUBLIC, require_pkce=False)])
        self.assertTrue(evs[2]["ok"])
        self.assertEqual(evs[2]["scopes"], ["read"])

    def test_refresh_by_other_client_rejected(self):
        evs = run([
            authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb"),
            token(client_id="other", client_secret="other-secret", grant_type="refresh_token", refresh_token="rt_1", now=200),
        ])
        self.assertEqual(evs[2]["error"], "invalid_grant")

    def test_refresh_expiry(self):
        evs = run([
            authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", grant_type="refresh_token", refresh_token="rt_1", now=99999),
        ])
        self.assertEqual(evs[2]["error"], "invalid_grant")

    def test_rotated_refresh_replay_by_other_client_still_revokes(self):
        evs = run([
            authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", grant_type="refresh_token", refresh_token="rt_1", now=200),
            token(client_id="other", client_secret="other-secret", grant_type="refresh_token", refresh_token="rt_1", now=210),
            introspect("rt_2", now=220),
        ])
        self.assertTrue(evs[3]["revoked_family"])
        self.assertEqual(evs[4], {"active": False})


class IntrospectionTest(unittest.TestCase):
    def test_unknown_token_returns_only_active_false(self):
        self.assertEqual(run([introspect("nope")])[0], {"active": False})

    def test_revoked_token_hides_metadata(self):
        events = [
            authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb"),
            {"action": "revoke", "now": 200, "client_id": "srv", "client_secret": "s3cret", "token": "at_1"},
            introspect("at_1", now=210),
        ]
        evs = run(events)
        self.assertEqual(evs[3], {"active": False})

    def test_expired_token_hides_metadata(self):
        events = [authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
                  token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb"),
                  introspect("at_1", now=10_000)]
        self.assertEqual(run(events)[2], {"active": False})

    def test_active_token_metadata(self):
        events = [authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
                  token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb"),
                  introspect("at_1", now=200)]
        rep = run(events)[2]
        self.assertTrue(rep["active"])
        self.assertEqual(rep["client_id"], "srv")
        self.assertEqual(rep["user_id"], "u1")
        self.assertEqual(rep["token_type"], "access_token")


class RevocationTest(unittest.TestCase):
    def _base(self):
        return [
            authorize(client_id="srv", redirect_uri="https://srv.example/cb"),
            token(client_id="srv", client_secret="s3cret", code="code_1", redirect_uri="https://srv.example/cb"),
        ]

    def test_revoking_foreign_token_is_indistinguishable(self):
        evs = run(self._base() + [
            {"action": "revoke", "now": 200, "client_id": "other", "client_secret": "other-secret", "token": "at_1"},
            introspect("at_1", now=210),
        ])
        self.assertEqual(evs[2], {"ok": True, "revoked": False})
        # The other client must not have been able to revoke it.
        self.assertTrue(evs[3]["active"])

    def test_unknown_token_revoke_returns_false(self):
        evs = run([{"action": "revoke", "now": 100, "client_id": "srv", "client_secret": "s3cret", "token": "ghost"}])
        self.assertEqual(evs[0], {"ok": True, "revoked": False})

    def test_revoke_requires_client_authentication(self):
        evs = run([{"action": "revoke", "now": 100, "client_id": "srv", "client_secret": "nope", "token": "at_1"}])
        self.assertEqual(evs[0]["error"], "invalid_client")

    def test_revoking_refresh_revokes_family(self):
        evs = run(self._base() + [
            {"action": "revoke", "now": 200, "client_id": "srv", "client_secret": "s3cret", "token": "rt_1"},
            introspect("at_1", now=210),
            introspect("rt_1", now=210),
            token(client_id="srv", client_secret="s3cret", grant_type="refresh_token", refresh_token="rt_1", now=220),
        ])
        self.assertEqual(evs[2], {"ok": True, "revoked": True})
        self.assertEqual(evs[3], {"active": False})
        self.assertEqual(evs[4], {"active": False})
        self.assertEqual(evs[5]["error"], "invalid_grant")

    def test_public_client_can_revoke_own_token(self):
        evs = run([
            authorize(),
            token(code="code_1", redirect_uri="https://spa.example/cb"),
            {"action": "revoke", "now": 200, "client_id": "spa", "token": "at_1"},
        ], clients=[dict(PUBLIC, require_pkce=False)])
        self.assertEqual(evs[2], {"ok": True, "revoked": True})


class SchemaTest(unittest.TestCase):
    def test_case_schema(self):
        with self.assertRaises(OAuthSchemaError):
            evaluate_case({"name": "", "operations": []})
        with self.assertRaises(OAuthSchemaError):
            evaluate_case({"name": "x", "operations": []})
        with self.assertRaises(OAuthSchemaError):
            evaluate_case({"name": "x", "operations": [{"op": "nope"}]})

    def test_event_now_must_be_int(self):
        with self.assertRaises(OAuthSchemaError):
            run([{"action": "introspect", "now": 1.5, "token": "x"}])

    def test_unknown_action(self):
        with self.assertRaises(OAuthSchemaError):
            run([{"action": "bogus", "now": 1}])

    def test_bool_now_rejected(self):
        with self.assertRaises(OAuthSchemaError):
            run([{"action": "introspect", "now": True, "token": "x"}])


if __name__ == "__main__":
    unittest.main()
