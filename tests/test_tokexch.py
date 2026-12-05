import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from tokexch import ExchangeError, evaluate_case
from tokexch_check import main

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
TARGET = "https://api.example.com"
OTHER_TARGET = "urn:svc:ledger"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def make_token(sub, scope, iat=0, exp=10000, act=None, may_act=None):
    token = {"sub": sub, "scope": scope, "iat": iat, "exp": exp}
    if act is not None:
        token["act"] = act
    if may_act is not None:
        token["may_act"] = may_act
    return token


def make_case(tokens, requests, targets=(TARGET,), depth=3, lifetime=3600, name="inline"):
    return {
        "name": name,
        "policy": {"targets": list(targets), "max_chain_depth": depth, "lifetime": lifetime},
        "tokens": tokens,
        "requests": requests,
    }


def run(tokens, requests, **kwargs):
    return evaluate_case(make_case(tokens, requests, **kwargs))["results"]


def denial(result):
    return result["ok"] is False and result["token"] is None and result["error"]


class ImpersonationTest(unittest.TestCase):
    def test_basic_exchange(self):
        rep = load("basic_tokexch.json")
        self.assertEqual([r["error"] for r in rep["results"]], [None, "invalid_scope", "invalid_target", None, None])
        first = rep["results"][0]["token"]
        self.assertEqual((first["id"], first["sub"], first["scope"], first["exp"]), ("issued-1", "alice", "orders:read", 3700))
        self.assertEqual(rep["issued"], 3)

    def test_audience_sorted(self):
        rep = load("basic_tokexch.json")
        self.assertEqual(rep["results"][4]["token"]["aud"], ["https://billing.example.com", "https://orders.example.com"])
        self.assertIsNone(rep["results"][3]["token"]["aud"])

    def test_schema_rejects_reserved_id(self):
        with self.assertRaises(ExchangeError):
            evaluate_case({"name": "t", "policy": {"targets": ["a"]},
                           "tokens": {"issued-1": {"sub": "x", "scope": "", "iat": 0, "exp": 1}},
                           "requests": [{"subject_token": "issued-1", "now": 0}]})

    def test_expired_token_is_rejected(self):
        # The old engine kept minting tokens past exp; validity is [iat, exp).
        tokens = {"bob": make_token("bob", "billing:read", iat=100, exp=2000)}
        results = run(tokens, [
            {"subject_token": "bob", "now": 1999},
            {"subject_token": "bob", "now": 2000},
            {"subject_token": "bob", "now": 5000},
            {"subject_token": "bob", "now": 99},
        ])
        self.assertTrue(results[0]["ok"])
        self.assertEqual([denial(r) for r in results[1:]], ["invalid_grant", "invalid_grant", "invalid_grant"])

    def test_expiry_is_capped_by_subject_token(self):
        tokens = {"bob": make_token("bob", "billing:read", iat=0, exp=2000)}
        results = run(tokens, [{"subject_token": "bob", "now": 1500}], lifetime=3600)
        self.assertEqual(results[0]["token"]["exp"], 2000)
        self.assertEqual(results[0]["token"]["iat"], 1500)

    def test_token_carrying_act_cannot_be_impersonated(self):
        tokens = {"delegated": make_token("alice", "orders:read",
                                          act={"sub": "svc-gateway", "act": None})}
        results = run(tokens, [{"subject_token": "delegated", "now": 100}])
        self.assertEqual(denial(results[0]), "invalid_grant")
        self.assertEqual(results[0]["mode"], "impersonation")

    def test_unknown_subject_is_invalid_request(self):
        results = run({"bob": make_token("bob", "a")}, [{"subject_token": "ghost", "now": 100}])
        self.assertEqual(denial(results[0]), "invalid_request")

    def test_scope_outside_subject_is_invalid_scope(self):
        tokens = {"bob": make_token("bob", "orders:read")}
        results = run(tokens, [
            {"subject_token": "bob", "now": 1, "scope": "orders:admin"},
            {"subject_token": "bob", "now": 1, "scope": ""},
            {"subject_token": "bob", "now": 1, "scope": "orders:read orders:admin"},
        ])
        self.assertEqual([denial(r) for r in results], ["invalid_scope", "invalid_scope", "invalid_scope"])

    def test_scope_narrowing_succeeds_and_sorts(self):
        tokens = {"bob": make_token("bob", "zebra alpha mango")}
        results = run(tokens, [{"subject_token": "bob", "now": 1, "scope": "mango alpha alpha"}])
        self.assertEqual(results[0]["token"]["scope"], "alpha mango")

    def test_target_restriction(self):
        tokens = {"bob": make_token("bob", "orders:read")}
        results = run(tokens, [
            {"subject_token": "bob", "now": 1, "audience": ["https://evil.example.com"]},
            {"subject_token": "bob", "now": 1, "resource": ["https://evil.example.com"]},
            {"subject_token": "bob", "now": 1, "audience": [TARGET]},
        ])
        self.assertEqual(denial(results[0]), "invalid_target")
        self.assertEqual(denial(results[1]), "invalid_target")
        self.assertTrue(results[2]["ok"])


