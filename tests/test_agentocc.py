import json
import unittest
from pathlib import Path

from agentocc import BoardError, evaluate_case, three_way_merge

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def op(kind, agent, now, **extra):
    return {"op": kind, "agent": agent, "now": now, **extra}


class BasicBoardTest(unittest.TestCase):
    def test_basic_codes(self):
        rep = load("basic_agentocc.json")
        self.assertEqual([r["code"] for r in rep["results"]],
                         ["OK", "LEASE_HELD", "OK", "MERGED", "VERSION_CONFLICT", "MERGED", "OK"])
        self.assertEqual(rep["results"][0]["token"], 1)

    def test_basic_final_state(self):
        rep = load("basic_agentocc.json")
        self.assertIsNone(rep["lease"])
        self.assertEqual(rep["version"], 3)
        self.assertEqual(rep["doc"], {"task": "summarize", "status": "done", "notes": ["draft"]})

    def test_unknown_op(self):
        with self.assertRaises(BoardError):
            evaluate_case({"name": "t", "operations": [{"op": "STEAL", "agent": "a", "now": 0}]})


class StrictFixtureTest(unittest.TestCase):
    def test_strict_codes(self):
        rep = load("strict_agentocc.json")
        self.assertTrue(rep["valid"])
        self.assertEqual(
            [r["code"] for r in rep["results"]],
            ["OK", "OK", "STALE_FENCING_TOKEN", "OK", "OK", "MERGED",
             "CONFLICT", "NO_LEASE", "OK"],
        )

    def test_lease_rotates_fencing_tokens(self):
        rep = load("strict_agentocc.json")
        self.assertEqual(rep["fencing_token"], 3)
        self.assertEqual(rep["lease"], {"agent": "planner", "token": 3, "expires": 50})

    def test_conflict_pointers_are_escaped_and_sorted(self):
        rep = load("strict_agentocc.json")
        self.assertEqual(rep["results"][6]["conflicts"],
                         ["/cfg/a~1b", "/cfg/m~0n/x"])
        # Conflicts leave the current document and version untouched.
        self.assertEqual(rep["version"], 2)
        self.assertEqual(rep["doc"]["cfg"], {"m~n": {"x": 5}, "a/b": 2})

    def test_recursive_merge_keeps_disjoint_nested_edits(self):
        rep = load("strict_agentocc.json")
        self.assertEqual(rep["results"][5]["code"], "MERGED")
        self.assertEqual(rep["doc"]["plan"]["steps"], ["a", "b"])
        self.assertEqual(rep["doc"]["plan"]["owner"], "coder")


class LeaseTransferTest(unittest.TestCase):
    def test_transfer_rotates_token_and_owner(self):
        rep = evaluate_case({
            "name": "handoff",
            "operations": [
                op("ACQUIRE", "planner", 0, ttl=10),
                op("TRANSFER", "planner", 1, token=1, to="coder"),
                op("WRITE", "planner", 2, token=1, base_version=0, doc={"a": 1}),
                op("WRITE", "coder", 3, token=2, base_version=0, doc={"a": 1}),
            ],
        })
        codes = [r["code"] for r in rep["results"]]
        self.assertEqual(codes, ["OK", "OK", "STALE_FENCING_TOKEN", "OK"])
        transfer = rep["results"][1]
        self.assertEqual(transfer["token"], 2)
        self.assertEqual(transfer["expires"], 31)
        self.assertEqual(rep["lease"]["agent"], "coder")

    def test_transfer_requires_holder_token(self):
        rep = evaluate_case({
            "name": "handoff-bad",
            "operations": [
                op("ACQUIRE", "planner", 0),
                op("TRANSFER", "planner", 1, token=99, to="coder"),
            ],
        })
        self.assertEqual(rep["results"][1]["code"], "STALE_FENCING_TOKEN")
        self.assertEqual(rep["lease"]["agent"], "planner")

    def test_renew_and_release_reject_stale_token(self):
        rep = evaluate_case({
            "name": "stale-ops",
            "operations": [
                op("ACQUIRE", "planner", 0, ttl=100),
                op("RELEASE", "planner", 1, token=1),
                op("ACQUIRE", "planner", 2, ttl=100),
                op("RENEW", "planner", 3, token=1, ttl=10),
            ],
        })
        self.assertEqual([r["code"] for r in rep["results"]],
                         ["OK", "OK", "OK", "STALE_FENCING_TOKEN"])

    def test_lease_expires_on_ttl_boundary(self):
        # Validity is [now, now+ttl): the lease is gone exactly at expires.
        rep = evaluate_case({
            "name": "boundary",
            "operations": [
                op("ACQUIRE", "planner", 0, ttl=5),
                op("RELEASE", "planner", 5, token=1),
                op("ACQUIRE", "coder", 5),
            ],
        })
        self.assertEqual([r["code"] for r in rep["results"]],
                         ["OK", "NO_LEASE", "OK"])
        self.assertEqual(rep["lease"], {"agent": "coder", "token": 2, "expires": 35})


