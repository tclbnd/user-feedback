"""Unit tests for the toolacl RBAC sandbox, parameter guard, approvals and audit chain.

Covers every key security boundary from the README contract:

* segmented tool wildcard matching and invalid-placement rejection;
* pure-POSIX normalization and segment-safe prefix containment;
* enum / regex / URL-domain / path-prefix parameter sandbox;
* deny > approval > allow > default-deny arbitration;
* approval lifecycle with SoD, role authorization, TTL and single-use replay;
* SHA-256 hash-chain verification and first-bad-index localization;
* the shipped ``strict_acl.json`` acceptance scenario and the CLI entry point.
"""
import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from toolacl import (  # noqa: E402
    GENESIS_HASH,
    ToolAclError,
    ToolSandbox,
    evaluate_case,
    evaluate_policy,
    match_tool_pattern,
    normalize_posix_path,
    validate_params,
    verify_audit_chain,
)
from toolacl.engine import PAYLOAD_FIELDS, compute_entry_hash  # noqa: E402

FIXTURES = ROOT / "fixtures"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def strict_config():
    """Return the agents/tools/policies of fixtures/strict_acl.json."""
    case = json.loads((FIXTURES / "strict_acl.json").read_text(encoding="utf-8"))
    return case["agents"], case["tools"], case["policies"]


def approval_sandbox(ttl=300, approver_roles=("approver",)):
    """A focused sandbox with one high-risk tool behind an approval policy."""
    agents = {
        "requester": {"roles": ["ops"]},
        "boss": {"roles": ["approver"]},
        "intruder": {"roles": ["viewer"]},
        "multi_role": {"roles": ["ops", "approver"]},
    }
    tools = {
        "db.danger": {"risk": "high", "param_rules": {}},
        "db.locked": {
            "risk": "high",
            "param_rules": {
                "mode": {"required": True, "enum": ["read", "migrate"]},
            },
        },
    }
    policies = [
        {
            "id": "need_approval",
            "effect": "require_approval",
            "roles": ["ops"],
            "tools": ["db.*"],
            "risks": ["high"],
            "approver_roles": list(approver_roles),
            "approval_ttl_sec": ttl,
        }
    ]
    return ToolSandbox(agents, tools, policies)


def minimal_case(**patch):
    case = {
        "name": "minimal",
        "agents": {"a": {"roles": ["ops"]}},
        "tools": {"t": {"risk": "low"}},
        "policies": [
            {"id": "p1", "effect": "allow", "roles": ["ops"], "tools": ["t"]}
        ],
        "operations": [
            {"op": "invoke", "now": 1, "agent_id": "a", "tool": "t",
             "action": "read", "params": {}}
        ],
    }
    case.update(patch)
    return case


# ---------------------------------------------------------------------------
# Original smoke tests (kept from the initial snapshot)
# ---------------------------------------------------------------------------