class DelegationTest(unittest.TestCase):
    def setUp(self):
        self.tokens = {
            "alice": make_token("alice", "orders:read orders:write profile", exp=5000,
                                may_act={"sub": "svc-gateway"}),
            "gateway": make_token("svc-gateway", "orders:read orders:write", exp=3000),
            "batch": make_token("svc-batch", "orders:read", exp=9000),
        }

    def test_basic_delegation_builds_act_claim(self):
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "gateway", "now": 100,
             "audience": [TARGET]}])
        result = results[0]
        self.assertTrue(result["ok"])
        token = result["token"]
        self.assertEqual(result["mode"], "delegation")
        self.assertEqual(token["sub"], "alice")
        self.assertEqual(token["act"], {"sub": "svc-gateway", "act": None})
        self.assertNotIn("may_act", token)

    def test_may_act_denies_unauthorized_actor(self):
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "batch", "now": 100}])
        self.assertEqual(denial(results[0]), "unauthorized_client")

    def test_without_may_act_any_live_actor_is_allowed(self):
        tokens = {"alice": make_token("alice", "orders:read", exp=5000),
                  "batch": self.tokens["batch"]}
        results = run(tokens, [{"subject_token": "alice", "actor_token": "batch", "now": 100}])
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["token"]["act"]["sub"], "svc-batch")

    def test_expired_subject_and_actor_are_invalid_grant(self):
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "gateway", "now": 5000},
            {"subject_token": "alice", "actor_token": "gateway", "now": 3000},
        ])
        # now == subject exp; now == actor exp: the half-open window is shut.
        self.assertEqual([denial(r) for r in results], ["invalid_grant", "invalid_grant"])

    def test_unknown_actor_is_invalid_request(self):
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "ghost", "now": 100}])
        self.assertEqual(denial(results[0]), "invalid_request")

    def test_chain_depth_limit(self):
        # depth 1: a first hop is fine, a second hop on the issued token is not.
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "gateway", "now": 100},
            {"subject_token": "issued-1", "actor_token": "batch", "now": 200},
        ], depth=1)
        self.assertTrue(results[0]["ok"])
        self.assertEqual(denial(results[1]), "invalid_grant")

    def test_chain_depth_three_hops_then_rejected(self):
        tokens = dict(self.tokens)
        tokens["ledger"] = make_token("svc-ledger", "orders:read", exp=9000)
        results = run(tokens, [
            {"subject_token": "alice", "actor_token": "gateway", "now": 100},
            {"subject_token": "issued-1", "actor_token": "batch", "now": 200},
            {"subject_token": "issued-2", "actor_token": "ledger", "now": 300},
        ], depth=2)
        self.assertTrue(results[0]["ok"])
        self.assertTrue(results[1]["ok"])
        self.assertEqual(denial(results[2]), "invalid_grant")
        # Outer actor wraps the existing chain; identities stay unique.
        self.assertEqual(results[1]["token"]["act"],
                         {"sub": "svc-batch",
                          "act": {"sub": "svc-gateway", "act": None}})

    def test_duplicate_actor_in_chain_is_invalid_grant(self):
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "gateway", "now": 100},
            {"subject_token": "issued-1", "actor_token": "gateway", "now": 200},
        ])
        self.assertTrue(results[0]["ok"])
        self.assertEqual(denial(results[1]), "invalid_grant")

    def test_actor_equal_to_subject_is_invalid_grant(self):
        tokens = {"alice": make_token("alice", "orders:read", exp=5000),
                  "alice2": make_token("alice", "orders:read", exp=5000)}
        results = run(tokens, [
            {"subject_token": "alice", "actor_token": "alice2", "now": 100}])
        self.assertEqual(denial(results[0]), "invalid_grant")

    def test_scope_is_intersection_then_requested_narrowing(self):
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "gateway", "now": 100,
             "scope": "orders:read"},
            {"subject_token": "alice", "actor_token": "gateway", "now": 100,
             "scope": "profile"},
            {"subject_token": "alice", "actor_token": "gateway", "now": 100},
        ])
        self.assertEqual(results[0]["token"]["scope"], "orders:read")
        # profile belongs only to the subject; the intersection lacks it.
        self.assertEqual(denial(results[1]), "invalid_scope")
        # No requested scope: the whole intersection is granted, sorted.
        self.assertEqual(results[2]["token"]["scope"], "orders:read orders:write")

    def test_empty_intersection_is_invalid_scope(self):
        tokens = {"alice": make_token("alice", "profile", exp=5000),
                  "batch": make_token("svc-batch", "orders:read", exp=9000)}
        results = run(tokens, [
            {"subject_token": "alice", "actor_token": "batch", "now": 100}])
        self.assertEqual(denial(results[0]), "invalid_scope")

    def test_audience_and_resource_merge_into_aud(self):
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "gateway", "now": 100,
             "audience": [OTHER_TARGET], "resource": [TARGET]}],
            targets=(TARGET, OTHER_TARGET))
        token = results[0]["token"]
        self.assertEqual(token["aud"], [TARGET, OTHER_TARGET])

    def test_expiry_takes_minimum_of_both_tokens_and_lifetime(self):
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "gateway", "now": 2500}],
            lifetime=900)
        # gateway expires at 3000, which is earlier than now + 900 = 3400.
        self.assertEqual(results[0]["token"]["exp"], 3000)

    def test_authorization_precedes_target_and_scope(self):
        # may_act violation must surface even though the target and scope are
        # also wrong; the README fixes the decision order.
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "batch", "now": 100,
             "audience": ["https://evil.example.com"], "scope": "no:such"}])
        self.assertEqual(denial(results[0]), "unauthorized_client")
        # A permitted actor then hits the target check before the scope check.
        results = run(self.tokens, [
            {"subject_token": "alice", "actor_token": "gateway", "now": 100,
             "audience": ["https://evil.example.com"], "scope": "no:such"}])
        self.assertEqual(denial(results[0]), "invalid_target")

    def test_issued_delegated_token_is_reusable_and_drops_may_act(self):
        tokens = dict(self.tokens)
        tokens["ledger"] = make_token("svc-ledger", "orders:read", exp=9000)
        results = run(tokens, [
            {"subject_token": "alice", "actor_token": "gateway", "now": 100},
            # alice's may_act only names gateway, but the issued token carries
            # no may_act, so ledger may continue the chain.
            {"subject_token": "issued-1", "actor_token": "ledger", "now": 200},
        ])
        self.assertTrue(results[0]["ok"])
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["token"]["act"]["sub"], "svc-ledger")


