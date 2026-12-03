"""Comprehensive unit tests for the skillreg validator, auditor and router."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from skillreg import (
    RegistrySchemaError,
    audit_manifests,
    evaluate_case,
    evaluate_plan,
    parse_semver,
    route_request,
    satisfies_constraint,
)
from skillreg.manifest import parse_constraint
import skillreg_check

ROOT = Path(__file__).resolve().parent.parent
STRICT = json.loads((ROOT / "fixtures/strict_registry.json").read_text(encoding="utf-8"))
BASIC = json.loads((ROOT / "fixtures/basic_registry.json").read_text(encoding="utf-8"))


def skill(skill_id, version="1.0.0", **extra):
    manifest = {"skill_id": skill_id, "version": version}
    manifest.update(extra)
    return manifest


def error_codes(report):
    return sorted({row["code"] for row in report["errors"]})


class SemVerTest(unittest.TestCase):
    def test_parse_strict_semver(self):
        self.assertEqual(parse_semver("1.2.3"), (1, 2, 3))
        self.assertEqual(parse_semver("0.0.0"), (0, 0, 0))
        self.assertEqual(parse_semver("10.20.30"), (10, 20, 30))

    def test_reject_loose_versions(self):
        for bad in ("1.2", "1.2.3.4", "01.2.3", "1.02.3", "1.2.03",
                    "1.2.3-rc.1", "1.2.3+build", "v1.2.3", "", None, 12, True):
            self.assertIsNone(parse_semver(bad))


class ConstraintTest(unittest.TestCase):
    def test_exact_and_wildcard(self):
        self.assertTrue(satisfies_constraint("1.2.0", "1.2.0"))
        self.assertTrue(satisfies_constraint("1.2.0", "=1.2.0"))
        self.assertFalse(satisfies_constraint("1.2.1", "1.2.0"))
        self.assertTrue(satisfies_constraint("9.9.9", "*"))

    def test_comparisons(self):
        self.assertTrue(satisfies_constraint("2.0.1", ">=2.0.0"))
        self.assertFalse(satisfies_constraint("1.9.9", ">=2.0.0"))
        self.assertTrue(satisfies_constraint("1.0.0", "<=1.0.0"))
        self.assertTrue(satisfies_constraint("1.0.1", ">1.0.0"))
        self.assertFalse(satisfies_constraint("1.0.0", ">1.0.0"))
        self.assertTrue(satisfies_constraint("0.9.9", "<1.0.0"))

    def test_caret_ranges(self):
        self.assertTrue(satisfies_constraint("1.2.3", "^1.2.3"))
        self.assertTrue(satisfies_constraint("1.9.9", "^1.2.3"))
        self.assertFalse(satisfies_constraint("2.0.0", "^1.2.3"))
        self.assertFalse(satisfies_constraint("1.2.2", "^1.2.3"))
        # zero major: minor is the lock line
        self.assertTrue(satisfies_constraint("0.2.9", "^0.2.3"))
        self.assertFalse(satisfies_constraint("0.3.0", "^0.2.3"))
        # zero major and minor: patch is the lock line
        self.assertTrue(satisfies_constraint("0.0.3", "^0.0.3"))
        self.assertFalse(satisfies_constraint("0.0.4", "^0.0.3"))

    def test_tilde_ranges(self):
        self.assertTrue(satisfies_constraint("1.2.3", "~1.2.3"))
        self.assertTrue(satisfies_constraint("1.2.9", "~1.2.3"))
        self.assertFalse(satisfies_constraint("1.3.0", "~1.2.3"))
        self.assertTrue(satisfies_constraint("0.0.5", "~0.0.0"))
        self.assertFalse(satisfies_constraint("0.1.0", "~0.0.0"))

    def test_compound_and_clauses(self):
        self.assertTrue(satisfies_constraint("1.4.0", ">=1.0.0, <2.0.0"))
        self.assertFalse(satisfies_constraint("2.0.0", ">=1.0.0, <2.0.0"))
        self.assertFalse(satisfies_constraint("0.9.0", ">=1.0.0, <2.0.0"))
        self.assertTrue(satisfies_constraint("1.0.0", ">=1.0.0, <=1.0.0"))

    def test_malformed_constraints(self):
        for bad in ("^1.2", "~1", "banana", ">=banana", "1.2.3,", ",1.2.3", ""):
            with self.assertRaises(ValueError):
                parse_constraint(bad)
            self.assertFalse(satisfies_constraint("1.2.3", bad))
        self.assertFalse(satisfies_constraint("nope", "^1.0.0"))
        self.assertFalse(satisfies_constraint("1.0.0", 42))


class ManifestValidationTest(unittest.TestCase):
    def test_invalid_skill_id(self):
        report = audit_manifests([
            {"skill_id": "BadName", "version": "1.0.0"},
            {"skill_id": "1abc", "version": "1.0.0"},
            {"version": "1.0.0"},
        ])
        self.assertEqual(error_codes(report), ["INVALID_SKILL_ID"])
        self.assertEqual(len(report["errors"]), 3)
        self.assertTrue(all(state == "invalid" for state in report["skill_states"].values()))

    def test_invalid_version(self):
        report = audit_manifests([
            skill("a", "1.0"),
            skill("b", "01.0.0"),
            skill("c", "1.0.0-alpha"),
        ])
        self.assertEqual(error_codes(report), ["INVALID_VERSION"])
        self.assertEqual(len(report["errors"]), 3)

    def test_tool_name_and_in_skill_duplicate(self):
        report = audit_manifests([skill("a", tools=["1bad", "ok_tool", "ok_tool"])])
        self.assertIn("INVALID_TOOL_NAME", error_codes(report))
        self.assertIn("DUPLICATE_TOOL_IN_SKILL", error_codes(report))
        self.assertEqual(report["skill_states"]["a"], "invalid")

    def test_invalid_slash_alias_and_capability(self):
        report = audit_manifests([
            skill("a", slash_aliases=["BadAlias", "good_alias"]),
            skill("b", capabilities=["BAD_CAP"]),
        ])
        self.assertIn("INVALID_SLASH_ALIAS", error_codes(report))
        self.assertIn("INVALID_CAPABILITY", error_codes(report))

    def test_invalid_constraint_marks_skill_invalid(self):
        report = audit_manifests([skill("a", requires={"ghost": "banana"})])
        self.assertEqual(error_codes(report), ["INVALID_CONSTRAINT"])
        self.assertEqual(report["skill_states"]["a"], "invalid")

    def test_priority_schema(self):
        with self.assertRaises(RegistrySchemaError):
            audit_manifests([skill("a", priority=True)])
        with self.assertRaises(RegistrySchemaError):
            audit_manifests([skill("a", priority=101)])
        with self.assertRaises(RegistrySchemaError):
            audit_manifests([skill("a", priority=1.5)])
        report = audit_manifests([skill("a", priority=-100), skill("b", priority=100)])
        self.assertTrue(report["ok"])

    def test_duplicate_skill_id(self):
        report = audit_manifests([skill("dup"), skill("dup")])
        self.assertEqual(error_codes(report), ["DUPLICATE_SKILL_ID"])
        self.assertEqual(len(report["errors"]), 2)
        self.assertEqual(
            set(report["skill_states"].values()), {"invalid"}
        )

    def test_global_tool_collision(self):
        report = audit_manifests([
            skill("a", tools=["shared_tool"]),
            skill("b", tools=["shared_tool"]),
            skill("c", tools=["solo_tool"]),
        ])
        self.assertEqual(error_codes(report), ["TOOL_COLLISION"])
        self.assertEqual(report["skill_states"]["a"], "invalid")
        self.assertEqual(report["skill_states"]["b"], "invalid")
        self.assertEqual(report["skill_states"]["c"], "active")

    def test_slash_collision_between_alias_and_skill_id(self):
        report = audit_manifests([
            skill("alpha", slash_aliases=["beta"]),
            skill("beta"),
        ])
        self.assertEqual(error_codes(report), ["SLASH_COLLISION"])
        self.assertEqual(
            {row["skill_id"] for row in report["errors"]}, {"alpha", "beta"}
        )

    def test_errors_sorted_deterministically(self):
        report = audit_manifests([
            skill("z_bad", version="bad"),
            skill("a_bad", version="bad"),
        ])
        keys = [(row["code"], row["skill_id"]) for row in report["errors"]]
        self.assertEqual(keys, sorted(keys))


class DependencyAuditTest(unittest.TestCase):
    def test_missing_dependency(self):
        report = audit_manifests([skill("a", requires={"ghost": "*"})])
        self.assertEqual(error_codes(report), ["MISSING_DEPENDENCY"])
        self.assertEqual(report["blocked_by_dependency"], ["a"])
        self.assertEqual(report["skill_states"]["a"], "blocked_by_dependency")
        self.assertEqual(report["active_skills"], [])

    def test_version_mismatch(self):
        report = audit_manifests([
            skill("base", "1.2.0"),
            skill("top", requires={"base": "^2.0.0"}),
        ])
        self.assertEqual(error_codes(report), ["VERSION_MISMATCH"])
        self.assertEqual(report["blocked_by_dependency"], ["top"])
        self.assertEqual(report["active_skills"], ["base"])

    def test_self_dependency_canonical_cycle(self):
        report = audit_manifests([skill("a", requires={"a": "*"})])
        self.assertEqual(error_codes(report), ["SELF_DEPENDENCY"])
        self.assertEqual(report["cycles"], [["a", "a"]])
        self.assertEqual(report["blocked_by_dependency"], ["a"])

    def test_three_node_cycle_rotation_and_dedup(self):
        report = audit_manifests([
            skill("cyc_a", requires={"cyc_b": "*"}),
            skill("cyc_b", requires={"cyc_c": "*"}),
            skill("cyc_c", requires={"cyc_a": "*"}),
        ])
        self.assertEqual(report["cycles"], [["cyc_a", "cyc_b", "cyc_c", "cyc_a"]])
        self.assertEqual(error_codes(report), ["CYCLE_DETECTED"])
        self.assertEqual(
            report["blocked_by_dependency"], ["cyc_a", "cyc_b", "cyc_c"]
        )

    def test_two_independent_cycles_sorted(self):
        report = audit_manifests([
            skill("a", requires={"b": "*"}),
            skill("b", requires={"a": "*"}),
            skill("c", requires={"d": "*"}),
            skill("d", requires={"c": "*"}),
        ])
        self.assertEqual(report["cycles"], [["a", "b", "a"], ["c", "d", "c"]])

    def test_transitive_dependency_blocking(self):
        report = audit_manifests([
            skill("leaf", requires={"mid": "*"}),
            skill("mid", requires={"ghost": "*"}),
        ])
        self.assertEqual(error_codes(report), ["MISSING_DEPENDENCY"])
        self.assertEqual(report["blocked_by_dependency"], ["leaf", "mid"])
        self.assertEqual(report["active_skills"], [])

    def test_dependency_on_invalid_skill_cascades(self):
        report = audit_manifests([
            skill("bad", version="nope"),
            skill("follower", requires={"bad": "*"}),
        ])
        self.assertEqual(report["skill_states"]["bad"], "invalid")
        self.assertEqual(report["skill_states"]["follower"], "blocked_by_dependency")
        self.assertEqual(report["blocked_by_dependency"], ["follower"])


class CapabilityGateTest(unittest.TestCase):
    def test_null_allowed_capabilities_means_no_restriction(self):
        report = audit_manifests([skill("a", capabilities=["shell_exec"])], None)
        self.assertTrue(report["ok"])
        self.assertEqual(report["active_skills"], ["a"])
        self.assertEqual(report["blocked_by_capability"], [])

    def test_unauthorized_capability_blocked(self):
        report = audit_manifests(
            [skill("a", capabilities=["shell_exec", "fs_read"])],
            allowed_capabilities=["fs_read"],
        )
        self.assertTrue(report["ok"])  # capability blocks are not static errors
        self.assertEqual(report["blocked_by_capability"], ["a"])
        self.assertEqual(
            report["capability_blocks"],
            [{"skill_id": "a", "unauthorized": ["shell_exec"]}],
        )
        self.assertEqual(report["skill_states"]["a"], "blocked_by_capability")

    def test_empty_allowlist_blocks_every_declared_capability(self):
        report = audit_manifests(
            [skill("a", capabilities=["net_egress"])], allowed_capabilities=[]
        )
        self.assertEqual(report["blocked_by_capability"], ["a"])
        self.assertEqual(report["active_skills"], [])

    def test_capability_cascade_blocks_downstream(self):
        report = audit_manifests([
            skill("base", capabilities=["shell_exec"]),
            skill("mid", requires={"base": "*"}, capabilities=["fs_read"]),
            skill("top", requires={"mid": "*"}),
        ], allowed_capabilities=["fs_read"])
        self.assertEqual(report["blocked_by_capability"], ["base"])
        self.assertEqual(
            report["cascade_blocked_by_capability"], ["mid", "top"]
        )
        self.assertEqual(
            report["skill_states"]["mid"], "blocked_by_upstream_capability"
        )
        self.assertEqual(
            report["skill_states"]["top"], "blocked_by_upstream_capability"
        )
        self.assertEqual(report["active_skills"], [])


class LoadOrderTest(unittest.TestCase):
    def test_dependency_first_heap_order(self):
        report = audit_manifests([
            skill("zeta", requires={"base": "*"}),
            skill("alpha", requires={"base": "*"}),
            skill("base"),
        ])
        self.assertEqual(report["load_order"], ["base", "alpha", "zeta"])
        self.assertEqual(report["active_skills"], ["alpha", "base", "zeta"])

    def test_independent_skills_lexicographic(self):
        report = audit_manifests([skill("ccc"), skill("aaa"), skill("bbb")])
        self.assertEqual(report["load_order"], ["aaa", "bbb", "ccc"])

    def test_diamond_graph(self):
        report = audit_manifests([
            skill("top", requires={"left": "*", "right": "*"}),
            skill("right", requires={"base": "*"}),
            skill("left", requires={"base": "*"}),
            skill("base"),
        ])
        self.assertEqual(report["load_order"], ["base", "left", "right", "top"])


class RoutingTest(unittest.TestCase):
    def _registry(self):
        return [
            skill("alpha_base", "1.4.0", intents=["analyze"], keywords=["table"]),
            skill("beta_mid", "1.1.4",
                  intents=["analyze"], keywords=["sql", "chart"],
                  negative_keywords=["drop"], priority=10,
                  requires={"alpha_base": ">=1.0.0, <2.0.0"}),
            skill("gamma_top", slash_aliases=["gt"], keywords=["report"],
                  negative_keywords=["draft"], priority=5,
                  requires={"beta_mid": "~1.1.0"}),
        ]

    def test_slash_command_exact_short_circuit_bypasses_veto(self):
        report = route_request(
            self._registry(),
            {"text": "/gt draft report", "min_score": 50.0},
        )
        self.assertEqual(report["mode"], "slash_command")
        self.assertIsNone(report["unresolved_command"])
        self.assertEqual(len(report["candidates"]), 1)
        candidate = report["candidates"][0]
        self.assertEqual(candidate["skill_id"], "gamma_top")
        self.assertEqual(candidate["score"], 1000.0)
        self.assertEqual(candidate["base_score"], 1000.0)
        self.assertEqual(candidate["reasons"], ["slash:/gt"])
        self.assertEqual(report["vetoed"], [])

    def test_slash_command_by_skill_id(self):
        report = route_request(self._registry(), {"text": "/alpha_base now"})
        self.assertEqual(report["mode"], "slash_command")
        self.assertEqual(report["candidates"][0]["skill_id"], "alpha_base")

    def test_blocked_slash_command_does_not_degrade(self):
        manifests = self._registry() + [
            skill("blocked_net", capabilities=["net_egress"], keywords=["sql"]),
        ]
        report = route_request(
            manifests, {"text": "/blocked_net run sql"}, allowed_capabilities=[]
        )
        self.assertEqual(report["mode"], "slash_unresolved")
        self.assertEqual(report["unresolved_command"], "blocked_net")
        self.assertEqual(report["candidates"], [])
        self.assertEqual(report["skipped_inactive"], ["blocked_net"])

    def test_unknown_slash_command_does_not_fallback(self):
        report = route_request(self._registry(), {"text": "/ghost sql table"})
        self.assertEqual(report["mode"], "slash_unresolved")
        self.assertEqual(report["unresolved_command"], "ghost")
        self.assertEqual(report["candidates"], [])

    def test_prefix_command_requires_boundary(self):
        # "/gtx" must not resolve to alias "gt"
        report = route_request(self._registry(), {"text": "/gtx report"})
        self.assertEqual(report["mode"], "slash_unresolved")
        self.assertEqual(report["unresolved_command"], "gtx")

    def test_uppercase_slash_normalizes_to_lowercase(self):
        report = route_request(
            [skill("a", slash_aliases=["go"])], {"text": "/GO now"}
        )
        self.assertEqual(report["mode"], "slash_command")
        self.assertEqual(report["candidates"][0]["skill_id"], "a")

    def test_slash_only_recognized_at_text_start(self):
        report = route_request([skill("a")], {"text": "please run /a now"})
        self.assertEqual(report["mode"], "scored")
        self.assertIsNone(report["unresolved_command"])

    def test_negative_keyword_veto(self):
        report = route_request(
            self._registry(),
            {"text": "please drop sql table", "intents": ["analyze"]},
        )
        self.assertEqual(report["mode"], "scored")
        self.assertEqual(
            report["vetoed"],
            [{"skill_id": "beta_mid", "matched_negative_keywords": ["drop"]}],
        )
        vetoed_ids = {row["skill_id"] for row in report["vetoed"]}
        self.assertEqual(vetoed_ids, {"beta_mid"})
        self.assertNotIn("beta_mid", [c["skill_id"] for c in report["candidates"]])
        winner = report["candidates"][0]
        self.assertEqual(winner["skill_id"], "alpha_base")
        self.assertEqual(winner["score"], 5.0)

    def test_word_boundary_matching(self):
        report = route_request(
            [skill("a", keywords=["sql", "art"])],
            {"text": "nosql chart"},
        )
        self.assertEqual(report["candidates"], [])  # neither term crosses boundaries

    def test_hyphen_is_an_identifier_boundary(self):
        report = route_request(
            [skill("a", keywords=["sql"])],
            {"text": "sql-like storage"},
        )
        self.assertEqual(report["candidates"], [])

    def test_keyword_dedup_on_repeated_occurrences(self):
        report = route_request(
            [skill("a", keywords=["sql"])],
            {"text": "sql sql sql"},
        )
        candidate = report["candidates"][0]
        self.assertEqual(candidate["matched_keywords"], ["sql"])
        self.assertEqual(candidate["base_score"], 2.0)

    def test_non_ascii_term_uses_substring_match(self):
        report = route_request(
            [skill("a", keywords=["数据"])],
            {"text": "分析 数据库 内容"},
        )
        self.assertEqual(report["candidates"][0]["skill_id"], "a")

    def test_weighted_scoring_and_priority_bonus(self):
        report = route_request(
            self._registry(),
            {"text": "sql chart table", "intents": ["analyze"], "top_k": 5},
        )
        beta = next(c for c in report["candidates"] if c["skill_id"] == "beta_mid")
        # 1 intent * 3 + 2 keywords * 2 = 7; priority 10 -> +0.5
        self.assertEqual(beta["base_score"], 7.0)
        self.assertEqual(beta["priority_bonus"], 0.5)
        self.assertEqual(beta["score"], 7.5)
        self.assertEqual(
            beta["reasons"],
            ["intent:analyze", "keyword:chart", "keyword:sql", "priority:10"],
        )

    def test_min_score_threshold_filters(self):
        report = route_request(
            [skill("a", keywords=["sql"])],
            {"text": "sql", "min_score": 3.0},
        )
        self.assertEqual(report["candidates"], [])

    def test_zero_signal_guard_ignores_priority(self):
        report = route_request(
            [skill("a", priority=100)],
            {"text": "nothing relevant here"},
        )
        self.assertEqual(report["candidates"], [])

    def test_tie_break_lexicographic_and_top_k(self):
        report = route_request(
            [skill("zebra", keywords=["sql"]), skill("alpha", keywords=["sql"])],
            {"text": "sql", "top_k": 1},
        )
        self.assertEqual(len(report["candidates"]), 1)
        self.assertEqual(report["candidates"][0]["skill_id"], "alpha")

    def test_skipped_inactive_lists_blocked_skills(self):
        manifests = [
            skill("ok", keywords=["sql"]),
            skill("dead", version="bad", keywords=["sql"]),
        ]
        report = route_request(manifests, {"text": "sql"})
        self.assertEqual(report["skipped_inactive"], ["dead"])
        self.assertEqual([c["skill_id"] for c in report["candidates"]], ["ok"])

    def test_request_schema_validation(self):
        with self.assertRaises(RegistrySchemaError):
            route_request([], {"text": "x", "top_k": 0})
        with self.assertRaises(RegistrySchemaError):
            route_request([], {"text": "x", "top_k": True})
        with self.assertRaises(RegistrySchemaError):
            route_request([], {"text": "x", "min_score": True})
        with self.assertRaises(RegistrySchemaError):
            route_request([], {"text": "x", "min_score": float("inf")})
        with self.assertRaises(RegistrySchemaError):
            route_request([], {"no_text": True})


class PlanAndCaseTest(unittest.TestCase):
    def test_plan_audits_once_and_routes_all(self):
        manifests = [skill("a", keywords=["sql"]), skill("b", keywords=["sql"])]
        plan = evaluate_plan(manifests, [{"text": "sql"}, {"text": "/a"}])
        self.assertEqual(plan["op"], "plan")
        self.assertEqual(plan["audit"]["active_skills"], ["a", "b"])
        self.assertEqual([r["mode"] for r in plan["routes"]], ["scored", "slash_command"])

    def test_case_schema_failures(self):
        for bad_case in (
            {"operations": []},
            {"operations": [{"op": "unknown"}]},
            {"operations": [{"op": "audit", "manifests": "nope"}]},
            ["not", "a", "dict"],
        ):
            report = evaluate_case(bad_case)
            self.assertFalse(report["valid"])
            self.assertEqual(report["results"], [])

    def test_default_name(self):
        report = evaluate_case({"operations": [{"op": "audit", "manifests": []}]},
                               default_name="stem_name")
        self.assertTrue(report["valid"])
        self.assertEqual(report["name"], "stem_name")


class FixtureContractTest(unittest.TestCase):
    def test_basic_fixture(self):
        report = evaluate_case(BASIC)
        self.assertTrue(report["valid"])
        audit = report["results"][0]
        self.assertTrue(audit["ok"])
        self.assertEqual(audit["load_order"], ["core_search", "doc_qa"])
        routed = report["results"][1]
        self.assertEqual(routed["mode"], "scored")
        self.assertEqual(routed["candidates"][0]["skill_id"], "doc_qa")
        self.assertEqual(routed["candidates"][0]["score"], 5.5)

    def test_strict_fixture_audit(self):
        report = evaluate_case(STRICT)
        self.assertTrue(report["valid"])
        audit = report["results"][0]
        self.assertFalse(audit["ok"])
        self.assertEqual(
            error_codes(audit),
            ["CYCLE_DETECTED", "TOOL_COLLISION", "VERSION_MISMATCH"],
        )
        self.assertEqual(audit["cycles"], [["cyc_a", "cyc_b", "cyc_c", "cyc_a"]])
        self.assertEqual(audit["load_order"], ["base_io", "sql_analyst"])
        self.assertEqual(audit["active_skills"], ["base_io", "sql_analyst"])
        self.assertEqual(audit["blocked_by_capability"], ["shell_runner"])
        self.assertEqual(audit["cascade_blocked_by_capability"], ["deploy_bot"])
        self.assertEqual(
            audit["blocked_by_dependency"],
            ["bad_ver", "cyc_a", "cyc_b", "cyc_c"],
        )
        self.assertEqual(
            audit["capability_blocks"],
            [{"skill_id": "shell_runner", "unauthorized": ["shell_exec"]}],
        )
        self.assertEqual(audit["skill_states"]["clash_1"], "invalid")
        self.assertEqual(audit["skill_states"]["clash_2"], "invalid")
        self.assertEqual(audit["skill_states"]["bad_ver"], "blocked_by_dependency")
        self.assertEqual(
            audit["skill_states"]["deploy_bot"], "blocked_by_upstream_capability"
        )

    def test_strict_fixture_plan_routes(self):
        report = evaluate_case(STRICT)
        plan = report["results"][1]
        self.assertTrue(plan["audit"]["ok"])
        self.assertEqual(
            plan["audit"]["active_skills"],
            ["alpha_base", "beta_mid", "gamma_top"],
        )
        self.assertEqual(plan["audit"]["blocked_by_capability"], ["blocked_net"])
        modes = [r["mode"] for r in plan["routes"]]
        self.assertEqual(
            modes, ["slash_command", "slash_unresolved", "scored", "scored"]
        )
        # request 1: slash short circuit bypasses veto and min_score
        self.assertEqual(plan["routes"][0]["candidates"][0]["skill_id"], "gamma_top")
        # request 2: blocked command never degrades
        self.assertEqual(plan["routes"][1]["unresolved_command"], "blocked_net")
        # request 3: veto removes beta_mid, alpha_base wins with intent + keyword
        third = plan["routes"][2]
        self.assertEqual(
            third["vetoed"],
            [{"skill_id": "beta_mid", "matched_negative_keywords": ["drop"]}],
        )
        self.assertEqual(
            [c["skill_id"] for c in third["candidates"]], ["alpha_base"]
        )
        self.assertEqual(third["candidates"][0]["score"], 5.0)
        # request 4: word boundary dedup and weighted ranking with top_k=2
        fourth = plan["routes"][3]
        self.assertEqual(
            [c["skill_id"] for c in fourth["candidates"]],
            ["beta_mid", "alpha_base"],
        )
        self.assertEqual(fourth["candidates"][0]["score"], 7.5)
        self.assertEqual(fourth["candidates"][0]["matched_keywords"], ["chart", "sql"])
        for routed in plan["routes"]:
            self.assertEqual(routed["skipped_inactive"], ["blocked_net"])


class CliTest(unittest.TestCase):
    def test_cli_exit_codes_and_json_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = skillreg_check.main(["fixtures/basic_registry.json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload[0]["valid"])

        with redirect_stdout(io.StringIO()):
            code_no_args = skillreg_check.main([])
        self.assertEqual(code_no_args, 2)

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump({"operations": [{"op": "audit", "manifests": "nope"}]}, handle)
            bad_path = handle.name
        with redirect_stdout(io.StringIO()) as bad_buf:
            code_bad = skillreg_check.main([bad_path])
        self.assertEqual(code_bad, 1)
        self.assertFalse(json.loads(bad_buf.getvalue())[0]["valid"])


if __name__ == "__main__":
    unittest.main()