class BasicToolAclTest(unittest.TestCase):
    def test_basic_allow_and_chain(self):
        case = json.loads((ROOT / "fixtures/basic_acl.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["decision"], "allow")
        self.assertEqual(r[0]["deciding_rule"], "p_allow_read")
        self.assertEqual(r[0]["audit_seq"], 0)
        self.assertEqual(len(r[0]["entry_hash"]), 64)

    def test_basic_verify_chain(self):
        case = json.loads((ROOT / "fixtures/basic_acl.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertTrue(r1["valid"])
        self.assertEqual(r1["checked"], 1)


# ---------------------------------------------------------------------------
# 1. Segmented tool wildcard matching
# ---------------------------------------------------------------------------

class ToolPatternTest(unittest.TestCase):
    def test_global_star_matches_everything(self):
        self.assertTrue(match_tool_pattern("*", "fs.read"))
        self.assertTrue(match_tool_pattern("*", "anything.at.all"))

    def test_exact_match(self):
        self.assertTrue(match_tool_pattern("fs.read", "fs.read"))
        self.assertFalse(match_tool_pattern("fs.read", "fs.write"))

    def test_segment_wildcard_is_segment_boundary_safe(self):
        self.assertTrue(match_tool_pattern("db.*", "db.query"))
        self.assertTrue(match_tool_pattern("db.*", "db.admin.drop"))
        # Bare namespace is not matched (wildcard needs a trailing segment).
        self.assertFalse(match_tool_pattern("db.*", "db"))
        # Sibling namespace with shared prefix must not collide.
        self.assertFalse(match_tool_pattern("db.*", "db2.query"))
        self.assertFalse(match_tool_pattern("db.*", "other.query"))

    def test_multi_segment_namespace_wildcard(self):
        self.assertTrue(match_tool_pattern("a.b.*", "a.b.c"))
        self.assertTrue(match_tool_pattern("a.b.*", "a.b.c.d"))
        self.assertFalse(match_tool_pattern("a.b.*", "a.b"))
        self.assertFalse(match_tool_pattern("a.b.*", "a.b2.c"))

    def test_invalid_wildcard_placement_raises(self):
        bad_patterns = [
            "", "db*", "db*.*", "*db", "db.*.x", "*.example.com",
            "db..*", ".db", "db.", "a.*.b", "db.*x",
        ]
        for pattern in bad_patterns:
            with self.subTest(pattern=pattern):
                with self.assertRaises(ToolAclError):
                    match_tool_pattern(pattern, "db.query")

    def test_invalid_pattern_inside_policy_makes_case_invalid(self):
        case = minimal_case(
            policies=[{"id": "bad", "effect": "allow", "roles": ["ops"],
                       "tools": ["db*"]}]
        )
        report = evaluate_case(case)
        self.assertFalse(report["valid"])
        self.assertIn("wildcard", report["error"])


# ---------------------------------------------------------------------------
# 2. Pure POSIX path normalization and prefix anti-collision
# ---------------------------------------------------------------------------

class PosixPathGuardTest(unittest.TestCase):
    def test_normalizes_lexical_traversal_and_dot(self):
        self.assertEqual(
            normalize_posix_path("/data/app/../secret/key"), "/data/secret/key"
        )
        self.assertEqual(normalize_posix_path("/data/app/./x"), "/data/app/x")
        self.assertEqual(normalize_posix_path("/data/app/"), "/data/app")
        self.assertEqual(normalize_posix_path("/"), "/")

    def test_collapses_repeated_leading_slashes(self):
        self.assertEqual(normalize_posix_path("//data/app"), "/data/app")
        self.assertEqual(
            normalize_posix_path("//data/app/../x"), "/data/x"
        )
        self.assertEqual(normalize_posix_path("///data//app/./x"), "/data/app/x")

    def test_rejects_non_posix_or_malformed_paths(self):
        for bad in ["data/app", "relative/path", "/data\\app", "/data\x00/x",
                    "", None, 123, object()]:
            with self.subTest(path=bad):
                with self.assertRaises(ToolAclError):
                    normalize_posix_path(bad)

    def test_prefix_boundary_blocks_sibling_collision(self):
        cfg = {"param_rules": {"path": {"posix_path_prefixes": ["/data/app"]}}}
        # Exactly the base and genuine descendants pass.
        for ok in ["/data/app", "/data/app/", "/data/app/report.txt",
                   "/data/app/a/b/c"]:
            with self.subTest(ok=ok):
                self.assertEqual(validate_params(cfg, {"path": ok}), [])
        # Sibling directory sharing the string prefix must be rejected.
        self.assertEqual(
            validate_params(cfg, {"path": "/data/app2/secret.csv"}),
            ["path:path_prefix"],
        )
        # Traversal that escapes the base is rejected after normalization.
        self.assertEqual(
            validate_params(cfg, {"path": "/data/app/../secret/key"}),
            ["path:path_prefix"],
        )
        self.assertEqual(
            validate_params(cfg, {"path": "/data/app/../../etc/passwd"}),
            ["path:path_prefix"],
        )
        self.assertEqual(
            validate_params(cfg, {"path": "/data/other"}),
            ["path:path_prefix"],
        )

    def test_root_prefix_allows_every_absolute_path(self):
        cfg = {"param_rules": {"path": {"posix_path_prefixes": ["/"]}}}
        self.assertEqual(validate_params(cfg, {"path": "/anything/here"}), [])

    def test_backslash_and_nul_are_path_prefix_violations(self):
        cfg = {"param_rules": {"path": {"posix_path_prefixes": ["/data/app"]}}}
        self.assertEqual(
            validate_params(cfg, {"path": "/data/app\\..\\x"}),
            ["path:path_prefix"],
        )
        self.assertEqual(
            validate_params(cfg, {"path": "/data/app\x00x"}),
            ["path:path_prefix"],
        )

    def test_prefix_list_entries_are_normalized(self):
        cfg = {"param_rules": {
            "path": {"posix_path_prefixes": ["//data/app/"]}
        }}
        self.assertEqual(validate_params(cfg, {"path": "/data/app/x"}), [])
        self.assertEqual(
            validate_params(cfg, {"path": "/data/app2/x"}),
            ["path:path_prefix"],
        )


# ---------------------------------------------------------------------------
# 3. Parameter sandbox: enum / regex / domain / unknown params
# ---------------------------------------------------------------------------

class ParamSandboxTest(unittest.TestCase):
    def test_required_missing_records_code(self):
        cfg = {"param_rules": {"p": {"required": True}}}
        self.assertEqual(validate_params(cfg, {}), ["p:required"])

    def test_optional_omitted_skips_remaining_rules(self):
        cfg = {"param_rules": {"p": {"regex": "^x$", "enum": ["x"]}}}
        self.assertEqual(validate_params(cfg, {}), [])

    def test_enum_strict_type_equality(self):
        cfg = {"param_rules": {"m": {"enum": [1, 2]}}}
        # bool is an int subclass but must not compare equal for enum.
        self.assertEqual(validate_params(cfg, {"m": True}), ["m:enum"])
        self.assertEqual(validate_params(cfg, {"m": False}), ["m:enum"])
        self.assertEqual(validate_params(cfg, {"m": 1}), [])
        self.assertEqual(validate_params(cfg, {"m": 2.0}), ["m:enum"])
        bool_cfg = {"param_rules": {"b": {"enum": [True, False]}}}
        self.assertEqual(validate_params(bool_cfg, {"b": True}), [])
        str_cfg = {"param_rules": {"m": {"enum": ["read", "migrate"]}}}
        self.assertEqual(validate_params(str_cfg, {"m": "read"}), [])
        self.assertEqual(validate_params(str_cfg, {"m": "write"}), ["m:enum"])

    def test_regex_uses_fullmatch(self):
        cfg = {"param_rules": {"table": {"regex": "^[a-z_]{3,20}$"}}}
        self.assertEqual(validate_params(cfg, {"table": "orders"}), [])
        self.assertEqual(validate_params(cfg, {"table": "ab"}), ["table:regex"])
        self.assertEqual(validate_params(cfg, {"table": "orders!"}), ["table:regex"])
        self.assertEqual(validate_params(cfg, {"table": "order_1"}), ["table:regex"])
        self.assertEqual(validate_params(cfg, {"table": 123}), ["table:regex"])

    def test_domain_allow_list_accepts(self):
        cfg = {"param_rules": {"url": {
            "allowed_domains": ["api.example.com", "*.trusted.org"]
        }}}
        ok_urls = [
            "https://api.example.com/v1",
            "http://api.example.com",
            "https://API.Example.COM/x",          # hostname case-insensitive
            "https://api.example.com:8443/path",  # port is stripped
            "https://x.trusted.org",
            "https://a.b.trusted.org/p?q=1",     # multi-level subdomain
        ]
        for url in ok_urls:
            with self.subTest(url=url):
                self.assertEqual(validate_params(cfg, {"url": url}), [])

    def test_domain_allow_list_rejects_spoofing(self):
        cfg = {"param_rules": {"url": {
            "allowed_domains": ["api.example.com", "*.trusted.org"]
        }}}
        bad_urls = [
            # userinfo confusion: look like the allow-listed host but the
            # real authority is evil.com.
            "https://api.example.com@evil.com/v1",
            "https://user:pass@api.example.com",
            "https://evil.com",
            "https://example.com",          # exact entry is api.example.com
            "https://trusted.org",          # wildcard never matches bare base
            "https://badexample.com",       # suffix collision
            "https://eviltrusted.org",      # missing dot boundary
            "ftp://api.example.com/x",      # wrong scheme
            "api.example.com",              # no scheme
            "not-a-url",
            "https://",
            "https://api.example.com.evil.com",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                self.assertEqual(
                    validate_params(cfg, {"url": url}), ["url:domain"]
                )

    def test_deny_unknown_params(self):
        cfg = {
            "deny_unknown_params": True,
            "param_rules": {
                "path": {"required": True,
                         "posix_path_prefixes": ["/data/app"]}
            },
        }
        violations = validate_params(
            cfg, {"path": "/data/app/x", "evil": 1, "extra": "y"}
        )
        self.assertEqual(violations, ["evil:unknown_param", "extra:unknown_param"])

    def test_violations_are_sorted(self):
        cfg = {"param_rules": {
            "z": {"regex": "^z$"},
            "a": {"enum": [1, 2]},
        }}
        violations = validate_params(cfg, {"z": "ZZ", "a": "nope"})
        self.assertEqual(violations, ["a:enum", "z:regex"])

    def test_invalid_regex_is_config_error(self):
        cfg = {"param_rules": {"p": {"regex": "([a-z]"}}}
        with self.assertRaises(ToolAclError):
            validate_params(cfg, {"p": "x"})


# ---------------------------------------------------------------------------
# 4. Policy arbitration precedence and matching dimensions
# ---------------------------------------------------------------------------

class PolicyArbitrationTest(unittest.TestCase):
    def test_deny_overrides_approval_and_allow(self):
        policies = [
            {"id": "allow_all", "effect": "allow", "roles": ["*"], "tools": ["*"]},
            {"id": "deny_drop", "effect": "deny", "roles": ["*"],
             "tools": ["db.drop"]},
            {"id": "approve_critical", "effect": "require_approval",
             "roles": ["ops"], "tools": ["db.*"], "risks": ["critical"]},
        ]
        result = evaluate_policy(
            ["ops"], "db.drop", {"risk": "critical"}, "drop", policies
        )
        self.assertEqual(result["effect"], "deny")
        self.assertEqual(result["reason"], "explicit_deny")
        self.assertEqual(result["deciding_rule"], "deny_drop")
        self.assertEqual(
            result["matched_rules"],
            ["allow_all", "deny_drop", "approve_critical"],
        )
        self.assertIsNone(result["approval_rule"])

    def test_first_matching_deny_rule_is_recorded(self):
        policies = [
            {"id": "d1", "effect": "deny", "roles": ["*"], "tools": ["*"]},
            {"id": "d2", "effect": "deny", "roles": ["*"], "tools": ["*"]},
        ]
        result = evaluate_policy(["a"], "t", {"risk": "low"}, "x", policies)
        self.assertEqual(result["deciding_rule"], "d1")
        self.assertEqual(result["matched_rules"], ["d1", "d2"])

    def test_approval_precedes_allow_regardless_of_list_order(self):
        policies = [
            {"id": "allow_db", "effect": "allow", "roles": ["ops"],
             "tools": ["db.*"]},
            {"id": "approve_high", "effect": "require_approval",
             "roles": ["ops"], "tools": ["db.*"], "risks": ["high"]},
        ]
        result = evaluate_policy(
            ["ops"], "db.query", {"risk": "high"}, "run", policies
        )
        self.assertEqual(result["effect"], "require_approval")
        self.assertEqual(result["reason"], "require_approval")
        self.assertEqual(result["deciding_rule"], "approve_high")
        self.assertIs(result["approval_rule"], policies[1])

    def test_explicit_allow(self):
        policies = [
            {"id": "p_read", "effect": "allow", "roles": ["analyst"],
             "tools": ["fs.read"], "actions": ["read"]}
        ]
        result = evaluate_policy(
            ["analyst"], "fs.read", {"risk": "low"}, "read", policies
        )
        self.assertEqual(result["effect"], "allow")
        self.assertEqual(result["reason"], "explicit_allow")
        self.assertEqual(result["deciding_rule"], "p_read")

    def test_default_deny_when_nothing_matches(self):
        result = evaluate_policy(
            ["viewer"], "fs.read", {"risk": "low"}, "read", []
        )
        self.assertEqual(result["effect"], "deny")
        self.assertEqual(result["reason"], "default_deny")
        self.assertIsNone(result["deciding_rule"])
        self.assertEqual(result["matched_rules"], [])

    def test_action_dimension(self):
        policies = [
            {"id": "p", "effect": "allow", "roles": ["ops"],
             "tools": ["db.*"], "actions": ["read"]}
        ]
        self.assertEqual(
            evaluate_policy(["ops"], "db.query", {"risk": "low"}, "read", policies)["effect"],
            "allow",
        )
        result = evaluate_policy(
            ["ops"], "db.query", {"risk": "low"}, "drop", policies
        )
        self.assertEqual(result["reason"], "default_deny")

    def test_risk_dimension(self):
        policies = [
            {"id": "p", "effect": "allow", "roles": ["ops"],
             "tools": ["db.*"], "risks": ["low"]}
        ]
        self.assertEqual(
            evaluate_policy(["ops"], "db.query", {"risk": "low"}, "run", policies)["effect"],
            "allow",
        )
        result = evaluate_policy(
            ["ops"], "db.query", {"risk": "high"}, "run", policies
        )
        self.assertEqual(result["reason"], "default_deny")

    def test_role_wildcard_and_intersection(self):
        wildcard = [
            {"id": "p", "effect": "allow", "roles": ["*"], "tools": ["*"]}
        ]
        self.assertEqual(
            evaluate_policy(["any-role"], "x.y", {"risk": "low"}, "a", wildcard)["effect"],
            "allow",
        )
        scoped = [
            {"id": "p2", "effect": "allow", "roles": ["admin"], "tools": ["*"]}
        ]
        self.assertEqual(
            evaluate_policy(["ops", "admin"], "x", {"risk": "low"}, "a", scoped)["effect"],
            "allow",
        )
        self.assertEqual(
            evaluate_policy(["ops"], "x", {"risk": "low"}, "a", scoped)["reason"],
            "default_deny",
        )

    def test_deny_short_circuits_before_parameter_violations(self):
        # db.drop is denied outright; even with invalid params the reason is
        # explicit_deny and no parameter code is produced by the engine.
        agents, tools, policies = strict_config()
        sb = ToolSandbox(agents, tools, policies)
        out = sb.invoke(
            10, "agent_ops", "db.drop", "drop", {"table": "BAD TABLE!"}
        )
        self.assertEqual(out["decision"], "deny")
        self.assertEqual(out["reason"], "explicit_deny")
        self.assertEqual(out["violations"], [])
        self.assertIsNone(out["approval_id"])


# ---------------------------------------------------------------------------
# 5. Approval lifecycle: SoD, role auth, TTL, single-use redemption
# ---------------------------------------------------------------------------

class ApprovalLifecycleTest(unittest.TestCase):
    def test_full_happy_path_with_sod_and_auth_gates(self):
        sb = approval_sandbox()
        created = sb.invoke(0, "requester", "db.danger", "run", {})
        self.assertEqual(created["decision"], "pending_approval")
        self.assertEqual(created["approval_id"], "apr-0001")
        self.assertEqual(created["expires_at"], 300)
        self.assertEqual(created["audit_seq"], 0)
        ticket = sb.approvals["apr-0001"]
        self.assertEqual(ticket["status"], "pending")
        self.assertFalse(ticket["executed"])

        # SoD: the requester itself holds the approver role but may not
        # self-approve; the ticket must remain pending and unconsumed.
        sod = sb.decide_approval(10, "apr-0001", "requester", "approve", "self")
        self.assertFalse(sod["ok"])
        self.assertEqual(sod["error_code"], "sod_violation")
        self.assertEqual(sb.approvals["apr-0001"]["status"], "pending")

        # Role authorization: a viewer cannot approve.
        unauth = sb.decide_approval(20, "apr-0001", "intruder", "approve")
        self.assertFalse(unauth["ok"])
        self.assertEqual(unauth["error_code"], "approver_unauthorized")
        self.assertEqual(sb.approvals["apr-0001"]["status"], "pending")

        # Unknown approver is treated as unauthorized.
        ghost = sb.decide_approval(21, "apr-0001", "ghost", "approve")
        self.assertEqual(ghost["error_code"], "approver_unauthorized")

        # A different, role-authorized approver closes the ticket.
        approved = sb.decide_approval(30, "apr-0001", "boss", "approve", "verified")
        self.assertTrue(approved["ok"])
        self.assertEqual(approved["status"], "approved")
        self.assertIsNone(approved["error_code"])
        self.assertEqual(sb.approvals["apr-0001"]["decided_by"], "boss")

        # Replay of the decision is rejected.
        replay_decide = sb.decide_approval(40, "apr-0001", "boss", "approve")
        self.assertEqual(replay_decide["error_code"], "approval_already_consumed")

        # Only the original requester may execute.
        mismatch = sb.execute_approved(50, "apr-0001", "boss")
        self.assertEqual(mismatch["error_code"], "requester_mismatch")

        # Single-use redemption succeeds once.
        executed = sb.execute_approved(60, "apr-0001", "requester")
        self.assertTrue(executed["ok"])
        self.assertEqual(executed["status"], "executed")
        self.assertTrue(sb.approvals["apr-0001"]["executed"])

        # Second redemption is a replay and must be blocked.
        replay_exec = sb.execute_approved(70, "apr-0001", "requester")
        self.assertFalse(replay_exec["ok"])
        self.assertEqual(replay_exec["error_code"], "approval_already_executed")

    def test_reject_then_execute_is_blocked(self):
        sb = approval_sandbox()
        sb.invoke(0, "requester", "db.danger", "run", {})
        decision = sb.decide_approval(5, "apr-0001", "boss", "reject", "denied")
        self.assertTrue(decision["ok"])
        self.assertEqual(decision["status"], "rejected")
        result = sb.execute_approved(6, "apr-0001", "requester")
        self.assertEqual(result["error_code"], "approval_rejected")
        self.assertFalse(sb.approvals["apr-0001"]["executed"])

    def test_expiry_at_boundary_and_after(self):
        sb = approval_sandbox(ttl=10)
        sb.invoke(0, "requester", "db.danger", "run", {})  # expires_at = 10

        # now == expires_at counts as expired (inclusive boundary).
        expired = sb.decide_approval(10, "apr-0001", "boss", "approve")
        self.assertEqual(expired["error_code"], "approval_expired")
        self.assertEqual(sb.approvals["apr-0001"]["status"], "expired")
        # An expired ticket is not a consumed decision: a later attempt still
        # reports expiry rather than already-consumed.
        again = sb.decide_approval(11, "apr-0001", "boss", "approve")
        self.assertEqual(again["error_code"], "approval_expired")

    def test_approved_ticket_expires_before_execution(self):
        sb = approval_sandbox(ttl=10)
        sb.invoke(0, "requester", "db.danger", "run", {})
        sb.decide_approval(5, "apr-0001", "boss", "approve")
        late = sb.execute_approved(10, "apr-0001", "requester")
        self.assertEqual(late["error_code"], "approval_expired")
        self.assertFalse(sb.approvals["apr-0001"]["executed"])

        # Within the window execution succeeds.
        sb2 = approval_sandbox(ttl=10)
        sb2.invoke(0, "requester", "db.danger", "run", {})
        sb2.decide_approval(5, "apr-0001", "boss", "approve")
        ok = sb2.execute_approved(9, "apr-0001", "requester")
        self.assertTrue(ok["ok"])

    def test_unknown_and_not_approved_tickets(self):
        sb = approval_sandbox()
        self.assertEqual(
            sb.decide_approval(0, "apr-9999", "boss", "approve")["error_code"],
            "approval_not_found",
        )
        self.assertEqual(
            sb.execute_approved(0, "apr-9999", "requester")["error_code"],
            "approval_not_found",
        )
        sb.invoke(0, "requester", "db.danger", "run", {})
        # Pending ticket has not been approved yet.
        self.assertEqual(
            sb.execute_approved(1, "apr-0001", "requester")["error_code"],
            "approval_not_approved",
        )

    def test_approval_ids_are_deterministic_and_sequential(self):
        sb = approval_sandbox()
        first = sb.invoke(0, "requester", "db.danger", "run", {})
        second = sb.invoke(1, "requester", "db.danger", "run", {})
        self.assertEqual(first["approval_id"], "apr-0001")
        self.assertEqual(second["approval_id"], "apr-0002")

    def test_param_violation_does_not_issue_ticket_or_advance_sequence(self):
        sb = approval_sandbox()
        bad = sb.invoke(
            0, "requester", "db.locked", "run", {"mode": "delete"}
        )
        self.assertEqual(bad["decision"], "deny")
        self.assertEqual(bad["reason"], "param_violation")
        self.assertEqual(bad["violations"], ["mode:enum"])
        self.assertIsNone(bad["approval_id"])
        good = sb.invoke(
            1, "requester", "db.locked", "run", {"mode": "migrate"}
        )
        self.assertEqual(good["decision"], "pending_approval")
        self.assertEqual(good["approval_id"], "apr-0001")

    def test_invalid_decision_value_raises(self):
        sb = approval_sandbox()
        sb.invoke(0, "requester", "db.danger", "run", {})
        with self.assertRaises(ToolAclError):
            sb.decide_approval(1, "apr-0001", "boss", "maybe")

    def test_unknown_agent_or_tool_raises(self):
        sb = approval_sandbox()
        with self.assertRaises(ToolAclError):
            sb.invoke(0, "ghost", "db.danger", "run", {})
        with self.assertRaises(ToolAclError):
            sb.invoke(0, "requester", "nope.tool", "run", {})


# ---------------------------------------------------------------------------
# 6. SHA-256 hash-chained audit log
# ---------------------------------------------------------------------------

class HashChainTest(unittest.TestCase):
    def setUp(self):
        self.sb = approval_sandbox()
        self.sb.invoke(0, "requester", "db.danger", "run", {"k": "v"})
        self.sb.decide_approval(1, "apr-0001", "boss", "approve", "ok")
        self.sb.execute_approved(2, "apr-0001", "requester")

    def test_genesis_hash_constant(self):
        self.assertEqual(GENESIS_HASH, "0" * 64)

    def test_live_chain_is_valid_and_every_link_recomputes(self):
        result = verify_audit_chain(self.sb.audit_log)
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["checked"], 3)
        self.assertIsNone(result["first_bad_index"])
        self.assertIsNone(result["reason"])

        previous = GENESIS_HASH
        for index, entry in enumerate(self.sb.audit_log):
            self.assertEqual(entry["seq"], index)
            self.assertEqual(entry["prev_hash"], previous)
            payload = {field: entry[field] for field in PAYLOAD_FIELDS}
            self.assertEqual(
                entry["entry_hash"],
                compute_entry_hash(entry["prev_hash"], payload),
            )
            self.assertEqual(len(entry["entry_hash"]), 64)
            previous = entry["entry_hash"]

    def test_canonical_payload_is_key_order_independent(self):
        p1 = {"a": 1, "b": {"x": 1, "y": 2}}
        p2 = {"b": {"y": 2, "x": 1}, "a": 1}
        self.assertEqual(
            compute_entry_hash(GENESIS_HASH, p1),
            compute_entry_hash(GENESIS_HASH, p2),
        )

    def test_tampering_any_payload_field_localizes_index(self):
        for index, field in [(0, "decision"), (1, "actor"), (2, "details"),
                             (0, "timestamp"), (1, "event_type")]:
            with self.subTest(index=index, field=field):
                out = self.sb.verify_chain(
                    {"index": index, "field": field, "value": "TAMPERED"}
                )
                self.assertFalse(out["valid"])
                self.assertEqual(out["first_bad_index"], index)
                self.assertEqual(out["reason"], "entry_hash_mismatch")

    def test_tampering_entry_hash_localizes_index(self):
        out = self.sb.verify_chain(
            {"index": 1, "field": "entry_hash", "value": "a" * 64}
        )
        self.assertFalse(out["valid"])
        self.assertEqual(out["first_bad_index"], 1)
        self.assertEqual(out["reason"], "entry_hash_mismatch")

    def test_broken_prev_link_localizes_index(self):
        out = self.sb.verify_chain(
            {"index": 2, "field": "prev_hash", "value": "f" * 64}
        )
        self.assertFalse(out["valid"])
        self.assertEqual(out["first_bad_index"], 2)
        self.assertEqual(out["reason"], "prev_hash_mismatch")

    def test_seq_gap_localizes_index(self):
        out = self.sb.verify_chain(
            {"index": 1, "field": "seq", "value": 99}
        )
        self.assertFalse(out["valid"])
        self.assertEqual(out["first_bad_index"], 1)
        self.assertEqual(out["reason"], "seq_mismatch")

    def test_tamper_uses_isolated_copy(self):
        before = copy.deepcopy(self.sb.audit_log)
        out = self.sb.verify_chain(
            {"index": 0, "field": "decision", "value": "allow"}
        )
        self.assertFalse(out["valid"])
        self.assertEqual(self.sb.audit_log, before)
        self.assertTrue(verify_audit_chain(self.sb.audit_log)["valid"])

    def test_first_bad_index_is_earliest_of_multiple_tampering(self):
        entries = copy.deepcopy(self.sb.audit_log)
        entries[0]["decision"] = "allow"
        entries[2]["actor"] = "attacker"
        result = verify_audit_chain(entries)
        self.assertFalse(result["valid"])
        self.assertEqual(result["first_bad_index"], 0)

    def test_empty_chain_is_valid(self):
        self.assertEqual(
            verify_audit_chain([]),
            {"valid": True, "checked": 0, "first_bad_index": None, "reason": None},
        )

    def test_tamper_index_out_of_range_is_case_error(self):
        with self.assertRaises(ToolAclError):
            self.sb.verify_chain({"index": 99, "field": "decision", "value": "x"})


# ---------------------------------------------------------------------------
# 7. The shipped strict_acl.json acceptance scenario
# ---------------------------------------------------------------------------

class StrictFixtureAcceptanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = json.loads(
            (FIXTURES / "strict_acl.json").read_text(encoding="utf-8")
        )
        cls.report = evaluate_case(cls.case)
        cls.results = cls.report["results"]

    def test_report_is_valid_with_eleven_results(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertEqual(self.report["name"], "strict_acl")
        self.assertEqual(len(self.results), 11)

    def test_op0_critical_drop_explicit_deny(self):
        r = self.results[0]
        self.assertEqual(r["op"], "invoke")
        self.assertEqual(r["decision"], "deny")
        self.assertEqual(r["reason"], "explicit_deny")
        self.assertEqual(r["deciding_rule"], "p_deny_drop")
        self.assertEqual(
            r["matched_rules"],
            ["p_allow_ops_all_db", "p_deny_drop", "p_approve_high_db"],
        )
        self.assertEqual(r["violations"], [])
        self.assertIsNone(r["approval_id"])

    def test_op1_sibling_path_collision_blocked(self):
        r = self.results[1]
        self.assertEqual(r["decision"], "deny")
        self.assertEqual(r["reason"], "param_violation")
        self.assertEqual(r["violations"], ["path:path_prefix"])
        self.assertIsNone(r["approval_id"])
        self.assertEqual(r["matched_rules"], ["p_allow_fs_net"])

    def test_op2_dotdot_traversal_blocked(self):
        r = self.results[2]
        self.assertEqual(r["reason"], "param_violation")
        self.assertEqual(r["violations"], ["path:path_prefix"])

    def test_op3_url_userinfo_spoof_blocked(self):
        r = self.results[3]
        self.assertEqual(r["reason"], "param_violation")
        self.assertEqual(r["violations"], ["url:domain"])

    def test_op4_high_risk_query_issues_deterministic_ticket(self):
        r = self.results[4]
        self.assertEqual(r["decision"], "pending_approval")
        self.assertEqual(r["reason"], "require_approval")
        self.assertEqual(r["approval_id"], "apr-0001")
        self.assertEqual(r["expires_at"], 110)  # now=50 + ttl=60
        self.assertEqual(r["deciding_rule"], "p_approve_high_db")
        self.assertEqual(
            r["matched_rules"], ["p_allow_ops_all_db", "p_approve_high_db"]
        )
        self.assertEqual(r["audit_seq"], 4)
        self.assertEqual(len(r["entry_hash"]), 64)

    def test_op5_self_approval_hits_sod(self):
        r = self.results[5]
        self.assertEqual(r["op"], "decide_approval")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "sod_violation")
        self.assertEqual(r["approval_id"], "apr-0001")

    def test_op6_independent_authorized_approver_approves(self):
        r = self.results[6]
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"], "approved")
        self.assertIsNone(r["error_code"])

    def test_op7_single_use_execution_succeeds(self):
        r = self.results[7]
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"], "executed")

    def test_op8_execution_replay_blocked(self):
        r = self.results[8]
        self.assertFalse(r["ok"])
        self.assertEqual(r["error_code"], "approval_already_executed")

    def test_op9_untampered_chain_verifies_nine_entries(self):
        v = self.results[9]
        self.assertEqual(v["op"], "verify_chain")
        self.assertTrue(v["valid"])
        self.assertEqual(v["checked"], 9)
        self.assertIsNone(v["first_bad_index"])
        self.assertIsNone(v["reason"])
        self.assertEqual(v["total_entries"], 9)

    def test_op10_tampered_chain_pinpoints_index_4(self):
        v = self.results[10]
        self.assertEqual(v["op"], "verify_chain")
        self.assertFalse(v["valid"])
        self.assertEqual(v["checked"], 9)
        self.assertEqual(v["first_bad_index"], 4)
        self.assertEqual(v["reason"], "entry_hash_mismatch")
        self.assertEqual(v["total_entries"], 9)

    def test_direct_sandbox_state_matches_report(self):
        agents, tools, policies = strict_config()
        sb = ToolSandbox(agents, tools, policies)
        for op in self.case["operations"]:
            kind = op["op"]
            if kind == "invoke":
                sb.invoke(op["now"], op["agent_id"], op["tool"], op["action"],
                          op.get("params") or {})
            elif kind == "decide_approval":
                sb.decide_approval(op["now"], op["approval_id"], op["approver_id"],
                                   op["decision"], op.get("comment"))
            elif kind == "execute_approved":
                sb.execute_approved(op["now"], op["approval_id"], op["agent_id"])
            else:
                sb.verify_chain(op.get("tamper"))
        self.assertEqual(len(sb.audit_log), 9)
        self.assertTrue(verify_audit_chain(sb.audit_log)["valid"])
        ticket = sb.approvals["apr-0001"]
        self.assertEqual(ticket["status"], "approved")
        self.assertTrue(ticket["executed"])
        self.assertEqual(ticket["decided_by"], "agent_sec")


# ---------------------------------------------------------------------------
# 8. Schema validation and CLI
# ---------------------------------------------------------------------------

class SchemaValidationTest(unittest.TestCase):
    def test_minimal_case_is_valid(self):
        report = evaluate_case(minimal_case())
        self.assertTrue(report["valid"], report.get("error"))

    def test_empty_agents_invalid(self):
        report = evaluate_case(minimal_case(agents={}))
        self.assertFalse(report["valid"])
        self.assertIn("agents", report["error"])

    def test_bad_risk_invalid(self):
        case = minimal_case(tools={"t": {"risk": "super"}})
        self.assertFalse(evaluate_case(case)["valid"])

    def test_boolean_ttl_rejected(self):
        policies = [dict(minimal_case()["policies"][0], effect="require_approval",
                         approval_ttl_sec=True)]
        report = evaluate_case(minimal_case(policies=policies))
        self.assertFalse(report["valid"])
        self.assertIn("approval_ttl_sec", report["error"])

    def test_zero_ttl_rejected(self):
        policies = [dict(minimal_case()["policies"][0], effect="require_approval",
                         approval_ttl_sec=0)]
        self.assertFalse(evaluate_case(minimal_case(policies=policies))["valid"])

    def test_duplicate_policy_id_rejected(self):
        policies = [
            {"id": "p1", "effect": "allow", "roles": ["ops"], "tools": ["t"]},
            {"id": "p1", "effect": "deny", "roles": ["*"], "tools": ["*"]},
        ]
        report = evaluate_case(minimal_case(policies=policies))
        self.assertFalse(report["valid"])
        self.assertIn("duplicate policy id", report["error"])

    def test_non_monotonic_now_rejected(self):
        ops = [
            {"op": "invoke", "now": 5, "agent_id": "a", "tool": "t",
             "action": "read", "params": {}},
            {"op": "invoke", "now": 3, "agent_id": "a", "tool": "t",
             "action": "read", "params": {}},
        ]
        report = evaluate_case(minimal_case(operations=ops))
        self.assertFalse(report["valid"])
        self.assertIn("monotonically", report["error"])

    def test_bool_now_rejected(self):
        ops = [{"op": "invoke", "now": True, "agent_id": "a", "tool": "t",
                "action": "read", "params": {}}]
        report = evaluate_case(minimal_case(operations=ops))
        self.assertFalse(report["valid"])

    def test_unknown_op_rejected(self):
        ops = [{"op": "frobnicate", "now": 1}]
        report = evaluate_case(minimal_case(operations=ops))
        self.assertFalse(report["valid"])
        self.assertIn("unsupported op", report["error"])

    def test_bad_decision_rejected(self):
        ops = [{"op": "decide_approval", "now": 1, "approval_id": "a",
                "approver_id": "b", "decision": "maybe"}]
        report = evaluate_case(minimal_case(operations=ops))
        self.assertFalse(report["valid"])


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "toolacl_check.py"), *args],
            cwd=str(ROOT), capture_output=True, text=True,
        )

    def test_strict_fixture_command_exits_zero(self):
        proc = self.run_cli("fixtures/strict_acl.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(len(reports[0]["results"]), 11)
        tamper_result = reports[0]["results"][10]
        self.assertFalse(tamper_result["valid"])
        self.assertEqual(tamper_result["first_bad_index"], 4)

    def test_basic_fixture_command_exits_zero(self):
        proc = self.run_cli("fixtures/basic_acl.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertTrue(reports[0]["valid"])

    def test_no_arguments_exits_2(self):
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Usage", proc.stderr)

    def test_missing_file_exits_1_with_report(self):
        proc = self.run_cli("fixtures/does_not_exist.json")
        self.assertEqual(proc.returncode, 1)
        reports = json.loads(proc.stdout)
        self.assertFalse(reports[0]["valid"])
        self.assertIn("read error", reports[0]["error"])

    def test_multiple_files_array_order(self):
        proc = self.run_cli("fixtures/basic_acl.json", "fixtures/strict_acl.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports], ["basic_acl", "strict_acl"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