class StrictFixtureTest(unittest.TestCase):
    def test_full_sequence_modes_and_errors(self):
        rep = load("strict_tokexch.json")
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["issued"], 4)
        modes = [r["mode"] for r in rep["results"]]
        self.assertEqual(modes, [
            "delegation", "delegation", "delegation", "delegation", "delegation",
            "impersonation", "impersonation", "impersonation", "impersonation",
            "impersonation", "delegation", "impersonation",
        ])
        self.assertEqual([r["error"] for r in rep["results"]], [
            None, "unauthorized_client", None, "invalid_grant", "invalid_grant",
            "invalid_grant", "invalid_grant", None, "invalid_target", None,
            "invalid_scope", "invalid_request",
        ])

    def test_nested_act_chain_and_expiry_ceiling(self):
        rep = load("strict_tokexch.json")
        first = rep["results"][0]["token"]
        second = rep["results"][2]["token"]
        self.assertEqual(first["act"], {"sub": "svc-gateway", "act": None})
        self.assertEqual(first["exp"], 3000)  # gateway expires before now + 900
        self.assertEqual(second["act"], {
            "sub": "svc-ledger",
            "act": {"sub": "svc-gateway", "act": None},
        })
        self.assertEqual(second["scope"], "orders:read")
        self.assertEqual(second["aud"], ["urn:svc:ledger"])
        self.assertNotIn("may_act", second)


