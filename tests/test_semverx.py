"""Automated tests for semverx.

Covers strict SemVer 2.0.0 parsing/precedence, the full range grammar with
prerelease isolation, the backtracking multi-package solver (strategies,
cycles, conflict chains), the JSON case evaluator and the CLI entry point.
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from semverx import (
    SemverError,
    compare_versions,
    evaluate_case,
    parse_range,
    parse_version,
    resolve_dependencies,
    satisfies,
    select_versions,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def strict_report():
    return evaluate_case(load_fixture("strict_semver.json"))


class ParseVersionTest(unittest.TestCase):
    def test_valid_versions(self):
        cases = {
            "0.0.0": {"major": 0, "minor": 0, "patch": 0, "prerelease": [], "build": []},
            "1.2.3": {"major": 1, "minor": 2, "patch": 3, "prerelease": [], "build": []},
            "1.2.3-alpha": {"prerelease": ["alpha"]},
            "1.2.3-alpha.1": {"prerelease": ["alpha", "1"]},
            "1.2.3-0": {"prerelease": ["0"]},
            "1.2.3-01a": {"prerelease": ["01a"]},
            "1.2.3-01a+001": {"prerelease": ["01a"], "build": ["001"]},
            "1.2.3-alpha.1+b45": {"prerelease": ["alpha", "1"], "build": ["b45"]},
            "1.2.3-x-y.0-z+build.9": {
                "prerelease": ["x-y", "0-z"],
                "build": ["build", "9"],
            },
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                parsed = parse_version(raw)
                for key, value in expected.items():
                    self.assertEqual(parsed[key], value)
                self.assertEqual(parsed["canonical"], raw)

    def test_strict_rejects_leading_zeros(self):
        for raw in ("01.2.3", "1.02.3", "1.2.03", "00.0.0", "010.2.3"):
            with self.subTest(raw=raw):
                with self.assertRaises(SemverError):
                    parse_version(raw)

    def test_strict_rejects_numeric_prerelease_leading_zeros(self):
        for raw in ("1.2.3-01", "1.2.3-00", "1.2.3-alpha.01", "1.2.3-1.02"):
            with self.subTest(raw=raw):
                with self.assertRaises(SemverError):
                    parse_version(raw)

    def test_build_numeric_leading_zeros_allowed(self):
        parsed = parse_version("1.2.3+001")
        self.assertEqual(parsed["build"], ["001"])
        parsed = parse_version("1.2.3+0.00")
        self.assertEqual(parsed["build"], ["0", "00"])

    def test_invalid_shapes(self):
        for raw in (
            "",
            "v1.2.3",
            "1.2",
            "1",
            "1.2.3.4",
            " 1.2.3",
            "1.2.3 ",
            "1.2.3-",
            "1.2.3+",
            "1.2.3-alpha..1",
            "1.2.3-alpha.",
            "1.2.3+build..1",
            "1.2.3-alpha_1",
            "1.2.3-alpha@1",
            "1.2.3-rc!1",
            "not-a-version",
            "1.2.3-alpha+build+extra",
            None,
            123,
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(SemverError):
                    parse_version(raw)


class CompareTest(unittest.TestCase):
    def test_build_metadata_ignored(self):
        self.assertEqual(compare_versions("1.0.0+build.1", "1.0.0+build.9"), 0)
        self.assertEqual(compare_versions("1.0.0+aaa", "1.0.0"), 0)
        self.assertEqual(compare_versions("1.2.3-x+1", "1.2.3-x+2"), 0)

    def test_core_order(self):
        ordered = ["0.0.0", "0.0.1", "0.1.0", "0.2.0", "1.0.0", "1.0.1", "1.1.0", "2.0.0"]
        for a, b in zip(ordered, ordered[1:]):
            self.assertEqual(compare_versions(a, b), -1, f"{a} < {b}")
            self.assertEqual(compare_versions(b, a), 1)

    def test_prerelease_below_release(self):
        self.assertEqual(compare_versions("1.0.0-rc.1", "1.0.0"), -1)
        self.assertEqual(compare_versions("1.0.0", "1.0.0-rc.1"), 1)

    def test_prerelease_identifier_rules(self):
        # Numeric identifiers compare numerically, not lexicographically.
        self.assertEqual(compare_versions("1.0.0-2", "1.0.0-10"), -1)
        self.assertEqual(compare_versions("1.0.0-10", "1.0.0-2"), 1)
        self.assertEqual(compare_versions("1.0.0-0", "1.0.0-1"), -1)
        # Numeric always < alphanumeric.
        self.assertEqual(compare_versions("1.0.0-9", "1.0.0-alpha"), -1)
        self.assertEqual(compare_versions("1.0.0-0", "1.0.0-0a"), -1)
        self.assertEqual(compare_versions("1.0.0-1", "1.0.0-alpha"), -1)
        # Alphanumeric identifiers compare in ASCII order.
        self.assertEqual(compare_versions("1.0.0-alpha", "1.0.0-beta"), -1)
        self.assertEqual(compare_versions("1.0.0-alpha.1", "1.0.0-alpha.2"), -1)
        self.assertEqual(compare_versions("1.0.0-alpha.1", "1.0.0-beta.1"), -1)
        # Fewer identifiers sort first when all leading ones match.
        self.assertEqual(compare_versions("1.0.0-alpha", "1.0.0-alpha.1"), -1)
        self.assertEqual(compare_versions("1.0.0-alpha.1", "1.0.0-alpha"), 1)
        # The sentinel 0 is the lowest prerelease of a core triple.
        self.assertEqual(compare_versions("0.3.0-0", "0.3.0-alpha.1"), -1)


class RangeOperatorTest(unittest.TestCase):
    def assertMatches(self, expr, versions, expected):
        matched = select_versions(expr, versions)
        self.assertEqual(matched, expected, msg=f"range {expr!r}")
        for v in versions:
            self.assertEqual(satisfies(v, expr), v in expected, msg=f"{v} in {expr}")

    def test_exact_and_bare(self):
        self.assertTrue(satisfies("1.2.3", "=1.2.3"))
        self.assertTrue(satisfies("1.2.3+build.9", "=1.2.3"))
        self.assertFalse(satisfies("1.2.4", "=1.2.3"))
        self.assertFalse(satisfies("1.2.3-alpha", "=1.2.3"))
        self.assertTrue(satisfies("1.2.3", "1.2.3"))

    def test_comparators(self):
        self.assertTrue(satisfies("1.2.4", ">1.2.3"))
        self.assertFalse(satisfies("1.2.3", ">1.2.3"))
        self.assertTrue(satisfies("1.2.3", ">=1.2.3"))
        self.assertFalse(satisfies("1.2.2", ">=1.2.3"))
        self.assertTrue(satisfies("1.2.2", "<1.2.3"))
        self.assertFalse(satisfies("1.2.3", "<1.2.3"))
        self.assertTrue(satisfies("1.2.3", "<=1.2.3"))
        self.assertFalse(satisfies("1.2.4", "<=1.2.3"))

    def test_whitespace_and_intersection(self):
        self.assertTrue(satisfies("1.5.0", ">= 1.0.0 < 2.0.0"))
        self.assertTrue(satisfies("1.0.0", " >=1.0.0 "))
        self.assertFalse(satisfies("2.0.0", ">=1.0.0 <2.0.0"))
        self.assertTrue(satisfies("1.9.9", ">=1.0.0 <2.0.0"))
        # Operator/operand whitespace with two-char operators.
        self.assertTrue(satisfies("1.0.0", ">= 1.0.0"))
        self.assertTrue(satisfies("0.9.0", "< 1.0.0"))

    def test_tilde(self):
        self.assertMatches(
            "~1.2.3",
            ["1.2.2", "1.2.3", "1.2.9", "1.3.0"],
            ["1.2.3", "1.2.9"],
        )
        self.assertMatches(
            "~1.2",
            ["1.1.9", "1.2.0", "1.2.9", "1.3.0"],
            ["1.2.0", "1.2.9"],
        )
        self.assertMatches(
            "~1",
            ["0.9.9", "1.0.0", "1.9.9", "2.0.0"],
            ["1.0.0", "1.9.9"],
        )

    def test_caret_zero_major_rules(self):
        self.assertMatches(
            "^1.2.3",
            ["1.2.3", "1.9.9", "2.0.0", "1.2.2"],
            ["1.2.3", "1.9.9"],
        )
        self.assertMatches(
            "^0.2.3",
            ["0.2.2", "0.2.3", "0.2.9", "0.3.0", "0.1.9"],
            ["0.2.3", "0.2.9"],
        )
        self.assertMatches(
            "^0.0.3",
            ["0.0.2", "0.0.3", "0.0.4", "0.1.0"],
            ["0.0.3"],
        )
        self.assertMatches(
            "^1.2",
            ["1.2.0", "1.9.9", "2.0.0", "1.1.9"],
            ["1.2.0", "1.9.9"],
        )
        self.assertMatches(
            "^0.2",
            ["0.2.0", "0.2.9", "0.3.0", "0.1.9"],
            ["0.2.0", "0.2.9"],
        )
        self.assertMatches(
            "^0.0",
            ["0.0.0", "0.0.9", "0.1.0"],
            ["0.0.0", "0.0.9"],
        )
        self.assertMatches(
            "^0",
            ["0.0.0", "0.9.9", "1.0.0"],
            ["0.0.0", "0.9.9"],
        )
        self.assertMatches(
            "^1",
            ["1.0.0", "1.9.9", "2.0.0"],
            ["1.0.0", "1.9.9"],
        )

    def test_wildcards(self):
        all_versions = ["0.0.0", "1.0.0", "1.2.0", "1.2.3", "2.3.4", "9.9.9"]
        for expr in ("*", "x", "X"):
            self.assertMatches(expr, all_versions, all_versions)
        for expr in ("1", "1.x", "1.*", "1.X"):
            self.assertMatches(
                expr,
                ["0.9.9", "1.0.0", "1.2.3", "1.9.9", "2.0.0"],
                ["1.0.0", "1.2.3", "1.9.9"],
            )
        for expr in ("1.2", "1.2.x", "1.2.*", "1.2.X"):
            self.assertMatches(
                expr,
                ["1.1.9", "1.2.0", "1.2.3", "1.2.9", "1.3.0"],
                ["1.2.0", "1.2.3", "1.2.9"],
            )

    def test_wildcard_special_comparators(self):
        self.assertEqual(select_versions(">*", ["1.0.0", "0.0.0"]), [])
        self.assertEqual(select_versions("<*", ["1.0.0"]), [])
        self.assertEqual(
            select_versions(">=*", ["0.0.0", "9.9.9"]), ["0.0.0", "9.9.9"]
        )
        self.assertEqual(
            select_versions("<=*", ["0.0.0", "9.9.9"]), ["0.0.0", "9.9.9"]
        )

    def test_hyphen_ranges(self):
        self.assertMatches(
            "1.0.0 - 2.3.4",
            ["0.9.9", "1.0.0", "1.5.0", "2.0.0", "2.3.4", "2.3.5", "2.4.0"],
            ["1.0.0", "1.5.0", "2.0.0", "2.3.4"],
        )
        # Partial endpoints follow the documented partial desugaring:
        # >=1.2.0 and <=2.0 -> <2.1.0-0.
        self.assertMatches(
            "1.2 - 2.0",
            ["1.1.9", "1.2.0", "2.0.0", "2.0.9", "2.1.0"],
            ["1.2.0", "2.0.0", "2.0.9"],
        )

    def test_union_and_intersection(self):
        self.assertMatches(
            "1.0.0 || 2.0.0",
            ["1.0.0", "1.5.0", "2.0.0", "2.5.0"],
            ["1.0.0", "2.0.0"],
        )
        self.assertMatches(
            ">=1.0.0 <2.0.0 || >=3.0.0",
            ["1.0.0", "1.9.9", "2.0.0", "3.0.0", "3.1.0"],
            ["1.0.0", "1.9.9", "3.0.0", "3.1.0"],
        )

    def test_invalid_ranges_raise(self):
        for expr in (
            "",
            "   ",
            "||",
            "^1.0.0 ||",
            "|| 1.0.0",
            "^",
            ">= ",
            "1.x.2",
            "1.*.2",
            "x.1",
            "1.2.3.*",
            "1.2-x",
            "1.2.3-",
            ">=1.2.3.4",
            "~",
            "???",
        ):
            with self.subTest(expr=expr):
                with self.assertRaises(SemverError):
                    parse_range(expr)
                with self.assertRaises(SemverError):
                    satisfies("1.2.3", expr)

    def test_compiled_range_reusable(self):
        compiled = parse_range("^1.0.0")
        self.assertTrue(satisfies("1.5.0", compiled))
        self.assertFalse(satisfies("2.0.0", compiled))
        self.assertEqual(select_versions(compiled, ["1.0.0", "2.0.0"]), ["1.0.0"])


class PrereleaseIsolationTest(unittest.TestCase):
    def test_plain_bounds_block_prereleases(self):
        # No explicit prerelease anywhere in the clause -> all pre candidates
        # are isolated even when the raw comparators would admit them.
        self.assertFalse(satisfies("1.2.3-alpha", ">=1.0.0 <2.0.0"))
        self.assertFalse(satisfies("1.2.3-alpha", "<=1.2.3"))
        self.assertFalse(satisfies("1.2.3-rc.1", "~1.2.3"))
        self.assertFalse(satisfies("0.3.0-alpha.1", "^0.2.3"))
        self.assertFalse(satisfies("1.0.0-alpha", "*"))

    def test_explicit_same_core_unlocks(self):
        expr = ">=1.2.3-alpha.1 <2.0.0"
        self.assertTrue(satisfies("1.2.3-alpha.2", expr))
        self.assertTrue(satisfies("1.2.3-beta.1", expr))
        self.assertTrue(satisfies("1.2.3", expr))
        # Same core but below the explicit lower bound still fails.
        self.assertFalse(satisfies("1.2.3-alpha.0", expr))
        # Different core triples are never unlocked by this clause.
        self.assertFalse(satisfies("1.2.4-alpha.1", expr))
        self.assertFalse(satisfies("2.0.0-alpha.1", expr))

    def test_unlock_is_per_branch(self):
        expr = ">=1.2.3-alpha.1 <2.0.0 || ^3.0.0"
        self.assertTrue(satisfies("1.2.3-alpha.2", expr))
        self.assertFalse(satisfies("3.0.0-alpha.1", expr))
        self.assertTrue(satisfies("3.0.0", expr))
        # A prerelease explicitly named in the second branch unlocks it.
        expr2 = ">=1.0.0 || ^3.0.0-alpha.0"
        self.assertTrue(satisfies("3.0.0-alpha.5", expr2))

    def test_caret_zero_prerelease_unlock_core(self):
        expr = "^0.2.3-alpha.1"
        self.assertTrue(satisfies("0.2.3-alpha.2", expr))
        self.assertTrue(satisfies("0.2.3", expr))
        self.assertFalse(satisfies("0.2.3-alpha.0", expr))
        self.assertFalse(satisfies("0.3.0-alpha.1", expr))


class SelectOrderingTest(unittest.TestCase):
    def test_sorted_ascending_with_stable_ties(self):
        # The three 1.2.3 variants share precedence (build ignored); stable
        # sorting keeps their input order, while 1.2.0 sorts before them and
        # 1.10.0 / 2.0.0 after.
        versions = [
            "2.0.0",
            "1.10.0",
            "1.2.0",
            "1.2.3",
            "1.2.3+build.2",
            "1.2.3+build.1",
        ]
        matched = select_versions("*", versions)
        self.assertEqual(
            matched,
            [
                "1.2.0",
                "1.2.3",
                "1.2.3+build.2",
                "1.2.3+build.1",
                "1.10.0",
                "2.0.0",
            ],
        )

    def test_matched_order_full(self):
        versions = ["1.0.0", "1.2.3", "1.10.0", "2.0.0", "0.9.0"]
        self.assertEqual(
            select_versions("*", versions),
            ["0.9.0", "1.0.0", "1.2.3", "1.10.0", "2.0.0"],
        )


class StrictFixtureReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = strict_report()
        cls.results = cls.report["results"]

    def test_case_valid(self):
        self.assertTrue(self.report["valid"], msg=self.report.get("error"))
        self.assertEqual(self.report["name"], "strict_semver")
        self.assertEqual(len(self.results), 13)

    def test_strict_parse_operations(self):
        parse_results = [r for r in self.results if r["op"] == "parse"]
        self.assertFalse(parse_results[0]["ok"])  # 01.2.3
        self.assertFalse(parse_results[1]["ok"])  # 1.2.3-01
        self.assertTrue(parse_results[2]["ok"])   # 1.2.3-01a+001
        self.assertEqual(
            parse_results[2]["parsed"],
            {
                "major": 1,
                "minor": 2,
                "patch": 3,
                "prerelease": ["01a"],
                "build": ["001"],
                "canonical": "1.2.3-01a+001",
            },
        )

    def test_compare_operations(self):
        compares = [r for r in self.results if r["op"] == "compare"]
        self.assertEqual(compares[0]["result"], 0)  # build ignored
        self.assertEqual(compares[1]["result"], -1)  # numeric pre < alnum pre

    def test_match_caret_023(self):
        r = self.results[5]
        self.assertTrue(r["ok"])
        self.assertEqual(r["matched"], ["0.2.3", "0.2.9"])
        self.assertEqual(r["best_minimal"], "0.2.3")
        self.assertEqual(r["best_highest"], "0.2.9")

    def test_match_caret_003(self):
        r = self.results[6]
        self.assertEqual(r["matched"], ["0.0.3"])
        self.assertEqual(r["best_minimal"], "0.0.3")
        self.assertEqual(r["best_highest"], "0.0.3")

    def test_match_prerelease_isolation(self):
        r = self.results[7]
        self.assertEqual(
            r["matched"],
            ["1.2.3-alpha.2", "1.2.3", "1.5.0"],
        )
        self.assertEqual(r["best_minimal"], "1.2.3-alpha.2")
        self.assertEqual(r["best_highest"], "1.5.0")

    def test_match_union_hyphen(self):
        r = self.results[8]
        self.assertTrue(r["ok"])
        self.assertEqual(r["matched"], ["1.2.3", "2.0.0", "2.3.4"])
        self.assertEqual(r["best_minimal"], "1.2.3")
        self.assertEqual(r["best_highest"], "2.3.4")

    def test_resolve_minimal_backtracks(self):
        r = self.results[9]
        self.assertEqual(r["status"], "ok")
        self.assertEqual(
            r["resolved"],
            {"app": "1.1.0", "core": "2.0.0", "lib": "1.0.0"},
        )
        self.assertIsNone(r["cycle"])
        self.assertIsNone(r["conflict"])

    def test_resolve_highest(self):
        r = self.results[10]
        self.assertEqual(r["status"], "ok")
        self.assertEqual(
            r["resolved"],
            {"app": "1.1.0", "core": "2.1.0", "lib": "1.0.0"},
        )

    def test_resolve_cycle(self):
        r = self.results[11]
        self.assertEqual(r["status"], "cycle")
        self.assertIsNone(r["resolved"])
        self.assertEqual(r["cycle"], ["a", "b", "a"])
        self.assertIsNone(r["conflict"])

    def test_resolve_conflict_chain(self):
        r = self.results[12]
        self.assertEqual(r["status"], "conflict")
        self.assertIsNone(r["resolved"])
        self.assertIsNone(r["cycle"])
        self.assertEqual(
            r["conflict"],
            {
                "package": "core",
                "requirements": [
                    {"from": "a", "range": "^1.0.0"},
                    {"from": "b", "range": "^2.0.0"},
                ],
            },
        )


class BasicFixtureReportTest(unittest.TestCase):
    def test_basic_fixture(self):
        report = evaluate_case(load_fixture("basic_semver.json"))
        self.assertTrue(report["valid"], msg=report.get("error"))
        r = report["results"]
        self.assertTrue(r[0]["ok"])
        self.assertEqual(r[0]["parsed"]["canonical"], "1.2.3-alpha.1+b45")
        self.assertEqual(r[1]["result"], -1)
        self.assertEqual(r[2]["matched"], ["1.2.3", "1.9.0"])
        self.assertEqual(r[2]["best_minimal"], "1.2.3")
        self.assertEqual(r[2]["best_highest"], "1.9.0")
        self.assertEqual(r[3]["status"], "ok")
        self.assertEqual(r[3]["resolved"], {"app": "1.0.0", "core": "1.0.0"})


class SolverUnitTest(unittest.TestCase):
    def test_empty_root(self):
        self.assertEqual(
            resolve_dependencies({}, {}),
            {"status": "ok", "resolved": {}, "cycle": None, "conflict": None},
        )

    def test_unreachable_packages_omitted_and_keys_sorted(self):
        result = resolve_dependencies(
            {"app": "1.0.0"},
            {
                "app": {"1.0.0": {"core": "^1.0.0"}},
                "core": {"1.0.0": {}},
                "lonely": {"1.0.0": {}},
                "zebra": {"2.0.0": {}},
            },
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["resolved"], {"app": "1.0.0", "core": "1.0.0"})
        self.assertEqual(list(result["resolved"].keys()), ["app", "core"])

    def test_strategy_picks_extremes(self):
        registry = {
            "app": {"1.0.0": {"core": ">=1.0.0 <3.0.0"}},
            "core": {"1.0.0": {}, "1.5.0": {}, "2.0.0": {}},
        }
        minimal = resolve_dependencies({"app": "*"}, registry, "minimal")
        highest = resolve_dependencies({"app": "*"}, registry, "highest")
        self.assertEqual(minimal["resolved"]["core"], "1.0.0")
        self.assertEqual(highest["resolved"]["core"], "2.0.0")
        self.assertEqual(minimal["resolved"]["app"], "1.0.0")
        self.assertEqual(highest["resolved"]["app"], "1.0.0")

    def test_backtracking_escapes_cycle_when_alternative_exists(self):
        registry = {
            "b": {
                "1.0.0": {"a": "^1.0.0"},
                "2.0.0": {},
            },
            "a": {"1.0.0": {"b": "^1.0.0"}},
        }
        result = resolve_dependencies({"b": "*"}, registry, "minimal")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["resolved"], {"b": "2.0.0"})

    def test_cycle_three_nodes_rotated_to_lex_min(self):
        registry = {
            "a": {"1.0.0": {"b": "^1.0.0"}},
            "b": {"1.0.0": {"c": "^1.0.0"}},
            "c": {"1.0.0": {"a": "^1.0.0"}},
        }
        result = resolve_dependencies({"c": "^1.0.0"}, registry)
        self.assertEqual(result["status"], "cycle")
        cycle = result["cycle"]
        self.assertEqual(cycle[0], "a")
        self.assertEqual(cycle[-1], "a")
        self.assertEqual(sorted(set(cycle[:-1])), ["a", "b", "c"])
        self.assertEqual(len(cycle), 4)

    def test_conflict_chain_root_source_label(self):
        result = resolve_dependencies({"ghost": "^1.0.0"}, {})
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(
            result["conflict"],
            {
                "package": "ghost",
                "requirements": [{"from": "root", "range": "^1.0.0"}],
            },
        )

    def test_deepest_conflict_chain_reported(self):
        # app@1.0.0 forces core ^1; lib@1.0.0 forces core ^2; core has both
        # majors but no version satisfies both.  The violation is discovered
        # only after all three packages are chosen (deepest state).
        registry = {
            "app": {"1.0.0": {"core": "^1.0.0"}},
            "lib": {"1.0.0": {"core": "^2.0.0"}},
            "core": {"1.0.0": {}, "2.0.0": {}},
        }
        result = resolve_dependencies(
            {"app": "=1.0.0", "lib": "=1.0.0"}, registry, "minimal"
        )
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["conflict"]["package"], "core")
        self.assertEqual(
            result["conflict"]["requirements"],
            [
                {"from": "app", "range": "^1.0.0"},
                {"from": "lib", "range": "^2.0.0"},
            ],
        )

    def test_tie_precedence_keeps_registry_insertion_order(self):
        # Build-metadata variants have equal precedence; the first registry
        # key must be tried (and selected) under both strategies.
        registry = {
            "pkg": {
                "1.0.0+zeta": {},
                "1.0.0+alpha": {},
            }
        }
        for strategy in ("minimal", "highest"):
            result = resolve_dependencies({"pkg": "*"}, registry, strategy)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["resolved"]["pkg"], "1.0.0+zeta", msg=strategy)

    def test_prerelease_candidates_participate_in_solver_isolation(self):
        registry = {
            "app": {"1.0.0": {"core": ">=1.0.0-alpha.1"}},
            "core": {
                "1.0.0-alpha.1": {},
                "1.0.0-alpha.2": {},
                "1.0.0": {},
            },
        }
        minimal = resolve_dependencies({"app": "1.0.0"}, registry, "minimal")
        highest = resolve_dependencies({"app": "1.0.0"}, registry, "highest")
        self.assertEqual(minimal["resolved"]["core"], "1.0.0-alpha.1")
        self.assertEqual(highest["resolved"]["core"], "1.0.0")

    def test_shared_dependency_constraints_converge_with_backtrack(self):
        # Minimal must backtrack app from 1.0.0 (core ^1) to 1.1.0 (core ^2)
        # because the root-level lib pins core ^2.
        registry = {
            "app": {
                "1.0.0": {"core": "^1.0.0"},
                "1.1.0": {"core": "^2.0.0"},
            },
            "lib": {"1.0.0": {"core": "^2.0.0"}},
            "core": {"1.0.0": {}, "2.0.0": {}},
        }
        result = resolve_dependencies(
            {"app": "^1.0.0", "lib": "^1.0.0"}, registry, "minimal"
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            result["resolved"], {"app": "1.1.0", "core": "2.0.0", "lib": "1.0.0"}
        )

    def test_invalid_registry_version_raises(self):
        with self.assertRaises(SemverError):
            resolve_dependencies({"app": "*"}, {"app": {"1.2": {}}})

    def test_invalid_registry_range_raises(self):
        with self.assertRaises(SemverError):
            resolve_dependencies(
                {"app": "*"},
                {"app": {"1.0.0": {"core": "1.x.2"}}},
            )

    def test_invalid_root_range_raises(self):
        with self.assertRaises(SemverError):
            resolve_dependencies({"app": "^^1.0.0"}, {})

    def test_bad_strategy_raises(self):
        with self.assertRaises(SemverError):
            resolve_dependencies({}, {}, strategy="fastest")

    def test_case_with_invalid_resolve_schema_is_invalid(self):
        report = evaluate_case(
            {
                "operations": [
                    {"op": "resolve", "root": {"a": "^1.0.0"}, "registry": {"a": {"bad": {}}}}
                ]
            }
        )
        self.assertFalse(report["valid"])
        self.assertIsNotNone(report["error"])


class CliTest(unittest.TestCase):
    def test_cli_strict_fixture_exits_zero_and_reports_valid(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "semver_check.py"),
             str(FIXTURES / "strict_semver.json")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(reports[0]["name"], "strict_semver")

    def test_cli_no_arguments_exits_two(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "semver_check.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()