class VersionControlTest(unittest.TestCase):
    def test_future_base_version_is_bad_version(self):
        rep = evaluate_case({
            "name": "future",
            "operations": [
                op("ACQUIRE", "a", 0),
                op("WRITE", "a", 1, token=1, base_version=5, doc={"x": 1}),
            ],
        })
        self.assertEqual(rep["results"][1]["code"], "BAD_VERSION")
        self.assertEqual(rep["version"], 0)

    def test_stale_write_without_merge_is_version_conflict(self):
        rep = evaluate_case({
            "name": "no-merge",
            "operations": [
                op("ACQUIRE", "a", 0),
                op("WRITE", "a", 1, token=1, base_version=0, doc={"x": 1}),
                op("WRITE", "a", 2, token=1, base_version=0, merge=False, doc={"y": 2}),
            ],
        })
        self.assertEqual([r["code"] for r in rep["results"]],
                         ["OK", "OK", "VERSION_CONFLICT"])

    def test_disjoint_top_level_edits_merge(self):
        rep = evaluate_case({
            "name": "disjoint",
            "operations": [
                op("ACQUIRE", "a", 0),
                op("WRITE", "a", 1, token=1, base_version=0, doc={"x": 1}),
                op("WRITE", "a", 2, token=1, base_version=0, doc={"y": 2}),
            ],
        })
        self.assertEqual(rep["results"][2]["code"], "MERGED")
        self.assertEqual(rep["doc"], {"x": 1, "y": 2})


class ThreeWayMergeTest(unittest.TestCase):
    def test_recurses_into_nested_objects(self):
        base = {"cfg": {"a": 1, "b": 1}}
        ours = {"cfg": {"a": 2, "b": 1}}
        theirs = {"cfg": {"a": 1, "b": 3}}
        merged, conflicts = three_way_merge(base, ours, theirs)
        self.assertEqual(merged, {"cfg": {"a": 2, "b": 3}})
        self.assertEqual(conflicts, [])

    def test_reports_nested_conflict_pointer(self):
        base = {"cfg": {"a": 1}}
        ours = {"cfg": {"a": 2}}
        theirs = {"cfg": {"a": 3}}
        merged, conflicts = three_way_merge(base, ours, theirs)
        self.assertEqual(conflicts, ["/cfg/a"])
        self.assertEqual(merged, {"cfg": {"a": 2}})

    def test_escapes_pointer_reference_tokens(self):
        base = {"a/b": 1, "m~n": 1}
        ours = {"a/b": 2, "m~n": 2}
        theirs = {"a/b": 3, "m~n": 3}
        _, conflicts = three_way_merge(base, ours, theirs)
        self.assertEqual(sorted(conflicts), ["/a~1b", "/m~0n"])

    def test_arrays_are_atomic(self):
        base = {"items": [1]}
        ours = {"items": [1, 2]}
        theirs = {"items": [1, 3]}
        _, conflicts = three_way_merge(base, ours, theirs)
        self.assertEqual(conflicts, ["/items"])

    def test_null_deletes_member(self):
        base = {"a": 1, "b": 2}
        ours = {"a": 1, "b": 2}
        theirs = {"a": None, "b": 2}
        merged, conflicts = three_way_merge(base, ours, theirs)
        self.assertEqual(merged, {"b": 2})
        self.assertEqual(conflicts, [])


class SchemaValidationTest(unittest.TestCase):
    def test_rejects_unknown_fields(self):
        with self.assertRaises(BoardError):
            evaluate_case({"name": "t", "operations": [
                op("ACQUIRE", "a", 0, surprise=1)]})

    def test_rejects_boolean_integer(self):
        with self.assertRaises(BoardError):
            evaluate_case({"name": "t", "operations": [
                op("ACQUIRE", "a", True)]})

    def test_rejects_decreasing_now(self):
        with self.assertRaises(BoardError):
            evaluate_case({"name": "t", "operations": [
                op("ACQUIRE", "a", 5), op("RELEASE", "a", 4, token=1)]})

    def test_rejects_non_positive_ttl(self):
        with self.assertRaises(BoardError):
            evaluate_case({"name": "t", "operations": [
                op("ACQUIRE", "a", 0, ttl=0)]})

    def test_rejects_non_object_doc(self):
        with self.assertRaises(BoardError):
            evaluate_case({"name": "t", "doc": [], "operations": [
                op("ACQUIRE", "a", 0)]})


if __name__ == "__main__":
    unittest.main()