class SchemaValidationTest(unittest.TestCase):
    def base(self):
        return {"name": "t", "policy": {"targets": ["a"]},
                "tokens": {"t1": {"sub": "x", "scope": "", "iat": 0, "exp": 1}},
                "requests": [{"subject_token": "t1", "now": 0}]}

    def test_act_claim_structure(self):
        for bad_act in ("gateway", {}, {"sub": ""}, {"sub": "g", "act": {"sub": ""}}):
            doc = self.base()
            doc["tokens"]["t1"]["act"] = bad_act
            with self.assertRaises(ExchangeError):
                evaluate_case(doc)

    def test_may_act_structure(self):
        for bad_may_act in ("gateway", {}, {"sub": ""}):
            doc = self.base()
            doc["tokens"]["t1"]["may_act"] = bad_may_act
            with self.assertRaises(ExchangeError):
                evaluate_case(doc)

    def test_policy_bounds(self):
        for depth in (0, 9, "2", True):
            doc = self.base()
            doc["policy"]["max_chain_depth"] = depth
            with self.assertRaises(ExchangeError):
                evaluate_case(doc)
        for lifetime in (0, -1, 1.5):
            doc = self.base()
            doc["policy"]["lifetime"] = lifetime
            with self.assertRaises(ExchangeError):
                evaluate_case(doc)

    def test_request_field_types(self):
        for patch in (
                {"subject_token": ""},
                {"now": -1},
                {"now": "1"},
                {"actor_token": ""},
                {"audience": []},
                {"audience": ["ok", ""]},
                {"resource": ["ok", 3]},
                {"scope": 5},
        ):
            doc = self.base()
            doc["requests"][0].update(patch)
            with self.assertRaises(ExchangeError):
                evaluate_case(doc)

    def test_token_window_and_id_rules(self):
        doc = self.base()
        doc["tokens"]["t1"]["exp"] = 0
        with self.assertRaises(ExchangeError):
            evaluate_case(doc)
        doc = self.base()
        doc["tokens"][""] = doc["tokens"].pop("t1")
        with self.assertRaises(ExchangeError):
            evaluate_case(doc)


class CommandLineTest(unittest.TestCase):
    def test_exit_codes_are_offline(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([str(FIXTURES / "basic_tokexch.json")]), 0)

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write("{not json")
            broken = handle.name
        try:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main([broken]), 1)
        finally:
            Path(broken).unlink()

        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([]), 2)


if __name__ == "__main__":
    unittest.main()
