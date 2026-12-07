"""Unit tests for the gitdag query engine and the gitdag_check CLI.

Expected commit sets were cross-checked against real git 2.54 repositories
built from the same graphs (git-merge-base(1) / git-rev-list(1) /
gitrevisions(7)); list order is the README repository convention rather
than git's own chronological ordering.
"""

import contextlib
import io
import json
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
sys.path.insert(0, str(ROOT))

from gitdag import GraphError, evaluate_case  # noqa: E402
from gitdag.engine import Graph  # noqa: E402
import gitdag_check  # noqa: E402


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def fixture_doc(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


STRICT_COMMITS = fixture_doc("strict_gitdag.json")["commits"]


def graph_of_fixture(name):
    return Graph(fixture_doc(name)["commits"])


def run_case(commits, queries, name="unit"):
    return evaluate_case({"name": name, "commits": commits, "queries": queries})


def result(commits, query):
    return run_case(commits, [query])["results"][0]["result"]


# A two-branch graph with two rounds of reciprocal merges (the repeated
# long-branch merging scenario from the task description).  Parent order is
# significant for ^<n> and --first-parent; ``time`` is deliberately mostly
# aligned with topology except where a test overrides it.
CRISS_COMMITS = [
    {"id": "base", "parents": [], "time": 10},
    {"id": "l1", "parents": ["base"], "time": 100},
    {"id": "r1", "parents": ["base"], "time": 110},
    {"id": "l2", "parents": ["l1"], "time": 200},
    {"id": "r2", "parents": ["r1"], "time": 210},
    {"id": "mL1", "parents": ["l2", "r2"], "time": 300},
    {"id": "mR1", "parents": ["r2", "l2"], "time": 310},
    {"id": "l3", "parents": ["mL1"], "time": 400},
    {"id": "r3", "parents": ["mR1"], "time": 410},
    {"id": "l4", "parents": ["l3"], "time": 500},
    {"id": "r4", "parents": ["r3"], "time": 510},
    {"id": "mL2", "parents": ["l4", "r4"], "time": 600},
    {"id": "mR2", "parents": ["r4", "l4"], "time": 610},
    {"id": "Ltip", "parents": ["mL2"], "time": 700},
    {"id": "Rtip", "parents": ["mR2"], "time": 710},
    {"id": "side", "parents": ["base"], "time": 900},
    {"id": "sideTip", "parents": ["side"], "time": 910},
]

# A merge whose second-parent side is a feature branch.
MERGE_SIDE_COMMITS = [
    {"id": "g", "parents": [], "time": 10},
    {"id": "m0", "parents": ["g"], "time": 100},
    {"id": "m1", "parents": ["m0"], "time": 200},
    {"id": "f0", "parents": ["g"], "time": 110},
    {"id": "f1", "parents": ["f0"], "time": 210},
    {"id": "M", "parents": ["m1", "f1"], "time": 300},
]


class BasicQueryTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_gitdag.json")
        self.assertEqual([r["result"] for r in rep["results"]],
                         [True, False, ["a"], ["c", "m", "f2", "f1"], ["f1", "a", "r"]])

    def test_ancestor_includes_self(self):
        rep = evaluate_case({"name": "t", "commits": [{"id": "r", "parents": [], "time": 1}],
                             "queries": [{"op": "is_ancestor", "a": "r", "b": "r"}]})
        self.assertIs(rep["results"][0]["result"], True)

    def test_unknown_revision(self):
        with self.assertRaises(GraphError):
            evaluate_case({"name": "t", "commits": [{"id": "r", "parents": [], "time": 1}],
                           "queries": [{"op": "rev_list", "spec": "nope"}]})

    def test_lookup_is_revision_resolver(self):
        g = graph_of_fixture("basic_gitdag.json")
        self.assertEqual(g.lookup("c~1"), "m")  # c -> its first parent m
        self.assertEqual(g.lookup("c~2"), "b")  # m's first parent is b (parents [b, f2])
        self.assertEqual(g.lookup("m^2"), "f2")  # second parent of the merge


class StrictFixtureTest(unittest.TestCase):
    """The shipped strict fixture exercises every new capability end to end."""

    def setUp(self):
        self.rep = load("strict_gitdag.json")

    def test_report_valid_and_ordered(self):
        self.assertTrue(self.rep["valid"])
        self.assertIsNone(self.rep["error"])
        self.assertEqual([r["op"] for r in self.rep["results"]],
                         ["merge_base", "merge_base", "merge_base", "merge_base",
                          "independent", "rev_list", "rev_list", "rev_list",
                          "rev_list", "rev_list", "is_ancestor"])

    def test_all_strict_results_match_git_and_readme_order(self):
        results = [r["result"] for r in self.rep["results"]]
        self.assertEqual(results, [
            ["x"],                                  # merge_base a3 x3, default -> first
            ["x", "a"],                             # merge_base --all (criss-cross bases)
            ["x", "a"],                             # 3 tips, non-octopus first-vs-rest
            ["r"],                                  # --octopus of a3 x3 y
            ["a2"],                                 # --independent a x a2 r
            ["x3", "a3", "x2", "a2"],              # a3...x3 symmetric difference
            ["a3", "a2"],                           # x..a3 --ancestry-path
            ["a3", "a2", "a"],                      # x3~2..a3 (suffix endpoint)
            ["t", "s", "a3"],                      # a2..t; topology beats stale time 50
            ["t", "s", "a3", "a2"],                # t ^a --first-parent skips x via a2^2
            True,                                   # a3~1^2 is x, ancestor of x3^1=x2
        ])

    def test_strict_ancestor_suffix_query(self):
        g = graph_of_fixture("strict_gitdag.json")
        self.assertEqual(g.resolve("a3~1^2"), "x")
        self.assertEqual(g.resolve("x3^1"), "x2")
        self.assertTrue(g.ancestors("x2") >= {"x", "a"})


class RevisionResolutionTest(unittest.TestCase):
    def setUp(self):
        self.g = graph_of_fixture("strict_gitdag.json")

    def test_plain_id(self):
        self.assertEqual(self.g.resolve("a3"), "a3")

    def test_caret_parent_forms(self):
        self.assertEqual(self.g.resolve("x3^1"), "x2")
        self.assertEqual(self.g.resolve("x2^2"), "a")   # parents ordered [x, a]
        self.assertEqual(self.g.resolve("a2^2"), "x")   # parents ordered [a, x]
        self.assertEqual(self.g.resolve("a^"), "r")     # bare ^ == ^1
        self.assertEqual(self.g.resolve("a3^0"), "a3")  # ^0 is the commit itself
        self.assertEqual(self.g.resolve("r^0"), "r")

    def test_tilde_first_parent_forms(self):
        self.assertEqual(self.g.resolve("a3~1"), "a2")
        self.assertEqual(self.g.resolve("a3~2"), "a")   # a3 -> a2 -> first parent a
        self.assertEqual(self.g.resolve("x3~2"), "x")   # x3 -> x2 -> first parent x
        self.assertEqual(self.g.resolve("a~"), "r")     # bare ~ == ~1
        self.assertEqual(self.g.resolve("r~0"), "r")

    def test_chained_suffixes(self):
        self.assertEqual(self.g.resolve("a3~1^2"), "x")   # a2's 2nd parent
        self.assertEqual(self.g.resolve("a3~1^1"), "a")   # a2's 1st parent
        self.assertEqual(self.g.resolve("x3~1^2"), "a")   # x2^2 = a

    def test_unresolvable_revisions_raise_schema_error(self):
        for rev in ["ghost", "", "a3^9", "a^3", "r^1", "r~1", "a~9", "a!1", "a~x", "^a"]:
            with self.subTest(rev=rev):
                with self.assertRaises(GraphError):
                    self.g.resolve(rev)


class MergeBaseQueryTest(unittest.TestCase):
    def test_single_common_ancestor(self):
        commits = [
            {"id": "r", "parents": [], "time": 1},
            {"id": "a", "parents": ["r"], "time": 2},
            {"id": "b", "parents": ["a"], "time": 3},
            {"id": "f", "parents": ["a"], "time": 4},
            {"id": "m", "parents": ["b", "f"], "time": 5},
        ]
        self.assertEqual(result(commits, {"op": "merge_base", "commits": ["b", "f"]}), ["a"])
        self.assertEqual(result(commits, {"op": "merge_base", "commits": ["m", "r"]}), ["r"])

    def test_criss_cross_has_multiple_best_bases(self):
        g = Graph(CRISS_COMMITS)
        # The raw intersection contains many ancestors; only maximal ones are bases.
        common = g.ancestors("Ltip") & g.ancestors("Rtip")
        self.assertIn("base", common)
        self.assertIn("mL1", common)  # old round merge is common but dominated by l4/r4
        self.assertEqual(
            result(CRISS_COMMITS, {"op": "merge_base", "commits": ["Ltip", "Rtip"], "all": True}),
            ["r4", "l4"])  # incomparable -> time desc (510 > 500), then id

    def test_default_keeps_first_after_readme_sort(self):
        # git itself leaves the choice among equal-best bases unspecified; the
        # README contract deterministically sorts and keeps the first.
        self.assertEqual(
            result(CRISS_COMMITS, {"op": "merge_base", "commits": ["mL1", "mR1"]}),
            ["r2"])  # best bases {l2(t200), r2(t210)} -> r2 first
        self.assertEqual(
            result(CRISS_COMMITS, {"op": "merge_base", "commits": ["mL1", "mR1"], "all": True}),
            ["r2", "l2"])

    def test_octopus_intersects_all_tips(self):
        self.assertEqual(
            result(CRISS_COMMITS,
                   {"op": "merge_base", "commits": ["Ltip", "Rtip", "sideTip"],
                    "octopus": True, "all": True}),
            ["base"])

    def test_multi_commit_without_octopus_uses_first_vs_rest(self):
        # git merge-base A B C == merge-base(A, hypothetical merge of B and C).
        self.assertEqual(
            result(CRISS_COMMITS,
                   {"op": "merge_base", "commits": ["Ltip", "Rtip", "sideTip"], "all": True}),
            ["r4", "l4"])
        self.assertEqual(
            result(CRISS_COMMITS,
                   {"op": "merge_base", "commits": ["Ltip", "Rtip", "sideTip"]}),
            ["r4"])

    def test_merge_base_requires_two_revisions(self):
        with self.assertRaises(GraphError):
            result(CRISS_COMMITS, {"op": "merge_base", "commits": ["Ltip"]})
        with self.assertRaises(GraphError):
            result(CRISS_COMMITS, {"op": "merge_base", "commits": ["Ltip", "ghost"]})

    def test_merge_base_flag_must_be_boolean(self):
        with self.assertRaises(GraphError):
            result(CRISS_COMMITS,
                   {"op": "merge_base", "commits": ["Ltip", "Rtip"], "all": "true"})


class IndependentQueryTest(unittest.TestCase):
    def test_keeps_tips_not_reachable_from_others(self):
        self.assertEqual(
            result(CRISS_COMMITS,
                   {"op": "independent",
                    "commits": ["Ltip", "Rtip", "mL1", "mR1", "l4", "r4", "base", "sideTip"]}),
            ["sideTip", "Rtip", "Ltip"])  # antichain -> time desc, id asc

    def test_ancestors_are_removed(self):
        commits = [
            {"id": "r", "parents": [], "time": 1},
            {"id": "a", "parents": ["r"], "time": 2},
            {"id": "b", "parents": ["a"], "time": 3},
        ]
        self.assertEqual(result(commits, {"op": "independent", "commits": ["r", "a", "b"]}), ["b"])
        self.assertEqual(result(commits, {"op": "independent", "commits": ["a", "b"]}), ["b"])

    def test_single_commit_and_duplicates(self):
        self.assertEqual(result(CRISS_COMMITS, {"op": "independent", "commits": ["l4"]}), ["l4"])
        self.assertEqual(
            result(CRISS_COMMITS, {"op": "independent", "commits": ["l4", "l4", "r4"]}),
            ["r4", "l4"])  # l4 and r4 incomparable; times 500 < 510

    def test_requires_at_least_one(self):
        with self.assertRaises(GraphError):
            result(CRISS_COMMITS, {"op": "independent", "commits": []})
        with self.assertRaises(GraphError):
            result(CRISS_COMMITS, {"op": "independent", "commits": ["ghost"]})


class RevListQueryTest(unittest.TestCase):
    def test_bare_revision_lists_reachable_chain(self):
        self.assertEqual(
            result(CRISS_COMMITS, {"op": "rev_list", "spec": "l4"}),
            ["l4", "l3", "mL1", "r2", "l2", "r1", "l1", "base"])

    def test_caret_exclusion_token(self):
        # Ltip reachable set minus r4's full ancestry leaves the left chain.
        self.assertEqual(
            result(CRISS_COMMITS, {"op": "rev_list", "spec": "Ltip ^r4"}),
            ["Ltip", "mL2", "l4", "l3", "mL1"])
        # Equivalent to the two-dot range below.
        self.assertEqual(
            result(CRISS_COMMITS, {"op": "rev_list", "spec": "^l4 Ltip"}),
            result(CRISS_COMMITS, {"op": "rev_list", "spec": "l4..Ltip"}))

    def test_two_dot_range_set_and_order(self):
        self.assertEqual(
            result(CRISS_COMMITS, {"op": "rev_list", "spec": "l4..Ltip"}),
            ["Ltip", "mL2", "r4", "r3", "mR1"])
        self.assertEqual(
            result(MERGE_SIDE_COMMITS, {"op": "rev_list", "spec": "m1..M"}),
            ["M", "f1", "f0"])  # merge brings in the whole second-parent side

    def test_three_dot_is_symmetric_difference(self):
        self.assertEqual(
            result(CRISS_COMMITS, {"op": "rev_list", "spec": "Ltip...Rtip"}),
            ["Rtip", "Ltip", "mR2", "mL2"])
        # With one tip an ancestor of the other, ... equals the non-common side.
        self.assertEqual(
            result(MERGE_SIDE_COMMITS, {"op": "rev_list", "spec": "M...m1"}),
            ["M", "f1", "f0"])

    def test_mixed_tokens_are_one_set_expression(self):
        # foo bar ^baz semantics: union positives, subtract exclusion reachability.
        got = result(CRISS_COMMITS, {"op": "rev_list", "spec": "l2 r2 ^base"})
        self.assertEqual(set(got), {"l2", "l1", "r2", "r1"})
        # Ordering still follows the README chain convention.
        self.assertEqual(got, ["r2", "l2", "r1", "l1"])

    def test_suffix_endpoints_in_ranges(self):
        g = Graph(STRICT_COMMITS)
        self.assertEqual(g.resolve("x3~2"), "x")
        self.assertEqual(
            result(STRICT_COMMITS, {"op": "rev_list", "spec": "x3~2..a3"}),
            ["a3", "a2", "a"])

    def test_ancestry_path_two_dot(self):
        self.assertEqual(
            result(CRISS_COMMITS,
                   {"op": "rev_list", "spec": "l4..Ltip", "ancestry_path": True}),
            ["Ltip", "mL2"])  # only commits on paths from excluded end l4 to Ltip
        self.assertEqual(
            result(CRISS_COMMITS,
                   {"op": "rev_list", "spec": "l4..Rtip", "ancestry_path": True}),
            ["Rtip", "mR2"])
        # The caret-token form uses the excluded revision as the anchor too.
        self.assertEqual(
            result(CRISS_COMMITS,
                   {"op": "rev_list", "spec": "^l4 Ltip", "ancestry_path": True}),
            ["Ltip", "mL2"])

    def test_ancestry_path_prunes_unrelated_merged_side(self):
        # Base range l4..Ltip also contains the merged-in right chain
        # {r4, r3, mR1}; with the excluded end l4 as anchor (and an extra
        # ^mL1 exclusion already contained in l4's ancestry), ancestry-path
        # keeps only commits on the l4 -> Ltip path, matching git.
        got = result(CRISS_COMMITS,
                     {"op": "rev_list", "spec": "l4..Ltip ^mL1", "ancestry_path": True})
        self.assertEqual(got, ["Ltip", "mL2"])
        got_caret = result(CRISS_COMMITS,
                           {"op": "rev_list", "spec": "^l4 ^mL1 Ltip", "ancestry_path": True})
        self.assertEqual(got_caret, ["Ltip", "mL2"])

    def test_ancestry_path_requires_exclusion_end(self):
        for spec in ["Ltip", "Ltip...Rtip", "Ltip Rtip"]:
            with self.subTest(spec=spec):
                with self.assertRaises(GraphError):
                    result(CRISS_COMMITS,
                           {"op": "rev_list", "spec": spec, "ancestry_path": True})

    def test_first_parent_follows_only_first_parents_for_includes(self):
        # Strict fixture: t's first-parent chain passes through a2 -> a,
        # skipping x which is a2's second parent.
        self.assertEqual(
            result(STRICT_COMMITS, {"op": "rev_list", "spec": "t ^a", "first_parent": True}),
            ["t", "s", "a3", "a2"])
        # Without the flag the second-parent side x is included.
        plain = result(STRICT_COMMITS, {"op": "rev_list", "spec": "t ^a"})
        self.assertIn("x", plain)
        self.assertEqual(set(plain), {"t", "s", "a3", "a2", "x"})

    def test_first_parent_strips_merged_feature_side_in_range(self):
        self.assertEqual(
            result(MERGE_SIDE_COMMITS,
                   {"op": "rev_list", "spec": "m1..M", "first_parent": True}),
            ["M"])
        self.assertEqual(
            result(MERGE_SIDE_COMMITS,
                   {"op": "rev_list", "spec": "M...m1", "first_parent": True}),
            ["M"])

    def test_first_parent_keeps_full_exclusion_graph(self):
        # Matches git's default: --first-parent limits inclusion only; the
        # ^r4 exclusion still walks both parents of mR1 (reaching l2/l1).
        self.assertEqual(
            result(CRISS_COMMITS,
                   {"op": "rev_list", "spec": "Ltip ^r4", "first_parent": True}),
            ["Ltip", "mL2", "l4", "l3", "mL1"])

    def test_bad_specs_raise_schema_error(self):
        for query in [
            {"op": "rev_list", "spec": ""},
            {"op": "rev_list", "spec": "   "},
            {"op": "rev_list", "spec": "ghost"},
            {"op": "rev_list", "spec": "a..ghost"},
            {"op": "rev_list", "spec": "Ltip.."},
            {"op": "rev_list", "spec": "..Ltip"},
            {"op": "rev_list", "spec": "Ltip...Rtip", "ancestry_path": "yes"},
            {"op": "rev_list", "spec": "Ltip", "first_parent": 1},
        ]:
            with self.subTest(query=query):
                with self.assertRaises(GraphError):
                    result(CRISS_COMMITS, query)


class OrderingContractTest(unittest.TestCase):
    def test_descendant_always_before_ancestor_even_when_time_inverted(self):
        # s is a child of a but has a much smaller time (allowed by README).
        commits = [
            {"id": "r", "parents": [], "time": 100},
            {"id": "a", "parents": ["r"], "time": 400},
            {"id": "s", "parents": ["a"], "time": 50},
        ]
        g = Graph(commits)
        self.assertEqual(g.order(["s", "a", "r"]), ["s", "a", "r"])
        # The a2..t style chain through the shipped strict fixture.
        strict = graph_of_fixture("strict_gitdag.json")
        ordered = strict.order(["t", "a3", "s"])
        self.assertEqual(ordered, ["t", "s", "a3"])
        positions = {cid: i for i, cid in enumerate(ordered)}
        self.assertLess(positions["s"], positions["a3"])

    def test_incomparable_commits_use_time_then_id(self):
        commits = [
            {"id": "r", "parents": [], "time": 1},
            {"id": "hi", "parents": ["r"], "time": 300},
            {"id": "lo", "parents": ["r"], "time": 200},
            {"id": "eq_b", "parents": ["r"], "time": 250},
            {"id": "eq_a", "parents": ["r"], "time": 250},
        ]
        g = Graph(commits)
        self.assertEqual(g.order(["lo", "hi"]), ["hi", "lo"])
        self.assertEqual(g.order(["eq_b", "eq_a"]), ["eq_a", "eq_b"])

    def test_ready_set_priority_with_mixed_constraints(self):
        # S = {a (t400, ancestor of s t50), s (child of a), b (independent t200)}.
        # Initially s and b are emittable; time priority picks b first, then s,
        # then a once its descendant s is placed.
        commits = [
            {"id": "r", "parents": [], "time": 100},
            {"id": "a", "parents": ["r"], "time": 400},
            {"id": "s", "parents": ["a"], "time": 50},
            {"id": "b", "parents": ["r"], "time": 200},
        ]
        self.assertEqual(Graph(commits).order(["a", "s", "b"]), ["b", "s", "a"])

    def test_order_is_deterministic_and_satisfies_all_pairs(self):
        rng = random.Random(20261208)
        for trial in range(50):
            n = rng.randint(2, 40)
            commits = []
            for i in range(n):
                parents = []
                if i > 0:
                    k = rng.randint(1, min(2, i))
                    parents = ["c%d" % j for j in rng.sample(range(i), k)]
                commits.append({"id": "c%d" % i, "parents": parents,
                                "time": rng.randint(0, 1000)})
            g = Graph(commits)
            ids = ["c%d" % i for i in range(n)]
            first = g.order(ids)
            second = g.order(list(reversed(ids)))
            self.assertEqual(first, second)  # independent of input order
            self.assertEqual(sorted(first), sorted(ids))
            pos = {cid: i for i, cid in enumerate(first)}
            for descendant in ids:
                for ancestor in g.ancestors(descendant):
                    if ancestor in pos and ancestor != descendant:
                        self.assertLess(pos[descendant], pos[ancestor],
                                        "descendant %s must precede ancestor %s"
                                        % (descendant, ancestor))

    def test_empty_list(self):
        self.assertEqual(Graph([{"id": "r", "parents": [], "time": 0}]).order([]), [])


class SchemaValidationTest(unittest.TestCase):
    VALID_COMMITS = [{"id": "r", "parents": [], "time": 1}]

    def assertInvalid(self, case):
        with self.assertRaises(GraphError):
            evaluate_case(case)

    def test_top_level_shape(self):
        self.assertInvalid([])
        self.assertInvalid({})
        self.assertInvalid({"name": "", "commits": self.VALID_COMMITS,
                            "queries": [{"op": "is_ancestor", "a": "r", "b": "r"}]})
        self.assertInvalid({"name": "t", "commits": [],
                            "queries": [{"op": "is_ancestor", "a": "r", "b": "r"}]})
        self.assertInvalid({"name": "t", "commits": self.VALID_COMMITS, "queries": []})
        self.assertInvalid({"name": "t", "commits": "nope", "queries": [{}]})

    def test_commit_id_rules(self):
        bad_ids = ["", "a b", "a.b", "a/b", "a@1", "id!"]
        for bad in bad_ids:
            with self.subTest(bad=bad):
                self.assertInvalid({"name": "t",
                                    "commits": [{"id": bad, "parents": [], "time": 1}],
                                    "queries": [{"op": "is_ancestor", "a": bad, "b": bad}]})
        self.assertInvalid({"name": "t", "commits": [
            {"id": "a", "parents": [], "time": 1},
            {"id": "a", "parents": [], "time": 2}], "queries": []})

    def test_time_rules(self):
        for bad_time in [-1, 1.5, "1", True, None]:
            with self.subTest(time=bad_time):
                self.assertInvalid({"name": "t",
                                     "commits": [{"id": "r", "parents": [], "time": bad_time}],
                                     "queries": [{"op": "is_ancestor", "a": "r", "b": "r"}]})

    def test_parent_rules(self):
        base = {"name": "t", "queries": []}
        # unknown parent
        self.assertInvalid({**base, "commits": [
            {"id": "a", "parents": ["ghost"], "time": 1}]})
        # duplicate parent
        self.assertInvalid({**base, "commits": [
            {"id": "r", "parents": [], "time": 1},
            {"id": "a", "parents": ["r", "r"], "time": 2}]})
        # self parent
        self.assertInvalid({**base, "commits": [
            {"id": "a", "parents": ["a"], "time": 1}]})
        # non-string parent
        self.assertInvalid({**base, "commits": [
            {"id": "a", "parents": [3], "time": 1}]})
        # cycle
        self.assertInvalid({**base, "commits": [
            {"id": "a", "parents": ["b"], "time": 1},
            {"id": "b", "parents": ["a"], "time": 2}]})

    def test_query_shape_and_op(self):
        self.assertInvalid({"name": "t", "commits": self.VALID_COMMITS,
                            "queries": ["not-an-object"]})
        self.assertInvalid({"name": "t", "commits": self.VALID_COMMITS,
                            "queries": [{"op": "frobnicate"}]})
        self.assertInvalid({"name": "t", "commits": self.VALID_COMMITS,
                            "queries": [{"op": "is_ancestor", "a": "r"}]})
        self.assertInvalid({"name": "t", "commits": self.VALID_COMMITS,
                            "queries": [{"op": "is_ancestor", "a": "r", "b": "ghost"}]})


class CliTest(unittest.TestCase):
    def test_no_args_prints_usage_and_exits_2(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = gitdag_check.main([])
        self.assertEqual(rc, 2)
        self.assertIn("usage", stderr.getvalue())

    def test_fixture_files_produce_ordered_json_array_and_exit_0(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = gitdag_check.main([str(FIXTURES / "basic_gitdag.json"),
                                    str(FIXTURES / "strict_gitdag.json")])
        self.assertEqual(rc, 0)
        reports = json.loads(stdout.getvalue())
        self.assertIsInstance(reports, list)
        self.assertEqual([r["file"] for r in reports],
                         ["basic_gitdag.json", "strict_gitdag.json"])
        self.assertTrue(all(r["valid"] for r in reports))
        self.assertIsNone(reports[0]["error"])
        self.assertEqual(len(reports[1]["results"]), 11)
        # Report contract fields.
        self.assertEqual(set(reports[0]), {"file", "name", "valid", "error", "results"})

    def test_schema_error_report_and_exit_1(self):
        tmpdir = Path(tempfile.mkdtemp(dir=str(ROOT), prefix="gitdag-test-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), ignore_errors=True)
        bad = tmpdir / "bad_case.json"
        bad.write_text(json.dumps({
            "name": "bad_case",
            "commits": [{"id": "r", "parents": [], "time": 1}],
            "queries": [{"op": "merge_base", "commits": ["r"]}],
        }), encoding="utf-8")
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = gitdag_check.main([str(bad)])
        self.assertEqual(rc, 1)
        reports = json.loads(stdout.getvalue())
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["file"], "bad_case.json")
        self.assertEqual(report["name"], "bad_case")
        self.assertFalse(report["valid"])
        self.assertIsNone(report["results"])
        self.assertIsInstance(report["error"], str)
        self.assertTrue(report["error"])

    def test_missing_and_malformed_files_exit_1(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = gitdag_check.main([str(ROOT / "definitely-missing-gitdag.json")])
        self.assertEqual(rc, 1)
        report = json.loads(stdout.getvalue())[0]
        self.assertFalse(report["valid"])
        self.assertIsNone(report["results"])
        self.assertTrue(report["error"])

        tmpdir = Path(tempfile.mkdtemp(dir=str(ROOT), prefix="gitdag-test-"))
        self.addCleanup(shutil.rmtree, str(tmpdir), ignore_errors=True)
        malformed = tmpdir / "malformed.json"
        malformed.write_text("{not json", encoding="utf-8")
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            rc = gitdag_check.main([str(malformed)])
        self.assertEqual(rc, 1)
        report = json.loads(stdout.getvalue())[0]
        self.assertFalse(report["valid"])
        self.assertEqual(report["name"], "malformed")


if __name__ == "__main__":
    unittest.main()
