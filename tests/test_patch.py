"""Tests for the atomic Agent state transaction engine.

Covers the original smoke fixtures plus RFC 6901 pointer escaping and strict
array indices, all six RFC 6902 operations, whole-transaction atomic rollback,
RFC 7396 merge semantics, the shipped agent workflow fixture end to end, and
the CLI exit-code/report contract.
"""
import contextlib
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from jsonpatchai import (  # noqa: E402
    PatchError,
    apply_json_patch,
    apply_merge_patch,
    evaluate_case,
    json_equal,
    parse_json_pointer,
    state_fingerprint,
)
import patch_state  # noqa: E402

FIXTURES = ROOT / "fixtures"


def sha16(state):
    raw = json.dumps(
        state, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def patch(doc, operations):
    return apply_json_patch(doc, operations)


def expect_patch_error(testcase, doc, operations, step=None):
    with testcase.assertRaises(PatchError) as cm:
        apply_json_patch(doc, operations)
    if step is not None:
        testcase.assertEqual(cm.exception.step, step)
    return cm.exception


class TestPatchSmoke(unittest.TestCase):
    def test_applies_basic_update_fixture(self):
        case = json.loads((FIXTURES / "basic_update.json").read_text(encoding="utf-8"))
        out = evaluate_case(case)
        self.assertTrue(out["valid"])
        self.assertEqual(out["committed_count"], 2)
        self.assertEqual(out["rolled_back_count"], 0)
        self.assertEqual(out["final_state"], {"status": "running", "step": 2, "owner": "executor"})

    def test_rolls_back_missing_top_level_replace(self):
        out = evaluate_case({
            "name": "missing_key",
            "initial_state": {"a": 1},
            "transactions": [{"id": "t1", "mode": "json_patch", "patch": [{"op": "replace", "path": "/b", "value": 2}]}],
        })
        self.assertEqual(out["rolled_back_count"], 1)
        self.assertEqual(out["results"][0]["failed_step"], 0)
        self.assertEqual(out["final_state"], {"a": 1})


class TestRFC6901Pointer(unittest.TestCase):
    def test_empty_pointer_is_root(self):
        self.assertEqual(parse_json_pointer(""), [])

    def test_simple_tokens_and_empty_token(self):
        self.assertEqual(parse_json_pointer("/a/b"), ["a", "b"])
        # A lone slash is the pointer to the empty-string member name.
        self.assertEqual(parse_json_pointer("/"), [""])
        self.assertEqual(parse_json_pointer("/plan/1"), ["plan", "1"])

    def test_escape_decoding(self):
        self.assertEqual(parse_json_pointer("/a~1b"), ["a/b"])
        # ~01 decodes as ~ followed by literal '1' -> token "~1".
        self.assertEqual(parse_json_pointer("/~01"), ["~1"])
        self.assertEqual(parse_json_pointer("/m~0n"), ["m~n"])
        self.assertEqual(parse_json_pointer("/a~0b"), ["a~b"])
        self.assertEqual(parse_json_pointer("/~0~0"), ["~~"])

    def test_invalid_pointers_raise(self):
        for bad in ["a/b", "a", "/a~2", "/a~x", "/a~", "/a~01~"]:
            with self.assertRaises(PatchError):
                parse_json_pointer(bad)
        with self.assertRaises(PatchError):
            parse_json_pointer(123)

    def test_pointer_error_carries_step(self):
        exc = expect_patch_error(
            self, {"a": 1},
            [{"op": "test", "path": "/a~2", "value": 1}], step=0,
        )
        self.assertIn("Invalid JSON Pointer", str(exc))


class TestStrictArrayIndex(unittest.TestCase):
    def setUp(self):
        self.doc = {"list": ["zero", "one"], "nested": {"items": [10, 20]}}

    def test_canonical_indexes_accepted(self):
        out = patch(self.doc, [
            {"op": "test", "path": "/list/0", "value": "zero"},
            {"op": "test", "path": "/list/1", "value": "one"},
            {"op": "replace", "path": "/nested/items/0", "value": 11},
        ])
        self.assertEqual(out["nested"]["items"], [11, 20])

    def test_malformed_indexes_rejected(self):
        bad_tokens = ["01", "+1", "-0", "1.0", "1e0", "abc", " 0", "0 "]
        for token in bad_tokens:
            expect_patch_error(
                self, self.doc,
                [{"op": "replace", "path": "/list/%s" % token, "value": "x"}],
                step=0,
            )

    def test_out_of_range_index_rejected(self):
        expect_patch_error(
            self, self.doc,
            [{"op": "replace", "path": "/list/2", "value": "x"}], step=0,
        )
        expect_patch_error(
            self, self.doc,
            [{"op": "remove", "path": "/list/5"}], step=0,
        )

    def test_dash_only_valid_for_add_append(self):
        # '-' as the target path of replace/remove/test is invalid.
        for op, extra in [
            ("replace", {"value": "x"}),
            ("remove", {}),
            ("test", {"value": "one"}),
        ]:
            ops = [dict({"op": op, "path": "/list/-"}, **extra)]
            expect_patch_error(self, self.doc, ops, step=0)

        # '-' as the source pointer of copy/move cannot be resolved.
        expect_patch_error(
            self, self.doc,
            [{"op": "copy", "from": "/list/-", "path": "/copied"}], step=0,
        )
        expect_patch_error(
            self, self.doc,
            [{"op": "move", "from": "/list/-", "path": "/moved"}], step=0,
        )

        # '-' on an add target appends.
        out = patch(self.doc, [{"op": "add", "path": "/list/-", "value": "two"}])
        self.assertEqual(out["list"], ["zero", "one", "two"])

        # copy/move end with an add, so '-' is a valid target for them.
        out = patch(self.doc, [{"op": "copy", "from": "/list/0", "path": "/list/-"}])
        self.assertEqual(out["list"], ["zero", "one", "zero"])
        out = patch(self.doc, [{"op": "move", "from": "/list/0", "path": "/list/-"}])
        self.assertEqual(out["list"], ["one", "zero"])

    def test_add_numeric_end_index_and_insertions(self):
        out = patch(self.doc, [
            {"op": "add", "path": "/list/2", "value": "two"},
            {"op": "add", "path": "/list/0", "value": "first"},
            {"op": "add", "path": "/list/2", "value": "middle"},
        ])
        self.assertEqual(out["list"], ["first", "zero", "middle", "one", "two"])

    def test_add_rejects_leading_zero_index(self):
        expect_patch_error(
            self, self.doc,
            [{"op": "add", "path": "/list/01", "value": "x"}], step=0,
        )

    def test_intermediate_dash_is_invalid(self):
        expect_patch_error(
            self, {"items": [{"name": "a"}]},
            [{"op": "add", "path": "/items/-/name", "value": "b"}], step=0,
        )


class TestJsonEquality(unittest.TestCase):
    def test_numbers_compare_across_int_float(self):
        self.assertTrue(json_equal(1, 1.0))
        self.assertTrue(json_equal(1.0, 1))
        self.assertTrue(json_equal(2.5, 2.5))

    def test_booleans_are_distinct_from_numbers(self):
        self.assertFalse(json_equal(True, 1))
        self.assertFalse(json_equal(False, 0))
        self.assertFalse(json_equal(1, True))
        self.assertTrue(json_equal(True, True))
        self.assertTrue(json_equal(False, False))

    def test_null_and_scalars(self):
        self.assertTrue(json_equal(None, None))
        self.assertFalse(json_equal(None, 0))
        self.assertFalse(json_equal(None, ""))
        self.assertTrue(json_equal("abc", "abc"))
        self.assertFalse(json_equal("1", 1))

    def test_containers_recursive(self):
        self.assertTrue(json_equal({"a": [1, True]}, {"a": [1.0, True]}))
        self.assertFalse(json_equal({"a": [1, True]}, {"a": [1, 1]}))
        self.assertFalse(json_equal({"a": 1}, {"a": 1, "b": 2}))
        self.assertFalse(json_equal([1, 2], [1, 2, 3]))
        self.assertTrue(json_equal({"x": {"y": [1, 2]}}, {"x": {"y": [1, 2]}}))


class TestRFC6902Operations(unittest.TestCase):
    def test_add_object_new_and_existing_member(self):
        out = patch({"a": 1}, [
            {"op": "add", "path": "/b", "value": 2},
            {"op": "add", "path": "/a", "value": 9},
        ])
        self.assertEqual(out, {"a": 9, "b": 2})

    def test_add_array_middle_shifts(self):
        out = patch({"plan": ["fetch", "summarize"]}, [
            {"op": "add", "path": "/plan/1", "value": "verify"},
            {"op": "add", "path": "/plan/-", "value": "publish"},
        ])
        self.assertEqual(out["plan"], ["fetch", "verify", "summarize", "publish"])

    def test_add_root_replaces_document(self):
        out = patch({"a": 1}, [{"op": "add", "path": "", "value": [1, 2, 3]}])
        self.assertEqual(out, [1, 2, 3])

    def test_remove_object_and_array(self):
        out = patch({
            "meta": {"stale": "drop", "keep": "yes"},
            "tags": ["v1", "beta", "v2"],
        }, [
            {"op": "remove", "path": "/meta/stale"},
            {"op": "remove", "path": "/tags/1"},
        ])
        self.assertEqual(out, {"meta": {"keep": "yes"}, "tags": ["v1", "v2"]})

    def test_remove_missing_member_fails_at_step(self):
        exc = expect_patch_error(
            self, {"a": 1},
            [
                {"op": "replace", "path": "/a", "value": 2},
                {"op": "remove", "path": "/missing"},
            ], step=1,
        )
        self.assertIn("does not exist", str(exc))

    def test_remove_root_rejected(self):
        expect_patch_error(
            self, {"a": 1}, [{"op": "remove", "path": ""}], step=0
        )

    def test_replace_nested_and_root(self):
        out = patch({"s": {"n": {"c": 1}}}, [
            {"op": "replace", "path": "/s/n/c", "value": 9},
            {"op": "replace", "path": "", "value": "root-now-string"},
        ])
        self.assertEqual(out, "root-now-string")

    def test_replace_missing_target_fails(self):
        expect_patch_error(
            self, {"a": 1}, [{"op": "replace", "path": "/b", "value": 2}],
            step=0,
        )
        expect_patch_error(
            self, {"a": [1]}, [{"op": "replace", "path": "/a/2", "value": 2}],
            step=0,
        )

    def test_test_pass_and_fail(self):
        doc = {"a/b": 1, "flags": [True, False], "n": 1.0}
        out = patch(doc, [
            {"op": "test", "path": "/a~1b", "value": 1.0},
            {"op": "test", "path": "/n", "value": 1},
            {"op": "test", "path": "/flags/1", "value": False},
        ])
        self.assertEqual(out, doc)

        expect_patch_error(
            self, {"flags": [True]},
            [{"op": "test", "path": "/flags/0", "value": 1}], step=0,
        )

    def test_test_failure_reports_later_step_index(self):
        expect_patch_error(
            self, {"a": 1, "b": 2},
            [
                {"op": "test", "path": "/a", "value": 1},
                {"op": "test", "path": "/b", "value": 9},
            ], step=1,
        )

    def test_copy_is_deep_and_isolated(self):
        doc = {"scratch": {"nested": {"count": 1, "flags": [True, False]}}}
        out = patch(doc, [
            {"op": "copy", "from": "/scratch/nested", "path": "/backup"},
            {"op": "replace", "path": "/scratch/nested/count", "value": 9},
            {"op": "replace", "path": "/scratch/nested/flags/0", "value": False},
        ])
        self.assertEqual(out["scratch"]["nested"], {"count": 9, "flags": [False, False]})
        # The copied subtree is a deep independent snapshot.
        self.assertEqual(out["backup"], {"count": 1, "flags": [True, False]})

    def test_copy_missing_from_fails(self):
        expect_patch_error(
            self, {"a": 1},
            [{"op": "copy", "from": "/nope", "path": "/b"}], step=0,
        )

    def test_move_object_member(self):
        out = patch({"m~n": "tilde-char", "keep": 1}, [
            {"op": "move", "from": "/m~0n", "path": "/moved_tilde"},
        ])
        self.assertEqual(out, {"keep": 1, "moved_tilde": "tilde-char"})
        self.assertNotIn("m~n", out)

    def test_move_array_uses_sequential_remove_then_add(self):
        out = patch({"plan": ["fetch", "summarize"]}, [
            {"op": "move", "from": "/plan/0", "path": "/plan/1"},
        ])
        # Remove index 0 -> ["summarize"]; add at index 1 -> insert at end.
        self.assertEqual(out["plan"], ["summarize", "fetch"])

    def test_move_array_forward_shift(self):
        out = patch({"xs": ["a", "b", "c"]}, [
            {"op": "move", "from": "/xs/2", "path": "/xs/0"},
        ])
        self.assertEqual(out["xs"], ["c", "a", "b"])

    def test_move_into_own_descendant_fails(self):
        doc = {"a": {"b": 1}}
        expect_patch_error(
            self, doc, [{"op": "move", "from": "/a", "path": "/a/c"}], step=0
        )
        # The pure API never mutates its input.
        self.assertEqual(doc, {"a": {"b": 1}})

    def test_move_missing_from_fails(self):
        expect_patch_error(
            self, {"a": 1},
            [{"op": "move", "from": "/missing", "path": "/x"}], step=0,
        )

    def test_unknown_operation_rejected(self):
        expect_patch_error(
            self, {"a": 1}, [{"op": "frobnicate", "path": "/a"}], step=0
        )

    def test_malformed_patch_envelope(self):
        with self.assertRaises(PatchError) as cm:
            apply_json_patch({"a": 1}, {"op": "replace"})
        self.assertIsNone(cm.exception.step)
        with self.assertRaises(PatchError):
            apply_json_patch({"a": 1}, [42])
        with self.assertRaises(PatchError):
            apply_json_patch({"a": 1}, [{"op": "add"}])  # missing path/value

    def test_apply_is_pure_on_success_and_failure(self):
        doc = {"a": [1], "n": {"x": True}}
        original = json.loads(json.dumps(doc))
        out = patch(doc, [{"op": "add", "path": "/a/1", "value": 2}])
        self.assertEqual(out["a"], [1, 2])
        self.assertEqual(doc, original)

        with self.assertRaises(PatchError):
            patch(doc, [
                {"op": "replace", "path": "/a/0", "value": 99},
                {"op": "test", "path": "/n/x", "value": 1},
            ])
        # Input still untouched after a failed multi-step patch.
        self.assertEqual(doc, original)


class TestRFC6902AppendixA(unittest.TestCase):
    """Canonical examples from RFC 6902 Appendix A."""

    def test_a1_add_object_member(self):
        self.assertEqual(
            patch({"foo": "bar"}, [{"op": "add", "path": "/baz", "value": "qux"}]),
            {"foo": "bar", "baz": "qux"},
        )

    def test_a2_add_array_element(self):
        self.assertEqual(
            patch({"foo": ["bar", "baz"]},
                  [{"op": "add", "path": "/foo/1", "value": "qux"}]),
            {"foo": ["bar", "qux", "baz"]},
        )

    def test_a3_add_array_end_with_dash(self):
        self.assertEqual(
            patch({"foo": ["bar", "baz"]},
                  [{"op": "add", "path": "/foo/-", "value": "qux"}]),
            {"foo": ["bar", "baz", "qux"]},
        )

    def test_a4_remove_object_member(self):
        self.assertEqual(
            patch({"foo": "bar", "baz": "qux"},
                  [{"op": "remove", "path": "/baz"}]),
            {"foo": "bar"},
        )

    def test_a5_remove_array_element(self):
        self.assertEqual(
            patch({"foo": ["bar", "baz", "qux"]},
                  [{"op": "remove", "path": "/foo/1"}]),
            {"foo": ["bar", "qux"]},
        )

    def test_a6_replace_nested_value(self):
        self.assertEqual(
            patch({"foo": {"bar": "baz"}, "hello": "world"},
                  [{"op": "replace", "path": "/foo/bar", "value": "qux"}]),
            {"foo": {"bar": "qux"}, "hello": "world"},
        )

    def test_a7_replace_member_with_other_type(self):
        self.assertEqual(
            patch({"foo": {"bar": "baz"}},
                  [{"op": "replace", "path": "/foo", "value": "bar"}]),
            {"foo": "bar"},
        )

    def test_a8_move_object_member(self):
        doc = {"foo": {"bar": "baz", "waldo": "fred"},
               "qux": {"fred": "waldo"}}
        self.assertEqual(
            patch(doc, [{"op": "move", "from": "/foo/waldo", "path": "/qux/thud"}]),
            {"foo": {"bar": "baz"}, "qux": {"fred": "waldo", "thud": "fred"}},
        )

    def test_a9_move_array_element_index_shift(self):
        # RFC A.9 expects ["all", "and", "cattle", "grass"]: removing index 1
        # shifts the array, then add at index 3 inserts at the new end.
        self.assertEqual(
            patch({"foo": ["all", "grass", "and", "cattle"]},
                  [{"op": "move", "from": "/foo/1", "path": "/foo/3"}]),
            {"foo": ["all", "and", "cattle", "grass"]},
        )

    def test_a10_copy_member(self):
        doc = {"foo": {"bar": "baz", "waldo": "fred"},
               "qux": {"fred": "waldo"}}
        self.assertEqual(
            patch(doc, [{"op": "copy", "from": "/foo/waldo", "path": "/qux/waldo"}]),
            {"foo": {"bar": "baz", "waldo": "fred"},
             "qux": {"fred": "waldo", "waldo": "fred"}},
        )

    def test_a11_test_success(self):
        doc = {"foo": "bar", "baz": "qux"}
        self.assertEqual(
            patch(doc, [{"op": "test", "path": "/foo", "value": "bar"}]), doc
        )

    def test_a12_test_error_is_step_failure(self):
        exc = expect_patch_error(
            self, {"foo": "bar", "baz": "qux"},
            [{"op": "test", "path": "/foo", "value": "baz"}], step=0,
        )
        self.assertIn("Test at step 0 failed", str(exc))


class TestRFC7396MergePatch(unittest.TestCase):
    def test_null_deletes_keys_at_top_and_nested(self):
        out = apply_merge_patch(
            {"stale": "drop", "keep": "yes", "meta": {"a": 1, "b": 2}},
            {"stale": None, "meta": {"b": None, "c": 3}},
        )
        self.assertEqual(out, {"keep": "yes", "meta": {"a": 1, "c": 3}})

    def test_recursive_merge_but_arrays_overwrite(self):
        out = apply_merge_patch(
            {"meta": {"tags": ["v1", "beta"], "verified": False}},
            {"meta": {"tags": ["v2"], "verified": True}},
        )
        self.assertEqual(out, {"meta": {"tags": ["v2"], "verified": True}})

    def test_null_member_inside_new_object_is_removed(self):
        # RFC 7396 algorithm: a null value always means removal, even when
        # the containing object is created by this same patch.
        out = apply_merge_patch(
            {}, {"extra": {"nested_null": None, "ok": 1}}
        )
        self.assertEqual(out, {"extra": {"ok": 1}})

    def test_non_object_patch_overwrites_wholesale(self):
        self.assertIsNone(apply_merge_patch({"a": 1}, None))
        self.assertEqual(apply_merge_patch({"a": {"b": 1}}, [1, 2, 3]), [1, 2, 3])
        self.assertEqual(apply_merge_patch([1, 2], {"a": 1}), {"a": 1})
        self.assertEqual(apply_merge_patch("old", 42), 42)

    def test_merge_does_not_mutate_inputs(self):
        target = {"meta": {"stale": "x", "tags": ["v1"]}}
        merge_doc = {"meta": {"stale": None, "tags": ["v2"]}}
        target_before = json.loads(json.dumps(target))
        patch_before = json.loads(json.dumps(merge_doc))
        out = apply_merge_patch(target, merge_doc)
        self.assertEqual(out, {"meta": {"tags": ["v2"]}})
        self.assertEqual(target, target_before)
        self.assertEqual(merge_doc, patch_before)


class TestEvaluateCaseTransactions(unittest.TestCase):
    def test_multi_step_failure_rolls_back_entire_transaction(self):
        case = {
            "name": "rollback_unit",
            "initial_state": {"a/b": 1, "n": {"flags": [True, False]}},
            "transactions": [{
                "id": "tx-bad",
                "mode": "json_patch",
                "patch": [
                    {"op": "replace", "path": "/a~1b", "value": 999},
                    {"op": "test", "path": "/n/flags/0", "value": 1},
                ],
            }],
        }
        out = evaluate_case(case)
        self.assertTrue(out["valid"])
        self.assertEqual(out["committed_count"], 0)
        self.assertEqual(out["rolled_back_count"], 1)
        rec = out["results"][0]
        self.assertFalse(rec["committed"])
        self.assertEqual(rec["failed_step"], 1)
        self.assertTrue(rec["error"])
        # Earlier step's write was undone; state equals the initial snapshot.
        self.assertEqual(out["final_state"], case["initial_state"])
        self.assertEqual(rec["state_sha256_prefix"], state_fingerprint(case["initial_state"]))
        self.assertEqual(out["final_sha256_prefix"], state_fingerprint(case["initial_state"]))

    def test_malformed_patch_envelope_recorded_with_null_step(self):
        out = evaluate_case({
            "initial_state": {"a": 1},
            "transactions": [{"id": "t", "mode": "json_patch", "patch": {"nope": 1}}],
        })
        self.assertEqual(out["rolled_back_count"], 1)
        self.assertFalse(out["results"][0]["committed"])
        self.assertIsNone(out["results"][0]["failed_step"])
        self.assertEqual(out["final_state"], {"a": 1})

    def test_mixed_transaction_sequence_counts(self):
        out = evaluate_case({
            "initial_state": {"status": "idle", "step": 1, "events": []},
            "transactions": [
                {"id": "t1", "mode": "json_patch",
                 "patch": [{"op": "replace", "path": "/status", "value": "running"}]},
                {"id": "t2", "mode": "merge_patch", "patch": {"step": 2}},
                {"id": "t3", "mode": "json_patch",
                 "patch": [{"op": "replace", "path": "/missing", "value": 1}]},
                {"id": "t4", "mode": "json_patch",
                 "patch": [{"op": "add", "path": "/events/-", "value": "done"}]},
            ],
        })
        self.assertEqual((out["committed_count"], out["rolled_back_count"]), (3, 1))
        self.assertEqual([r["id"] for r in out["results"]], ["t1", "t2", "t3", "t4"])
        self.assertEqual(out["results"][2]["failed_step"], 0)
        # t3 failed and rolled back (no "/missing" key); t4 appended to the
        # pre-existing "/events" array.
        self.assertEqual(out["final_state"], {
            "status": "running", "step": 2, "events": ["done"],
        })

    def test_bad_mode_and_missing_initial_raise(self):
        with self.assertRaises(ValueError):
            evaluate_case({"initial_state": {}, "transactions": [
                {"mode": "weird", "patch": {}}]})
        with self.assertRaises(ValueError):
            evaluate_case({"transactions": []})
        with self.assertRaises(ValueError):
            evaluate_case({"initial_state": {}, "transactions": {}})

    def test_agent_workflow_fixture_end_to_end(self):
        case = json.loads((FIXTURES / "agent_tx_workflow.json").read_text("utf-8"))
        out = evaluate_case(case)

        self.assertTrue(out["valid"], out.get("error"))
        self.assertEqual(out["name"], "agent_tx_workflow")
        self.assertEqual(out["committed_count"], 2)
        self.assertEqual(out["rolled_back_count"], 1)

        r1, r2, r3 = out["results"]
        self.assertEqual((r1["id"], r1["mode"], r1["committed"], r1["failed_step"]),
                         ("tx-rfc6901-6902", "json_patch", True, None))
        self.assertEqual(r1["error"], None)
        self.assertEqual((r2["id"], r2["mode"], r2["committed"]),
                         ("tx-atomic-rollback", "json_patch", False))
        self.assertEqual(r2["failed_step"], 1)
        self.assertTrue(r2["error"])
        self.assertEqual((r3["id"], r3["mode"], r3["committed"], r3["failed_step"]),
                         ("tx-merge-7396", "merge_patch", True, None))

        # State after the first committed transaction.
        after_tx1 = {
            "": "root-empty-key",
            "a/b": 1,
            "~1": "tilde-one",
            "plan": ["fetch", "verify", "summarize", "publish"],
            "scratch": {"nested": {"count": 9, "flags": [True, False]}},
            "meta": {"stale": "drop-me", "tags": ["v1", "beta"]},
            "backup": {"count": 1, "flags": [True, False]},
            "moved_tilde": "tilde-char",
        }
        # The rolled-back transaction's fingerprint equals the post-tx1 one,
        # proving the step-0 replacement of "a/b" was undone.
        self.assertEqual(r1["state_sha256_prefix"], sha16(after_tx1))
        self.assertEqual(r2["state_sha256_prefix"], sha16(after_tx1))

        expected_final = {
            "": "root-empty-key",
            "a/b": 1,
            "~1": "tilde-one",
            "plan": ["fetch", "verify", "summarize", "publish"],
            "scratch": {"nested": {"count": 9, "flags": [True, False]}},
            # RFC 7396: stale:null deletes the key; tags array overwrites.
            "meta": {"tags": ["v2"], "verified": True},
            # Copy is a deep snapshot taken before count/flags mutation.
            "backup": {"count": 1, "flags": [True, False]},
            "moved_tilde": "tilde-char",
            # Null member inside the newly created object is removed.
            "extra": {"ok": 1},
        }
        self.assertEqual(out["final_state"], expected_final)
        self.assertEqual(r3["state_sha256_prefix"], sha16(expected_final))
        self.assertEqual(out["final_sha256_prefix"], sha16(expected_final))
        for rec in out["results"]:
            self.assertRegex(rec["state_sha256_prefix"], r"^[0-9a-f]{16}$")
        self.assertRegex(out["final_sha256_prefix"], r"^[0-9a-f]{16}$")


class TestCliContract(unittest.TestCase):
    def _run_main(self, argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = patch_state.main(argv)
        return rc, json.loads(buf.getvalue())

    def _temp_case(self, filename, content):
        """Write a case file inside a repo-local temp dir.

        Keeping temp files under the checkout (rather than the system TMPDIR)
        makes the suite independent of sandbox-specific temp permissions.
        """
        tmp = tempfile.mkdtemp(prefix=".cli-test-", dir=str(ROOT))
        self.addCleanup(shutil.rmtree, tmp, True)
        path = Path(tmp) / filename
        path.write_text(content, encoding="utf-8")
        return path

    def test_no_args_exits_2_with_usage(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = patch_state.main([])
        self.assertEqual(rc, 2)
        self.assertIn("Usage", err.getvalue())

    def test_workflow_command_exits_0_and_reports(self):
        rc, reports = self._run_main([str(FIXTURES / "agent_tx_workflow.json")])
        self.assertEqual(rc, 0)
        self.assertEqual(len(reports), 1)
        rep = reports[0]
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["committed_count"], 2)
        self.assertEqual(rep["rolled_back_count"], 1)
        self.assertEqual(rep["results"][1]["failed_step"], 1)
        self.assertRegex(rep["final_sha256_prefix"], r"^[0-9a-f]{16}$")

    def test_multiple_case_files_argument_order(self):
        rc, reports = self._run_main([
            str(FIXTURES / "basic_update.json"),
            str(FIXTURES / "agent_tx_workflow.json"),
        ])
        self.assertEqual(rc, 0)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_update", "agent_tx_workflow"])
        self.assertTrue(all(r["valid"] for r in reports))

    def test_malformed_json_file_exits_1_invalid_report(self):
        bad = self._temp_case("broken_case.json", "{ this is not json ")
        rc, reports = self._run_main([str(bad)])
        self.assertEqual(rc, 1)
        self.assertEqual(len(reports), 1)
        rep = reports[0]
        self.assertFalse(rep["valid"])
        self.assertEqual(rep["name"], "broken_case")
        self.assertTrue(rep["error"])
        self.assertEqual(rep["committed_count"], 0)
        self.assertEqual(rep["rolled_back_count"], 0)
        self.assertEqual(rep["results"], [])
        self.assertIsNone(rep["final_state"])
        self.assertIsNone(rep["final_sha256_prefix"])

    def test_missing_file_exits_1(self):
        rc, reports = self._run_main([str(FIXTURES / "does_not_exist.json")])
        self.assertEqual(rc, 1)
        self.assertFalse(reports[0]["valid"])
        self.assertEqual(reports[0]["name"], "does_not_exist")

    def test_one_bad_file_among_good_sets_exit_1(self):
        bad = self._temp_case("bad.json", "[]")  # valid JSON but not object
        rc, reports = self._run_main([
            str(FIXTURES / "basic_update.json"), str(bad),
        ])
        self.assertEqual(rc, 1)
        self.assertEqual(len(reports), 2)
        self.assertTrue(reports[0]["valid"])
        self.assertFalse(reports[1]["valid"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
