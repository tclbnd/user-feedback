"""Unit tests for the a2acore protocol implementation.

Covers every rule in README.md:

1. strict multi-state task lifecycle (terminal lock, transition table,
   global taskId uniqueness, context association/order/counts);
2. incremental Artifact chunk assembly (replace vs append/concat,
   missing-object and sealed-artifact guards, chunk counting, snapshots);
3. Agent Card discovery & routing (MIME normalization/intersection/scoring,
   skill tags and mode fallback, streaming/push capability filters,
   bidirectional auth interception, ordered reasons and deterministic
   multi-level ranking);
4. case evaluation and the ``a2a_check.py`` CLI contract.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from a2acore import (
    A2AError,
    TERMINAL_STATES,
    TRANSITIONS,
    VALID_STATES,
    TaskStore,
    evaluate_case,
    match_agent_cards,
    mime_match_score,
    parse_mime,
)
from a2acore.router import parse_mime as router_parse_mime
from a2acore.tasks import parse_mime as tasks_parse_mime

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def working_store(task_id="t", context_id="c"):
    """A store with one task already in the ``working`` state."""
    store = TaskStore()
    store.create_task(task_id, context_id, {"channel": "test"})
    result = store.transition(task_id, "working")
    assert result["ok"], result
    return store


def terminal_store(state="completed", task_id="t", context_id="c"):
    """A store with one task parked in the requested terminal state."""
    store = TaskStore()
    store.create_task(task_id, context_id)
    if state == "completed":
        store.transition(task_id, "working")
        store.transition(task_id, "completed")
    else:
        # submitted may move directly to failed/canceled/rejected.
        result = store.transition(task_id, state)
        assert result["ok"], result
    return store


def text_part(text):
    return {"kind": "text", "text": text}


def data_part(payload):
    return {"kind": "data", "data": payload}


def file_part(mime="application/pdf", uri="https://example/a.pdf"):
    return {"kind": "file", "mimeType": mime, "uri": uri}


# ---------------------------------------------------------------------------
# Original smoke tests (kept verbatim from the initial skeleton suite)
# ---------------------------------------------------------------------------

class BasicA2ACoreTest(unittest.TestCase):
    def test_basic_task_and_artifact(self):
        case = json.loads((ROOT / "fixtures/basic_a2a.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r = report["results"]
        self.assertEqual(r[0]["state"], "submitted")
        self.assertEqual(r[1]["state"], "working")
        self.assertEqual(r[2]["parts"][0]["text"], "summary ready")
        self.assertEqual(r[3]["state"], "completed")
        self.assertEqual(r[4]["total_tasks"], 1)

    def test_basic_agent_card_route(self):
        case = json.loads((ROOT / "fixtures/basic_a2a.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        route_res = report["results"][5]
        self.assertEqual(route_res["selected"], "agent-writer")
        self.assertEqual(route_res["matched_skills"], ["summarize"])

    def test_public_package_exports(self):
        import a2acore

        for name in (
            "A2AError",
            "VALID_STATES",
            "TERMINAL_STATES",
            "TRANSITIONS",
            "TaskStore",
            "parse_mime",
            "mime_match_score",
            "match_agent_cards",
            "evaluate_case",
        ):
            self.assertTrue(hasattr(a2acore, name), name)
        # The MIME helper is shared between tasks and router re-exports.
        self.assertIs(router_parse_mime, tasks_parse_mime)


# ---------------------------------------------------------------------------
# 1. Lifecycle state machine
# ---------------------------------------------------------------------------

class LifecycleTableTest(unittest.TestCase):
    def test_state_constants_match_spec(self):
        self.assertEqual(
            VALID_STATES,
            ("submitted", "working", "input-required", "auth-required",
             "completed", "failed", "canceled", "rejected"),
        )
        self.assertEqual(
            TERMINAL_STATES,
            frozenset(("completed", "failed", "canceled", "rejected")),
        )
        self.assertEqual(len(VALID_STATES), 8)
        self.assertEqual(len(TERMINAL_STATES), 4)

    def test_transition_table_matches_readme(self):
        self.assertEqual(
            TRANSITIONS["submitted"],
            frozenset(("working", "canceled", "failed", "rejected")),
        )
        self.assertEqual(
            TRANSITIONS["working"],
            frozenset(("input-required", "auth-required", "completed",
                       "failed", "canceled")),
        )
        self.assertEqual(
            TRANSITIONS["input-required"],
            frozenset(("working", "canceled", "failed")),
        )
        self.assertEqual(
            TRANSITIONS["auth-required"],
            frozenset(("working", "canceled", "failed")),
        )
        # Every declared target is a valid state.
        for targets in TRANSITIONS.values():
            for target in targets:
                self.assertIn(target, VALID_STATES)

    def test_all_legal_edges_append_history(self):
        # Walk every edge of the table with a fresh store per edge.
        for source, targets in TRANSITIONS.items():
            for target in targets:
                store = TaskStore()
                store.create_task("t", "c")
                if source != "submitted":
                    # Reach the source state via a legal path.
                    if source == "working":
                        self.assertTrue(store.transition("t", "working")["ok"])
                    elif source == "input-required":
                        store.transition("t", "working")
                        self.assertTrue(store.transition("t", "input-required")["ok"])
                    elif source == "auth-required":
                        store.transition("t", "working")
                        self.assertTrue(store.transition("t", "auth-required")["ok"])
                result = store.transition("t", target, message="ok")
                self.assertTrue(result["ok"], (source, target, result))
                self.assertEqual(result["from_state"], source)
                self.assertEqual(result["state"], target)
                self.assertEqual(result["terminal"], target in TERMINAL_STATES)
                task = store.get_task("t")["task"]
                self.assertEqual(task["state"], target)
                self.assertEqual(task["history"][-1], target)
                self.assertEqual(task["history"][0], "submitted")

    def test_unknown_task_transition_and_read(self):
        store = TaskStore()
        tr = store.transition("ghost", "working")
        self.assertFalse(tr["ok"])
        self.assertEqual(tr["error_code"], "TASK_NOT_FOUND")
        self.assertIsNone(tr["from_state"])
        self.assertIsNone(tr["state"])

        gt = store.get_task("ghost")
        self.assertFalse(gt["ok"])
        self.assertEqual(gt["error_code"], "TASK_NOT_FOUND")
        self.assertIsNone(gt["task"])

    def test_invalid_transitions_do_not_mutate(self):
        # (start state, requested target) pairs that must be rejected.
        invalid_pairs = [
            ("submitted", "submitted"),       # self transition
            ("submitted", "completed"),      # strict table has no direct done
            ("submitted", "input-required"),
            ("submitted", "auth-required"),
            ("working", "working"),          # self transition
            ("working", "submitted"),        # no backwards edge
            ("input-required", "input-required"),
            ("input-required", "completed"),
            ("input-required", "auth-required"),
            ("auth-required", "auth-required"),
            ("auth-required", "completed"),
            ("auth-required", "input-required"),
        ]
        for source, target in invalid_pairs:
            store = TaskStore()
            store.create_task("t", "c")
            if source == "working":
                store.transition("t", "working")
            elif source == "input-required":
                store.transition("t", "working")
                store.transition("t", "input-required")
            elif source == "auth-required":
                store.transition("t", "working")
                store.transition("t", "auth-required")

            before = store.get_task("t")["task"]
            result = store.transition("t", target)
            self.assertFalse(result["ok"], (source, target))
            self.assertEqual(result["error_code"], "INVALID_TRANSITION",
                             (source, target, result))
            self.assertEqual(result["from_state"], source)
            self.assertEqual(result["state"], target)
            self.assertFalse(result["terminal"])
            after = store.get_task("t")["task"]
            self.assertEqual(after["state"], source)
            self.assertEqual(after["history"], before["history"])

    def test_terminal_states_lock_all_transitions(self):
        for terminal in ("completed", "failed", "canceled", "rejected"):
            store = terminal_store(terminal)
            history_before = list(store.get_task("t")["task"]["history"])
            for target in VALID_STATES:
                if target == terminal:
                    continue
                result = store.transition("t", target)
                self.assertFalse(result["ok"], (terminal, target))
                self.assertEqual(result["error_code"], "TERMINAL_STATE_LOCKED",
                                 (terminal, target, result))
                self.assertEqual(result["from_state"], terminal)
                self.assertTrue(result["terminal"])
            task = store.get_task("t")["task"]
            self.assertEqual(task["state"], terminal)
            self.assertEqual(task["history"], history_before)

    def test_terminal_lock_takes_precedence_over_bad_edge(self):
        # completed -> failed is both a missing edge and a terminal lock;
        # the spec mandates TERMINAL_STATE_LOCKED.
        store = terminal_store("completed")
        result = store.transition("t", "failed")
        self.assertEqual(result["error_code"], "TERMINAL_STATE_LOCKED")

    def test_invalid_state_value_raises_schema_error(self):
        store = TaskStore()
        store.create_task("t", "c")
        with self.assertRaises(A2AError):
            store.transition("t", "done")
        with self.assertRaises(A2AError):
            store.transition(123, "working")
        with self.assertRaises(A2AError):
            store.transition("t", "working", message=42)

    def test_artifact_writes_allowed_in_waiting_states(self):
        # Only submitted and terminal states block chunks.
        for state in ("input-required", "auth-required"):
            store = working_store()
            store.transition("t", state)
            res = store.artifact_chunk("t", "a", [text_part("x")])
            self.assertTrue(res["ok"], (state, res))


class TaskIdentityAndContextTest(unittest.TestCase):
    def test_duplicate_task_id_rejected_even_across_contexts(self):
        store = TaskStore()
        first = store.create_task("task-1", "ctx-1")
        self.assertTrue(first["ok"])
        second = store.create_task("task-1", "ctx-2")
        self.assertFalse(second["ok"])
        self.assertEqual(second["error_code"], "DUPLICATE_TASK_ID")

        # The original association is untouched: task-1 belongs to ctx-1.
        ctx1 = store.get_context("ctx-1")
        self.assertEqual([row["taskId"] for row in ctx1["tasks"]], ["task-1"])
        ctx2 = store.get_context("ctx-2")
        self.assertEqual(ctx2["total_tasks"], 0)
        task = store.get_task("task-1")["task"]
        self.assertEqual(task["contextId"], "ctx-1")
        self.assertEqual(task["state"], "submitted")

    def test_multiple_tasks_share_context_in_creation_order(self):
        store = TaskStore()
        store.create_task("t-1", "ctx")
        store.create_task("t-2", "ctx")
        store.create_task("t-3", "other")
        store.transition("t-1", "working")
        store.transition("t-2", "working")
        store.transition("t-2", "completed")

        ctx = store.get_context("ctx")
        self.assertEqual(ctx["contextId"], "ctx")
        self.assertEqual(ctx["total_tasks"], 2)
        self.assertEqual(ctx["active_tasks"], 1)  # t-1 working; t-2 terminal
        self.assertEqual([row["taskId"] for row in ctx["tasks"]], ["t-1", "t-2"])
        self.assertEqual(
            [(row["state"], row["terminal"]) for row in ctx["tasks"]],
            [("working", False), ("completed", True)],
        )
        other = store.get_context("other")
        self.assertEqual(other["total_tasks"], 1)
        self.assertEqual(other["active_tasks"], 1)

    def test_unknown_context_returns_zero_counts(self):
        store = TaskStore()
        ctx = store.get_context("never-seen")
        self.assertTrue(ctx["ok"])
        self.assertEqual(ctx["total_tasks"], 0)
        self.assertEqual(ctx["active_tasks"], 0)
        self.assertEqual(ctx["tasks"], [])

    def test_create_task_validates_arguments_and_copies_metadata(self):
        store = TaskStore()
        with self.assertRaises(A2AError):
            store.create_task("", "c")
        with self.assertRaises(A2AError):
            store.create_task("t", "")
        with self.assertRaises(A2AError):
            store.create_task("t", "c", metadata=["not", "dict"])

        meta = {"nested": {"value": 1}, "tags": ["a"]}
        store.create_task("t", "c", metadata=meta)
        # The store keeps a deep copy: mutating the caller's object after
        # creation must not leak into the stored record.
        meta["nested"]["value"] = 999
        meta["tags"].append("b")
        stored = store._tasks["t"]["metadata"]
        self.assertEqual(stored, {"nested": {"value": 1}, "tags": ["a"]})
        # The public read path still reports the task with its state.
        task = store.get_task("t")["task"]
        self.assertEqual(task["taskId"], "t")
        self.assertEqual(task["state"], "submitted")


# ---------------------------------------------------------------------------
# 2. Artifact incremental chunk protocol
# ---------------------------------------------------------------------------

class ArtifactProtocolTest(unittest.TestCase):
    def test_chunk_unknown_task(self):
        store = TaskStore()
        res = store.artifact_chunk("ghost", "a", [text_part("x")])
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "TASK_NOT_FOUND")
        self.assertIsNone(res["parts"])

    def test_chunk_on_submitted_task_blocked(self):
        store = TaskStore()
        store.create_task("t", "c")
        res = store.artifact_chunk("t", "a", [text_part("early")])
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "INVALID_ARTIFACT_STATE")
        task = store.get_task("t")["task"]
        self.assertEqual(task["artifacts"], [])

    def test_chunk_on_terminal_task_locked(self):
        for terminal in ("completed", "failed", "canceled", "rejected"):
            store = terminal_store(terminal)
            res = store.artifact_chunk("t", "a", [text_part("late")])
            self.assertFalse(res["ok"], terminal)
            self.assertEqual(res["error_code"], "TERMINAL_STATE_LOCKED", terminal)
            task = store.get_task("t")["task"]
            self.assertEqual(task["artifacts"], [])

    def test_replace_creates_artifact_with_chunk_count_one(self):
        store = working_store()
        res = store.artifact_chunk(
            "t", "art", [text_part("first")], name="report", last_chunk=False)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["chunk_count"], 1)
        self.assertFalse(res["closed"])
        self.assertEqual(res["parts"], [{"kind": "text", "text": "first"}])

        art = store.get_task("t")["task"]["artifacts"][0]
        self.assertEqual(art["artifactId"], "art")
        self.assertEqual(art["name"], "report")
        self.assertEqual(art["chunk_count"], 1)
        self.assertFalse(art["closed"])

    def test_replace_existing_open_is_wholesale_and_counts(self):
        store = working_store()
        store.artifact_chunk("t", "a", [text_part("draft")])
        res = store.artifact_chunk("t", "a", [text_part("part1")], name="new-name")
        self.assertTrue(res["ok"])
        self.assertEqual(res["chunk_count"], 2)
        self.assertEqual(res["parts"], [{"kind": "text", "text": "part1"}])

        art = store.get_task("t")["task"]["artifacts"][0]
        # Old parts were replaced, not concatenated.
        self.assertEqual(art["parts"], [{"kind": "text", "text": "part1"}])
        self.assertEqual(art["name"], "new-name")

        # Omitting name on a later replace keeps the previous name.
        store.artifact_chunk("t", "a", [text_part("part2")])
        art = store.get_task("t")["task"]["artifacts"][0]
        self.assertEqual(art["name"], "new-name")
        self.assertEqual(art["chunk_count"], 3)

    def test_replace_last_chunk_seals_artifact(self):
        store = working_store()
        store.artifact_chunk("t", "a", [text_part("one")])
        res = store.artifact_chunk(
            "t", "a", [text_part("two")], last_chunk=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["closed"])
        self.assertEqual(res["chunk_count"], 2)
        art = store.get_task("t")["task"]["artifacts"][0]
        self.assertTrue(art["closed"])

        # Both write modes are now refused without mutation.
        before = store.get_task("t")["task"]["artifacts"][0]
        r_replace = store.artifact_chunk("t", "a", [text_part("x")], append=False)
        r_append = store.artifact_chunk("t", "a", [text_part("y")], append=True)
        self.assertEqual(r_replace["error_code"], "ARTIFACT_CLOSED")
        self.assertEqual(r_append["error_code"], "ARTIFACT_CLOSED")
        after = store.get_task("t")["task"]["artifacts"][0]
        self.assertEqual(after, before)
        self.assertEqual(after["parts"], [{"kind": "text", "text": "two"}])

    def test_create_with_last_chunk_is_sealed_immediately(self):
        store = working_store()
        res = store.artifact_chunk(
            "t", "a", [text_part("done")], last_chunk=True)
        self.assertTrue(res["closed"])
        again = store.artifact_chunk("t", "a", [text_part("no")])
        self.assertEqual(again["error_code"], "ARTIFACT_CLOSED")

    def test_append_to_missing_artifact_fails(self):
        store = working_store()
        res = store.artifact_chunk(
            "t", "missing", [text_part("orphan")], append=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "ARTIFACT_NOT_FOUND")
        self.assertNotIn("missing", store.get_task("t")["task"]["artifacts"])

    def test_append_concatenates_adjacent_text_parts(self):
        store = working_store()
        store.artifact_chunk("t", "a", [text_part("hello ")])
        res = store.artifact_chunk(
            "t", "a", [text_part("world")], append=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["chunk_count"], 2)
        self.assertEqual(
            res["parts"], [{"kind": "text", "text": "hello world"}])
        art = store.get_task("t")["task"]["artifacts"][0]
        self.assertEqual(len(art["parts"]), 1)  # merged, not two parts

    def test_append_text_after_data_starts_new_part(self):
        store = working_store()
        store.artifact_chunk("t", "a", [data_part({"k": 1})])
        res = store.artifact_chunk("t", "a", [text_part("after-data")], append=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["parts"], [
            {"kind": "data", "data": {"k": 1}},
            {"kind": "text", "text": "after-data"},
        ])

    def test_append_data_after_text_appends_data_block(self):
        store = working_store()
        store.artifact_chunk("t", "a", [text_part("part1")])
        res = store.artifact_chunk(
            "t", "a",
            [text_part("+part2"), data_part({"k": 1})],
            append=True, last_chunk=True,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["closed"])
        self.assertEqual(res["chunk_count"], 2)
        # First incoming text merges with the stored trailing text; the
        # data block is appended as a separate element.
        self.assertEqual(res["parts"], [
            {"kind": "text", "text": "part1+part2"},
            {"kind": "data", "data": {"k": 1}},
        ])

    def test_append_data_blocks_accumulate(self):
        store = working_store()
        store.artifact_chunk("t", "a", [data_part({"n": 1})])
        res = store.artifact_chunk(
            "t", "a", [data_part({"n": 2}), file_part()], append=True)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["parts"]), 3)
        self.assertEqual(res["parts"][1], {"kind": "data", "data": {"n": 2}})
        self.assertEqual(res["parts"][2]["kind"], "file")
        self.assertEqual(res["chunk_count"], 2)

    def test_chunk_count_counts_chunk_operations_not_parts(self):
        store = working_store()
        store.artifact_chunk("t", "a", [text_part("a"), text_part("b")])  # 1
        store.artifact_chunk("t", "a", [text_part("c")], append=False)    # 2
        store.artifact_chunk("t", "a", [text_part("d")], append=True)     # 3
        art = store.get_task("t")["task"]["artifacts"][0]
        self.assertEqual(art["chunk_count"], 3)

    def test_part_and_snapshot_copies_are_isolated(self):
        store = working_store()
        incoming = [text_part("orig")]
        store.artifact_chunk("t", "a", incoming)
        incoming[0]["text"] = "mutated-input"  # must not reach the store

        first = store.get_task("t")["task"]["artifacts"][0]
        self.assertEqual(first["parts"][0]["text"], "orig")

        snap = store.get_task("t")["task"]
        snap["artifacts"][0]["parts"][0]["text"] = "mutated-snapshot"
        again = store.get_task("t")["task"]
        self.assertEqual(again["artifacts"][0]["parts"][0]["text"], "orig")

    def test_get_task_lists_artifacts_sorted_by_id(self):
        store = working_store()
        store.artifact_chunk("t", "zeta", [text_part("z")])
        store.artifact_chunk("t", "alpha", [text_part("a")])
        store.artifact_chunk("t", "mid", [text_part("m")])
        ids = [a["artifactId"] for a in store.get_task("t")["task"]["artifacts"]]
        self.assertEqual(ids, ["alpha", "mid", "zeta"])

    def test_part_schema_validation(self):
        store = working_store()
        bad_parts = [
            "not-a-dict",
            {"kind": "text"},
            {"kind": "text", "text": 123},
            {"kind": "data"},
            {"kind": "data", "data": []},
            {"kind": "file", "mimeType": "not-a-mime", "uri": "u"},
            {"kind": "file", "mimeType": "*/json", "uri": "u"},
            {"kind": "file", "mimeType": "application/pdf"},
            {"kind": "file", "mimeType": "application/pdf", "uri": ""},
            {"kind": "unknown", "x": 1},
        ]
        for bad in bad_parts:
            with self.assertRaises(A2AError, msg=f"parts={bad!r}"):
                store.artifact_chunk("t", "a", [bad])

        # Valid file part with parameters and uppercase is accepted.
        res = store.artifact_chunk(
            "t", "f", [file_part("Application/PDF; charset=binary")])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["parts"][0]["mimeType"],
                         "Application/PDF; charset=binary")

    def test_flags_must_be_booleans(self):
        store = working_store()
        with self.assertRaises(A2AError):
            store.artifact_chunk("t", "a", [text_part("x")], append="yes")
        with self.assertRaises(A2AError):
            store.artifact_chunk("t", "a", [text_part("x")], last_chunk=1)
        with self.assertRaises(A2AError):
            store.artifact_chunk("t", "a", "not-a-list")


# ---------------------------------------------------------------------------
# 3. MIME normalization / intersection / scoring
# ---------------------------------------------------------------------------

class MimeHelperTest(unittest.TestCase):
    def test_parse_normalizes(self):
        self.assertEqual(parse_mime("Application/JSON"), ("application", "json"))
        self.assertEqual(
            parse_mime("  Text/Markdown ; charset=utf-8 "),
            ("text", "markdown"),
        )
        self.assertEqual(parse_mime("*/*"), ("*", "*"))
        self.assertEqual(parse_mime("text/*"), ("text", "*"))
        self.assertEqual(parse_mime("application/vnd.api+json"),
                         ("application", "vnd.api+json"))

    def test_parse_rejects_invalid(self):
        for bad in ("", "   ", "application", "application/json/extra",
                    "*/json", "*/markdown", "application//json",
                    "app json/plain", "application/js on", "a/b/c"):
            with self.assertRaises(A2AError, msg=bad):
                parse_mime(bad)

    def test_intersection_table(self):
        def score(card, req):
            return mime_match_score(card, req)

        # Exact concrete match.
        self.assertEqual(score("application/json", "application/json"), 2)
        # Parameters / case are normalized away.
        self.assertEqual(
            score("application/json; charset=utf-8", "Application/JSON"), 2)
        # Card type wildcard.
        self.assertEqual(score("text/*", "text/markdown"), 1)
        # Card subtype wildcard with concrete type.
        self.assertEqual(score("application/*", "application/vnd+json"), 1)
        # Card fully wildcarded.
        self.assertEqual(score("*/*", "application/json"), 0)
        # Requirement-side wildcards also intersect.
        self.assertEqual(score("text/markdown", "text/*"), 2)
        self.assertEqual(score("application/json", "*/*"), 2)
        # Non-intersections.
        self.assertIsNone(score("application/json", "text/plain"))
        self.assertIsNone(score("text/markdown", "application/json"))
        self.assertIsNone(score("application/json", "application/xml"))
        # Type mismatch despite subtype wildcard.
        self.assertIsNone(score("text/*", "application/json"))

    def test_score_is_card_pattern_specificity(self):
        # When both sides are wildcards the card-side specificity decides.
        self.assertEqual(mime_match_score("*/*", "text/*"), 0)
        self.assertEqual(mime_match_score("text/*", "*/*"), 1)


# ---------------------------------------------------------------------------
# 4. Agent Card routing
# ---------------------------------------------------------------------------

def secure_card(card_id="agent", **overrides):
    """A card that satisfies every gate of the strict fixture requirement."""
    card = {
        "id": card_id,
        "name": card_id.title() + " Agent",
        "url": f"https://{card_id}.example/a2a",
        "priority": 0,
        "capabilities": {"streaming": True, "pushNotifications": True},
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["text/markdown"],
        "authSchemes": ["oauth2"],
        "requiredAuth": ["oauth2"],
        "skills": [{"id": "skill-1", "tags": ["finance", "report"]}],
    }
    card.update(overrides)
    return card


def secure_requirement(**overrides):
    req = {
        "inputMode": "application/json",
        "outputMode": "text/markdown",
        "requiredTags": ["finance", "report"],
        "streaming": True,
        "pushNotifications": True,
        "clientAuthSchemes": ["oauth2"],
        "requiredAuthSchemes": ["oauth2"],
    }
    req.update(overrides)
    return req


def open_card(card_id, priority=0, input_modes=("application/json",),
              output_modes=("text/markdown",), skills=None):
    """A card with no capability/auth gates and caller-chosen MIME modes."""
    return {
        "id": card_id,
        "name": card_id,
        "url": f"https://{card_id}.example/a2a",
        "priority": priority,
        "capabilities": {"streaming": True, "pushNotifications": True},
        "defaultInputModes": list(input_modes),
        "defaultOutputModes": list(output_modes),
        "authSchemes": [],
        "requiredAuth": [],
        "skills": skills if skills is not None else [{"id": "s", "tags": []}],
    }


def bare_requirement(input_mode="application/json", output_mode="text/markdown"):
    return {
        "inputMode": input_mode,
        "outputMode": output_mode,
        "requiredTags": [],
        "streaming": False,
        "pushNotifications": False,
        "clientAuthSchemes": [],
        "requiredAuthSchemes": [],
    }


class RouterMatchingTest(unittest.TestCase):
    def test_exact_card_matches_with_score_four(self):
        result = match_agent_cards([secure_card()], secure_requirement())
        self.assertTrue(result["ok"])
        self.assertEqual(result["selected"], "agent")
        self.assertEqual(result["matched_skills"], ["skill-1"])
        cand = result["candidates"][0]
        self.assertEqual(cand["mime_score"], 4)
        self.assertEqual(cand["priority"], 0)
        self.assertEqual(result["rejected"], [])

    def test_wildcard_mime_intersection_and_score(self):
        wild = secure_card(
            "wild", priority=90,
            defaultInputModes=["*/*"],
            defaultOutputModes=["text/*"],
            authSchemes=["oauth2", "bearer"],
        )
        result = match_agent_cards([wild], secure_requirement())
        self.assertEqual(result["selected"], "wild")
        self.assertEqual(result["candidates"][0]["mime_score"], 1)

    def test_exact_beats_high_priority_wildcard(self):
        wild = open_card("wild", priority=90,
                         input_modes=["*/*"], output_modes=["text/*"])
        exact = open_card("exact", priority=5)
        result = match_agent_cards([wild, exact], bare_requirement())
        self.assertEqual([c["id"] for c in result["candidates"]],
                         ["exact", "wild"])
        self.assertEqual(result["selected"], "exact")
        self.assertEqual(result["candidates"][0]["mime_score"], 4)
        self.assertEqual(result["candidates"][1]["mime_score"], 1)

    def test_ranking_skill_count_then_score_then_priority_then_id(self):
        # More matching skills ranks first even with a lower MIME score.
        multi = open_card("a-multi", priority=0,
                          input_modes=["*/*"], output_modes=["*/*"],
                          skills=[{"id": "k1", "tags": []},
                                  {"id": "k2", "tags": []}])
        single = open_card("b-exact", priority=100)
        result = match_agent_cards([single, multi], bare_requirement())
        self.assertEqual([c["id"] for c in result["candidates"]],
                         ["a-multi", "b-exact"])
        self.assertEqual(result["candidates"][0]["matched_skills"], ["k1", "k2"])
        self.assertEqual(result["candidates"][0]["mime_score"], 0)

        # Equal skill count and score -> priority descending.
        low = open_card("low", priority=5)
        high = open_card("high", priority=9)
        result = match_agent_cards([low, high], bare_requirement())
        self.assertEqual([c["id"] for c in result["candidates"]],
                         ["high", "low"])

        # Everything equal -> ascending id regardless of input order.
        cards = [open_card("zeta", priority=0), open_card("alpha", priority=0),
                 open_card("mid", priority=0)]
        result = match_agent_cards(cards, bare_requirement())
        self.assertEqual([c["id"] for c in result["candidates"]],
                         ["alpha", "mid", "zeta"])

    def test_skill_tags_case_insensitive_and_exact(self):
        card = secure_card(
            "tagged",
            skills=[{"id": "s1", "tags": ["FINANCE", "Report"]}],
        )
        result = match_agent_cards(
            [card], secure_requirement(requiredTags=["finance", "report"]))
        self.assertEqual(result["selected"], "tagged")

        # Tag matching is whole-string, lowercased membership.
        card2 = secure_card("tagged2", skills=[{"id": "s1", "tags": ["fin"]}])
        result2 = match_agent_cards(
            [card2], secure_requirement(requiredTags=["finance"]))
        self.assertIsNone(result2["selected"])
        self.assertEqual(result2["rejected"][0]["reasons"],
                         ["NO_MATCHING_SKILL"])

    def test_skill_modes_override_card_defaults(self):
        card = open_card(
            "modes",
            input_modes=["text/plain"], output_modes=["text/plain"],
            skills=[
                {"id": "override",
                 "inputModes": ["application/json"],
                 "outputModes": ["application/json"], "tags": []},
                {"id": "fallback", "tags": []},
            ],
        )
        result = match_agent_cards(
            [card], bare_requirement("application/json", "application/json"))
        self.assertEqual(result["selected"], "modes")
        self.assertEqual(result["candidates"][0]["matched_skills"], ["override"])
        self.assertEqual(result["candidates"][0]["mime_score"], 4)

    def test_skill_empty_own_modes_do_not_fall_back(self):
        card = open_card(
            "empty-modes",
            skills=[{"id": "empty", "inputModes": [], "outputModes": []}],
        )
        result = match_agent_cards([card], bare_requirement())
        self.assertIsNone(result["selected"])
        self.assertEqual(result["rejected"][0]["reasons"],
                         ["NO_MATCHING_SKILL"])

    def test_streaming_filter(self):
        no_stream = secure_card("no-stream",
                                capabilities={"streaming": False,
                                              "pushNotifications": True})
        result = match_agent_cards([no_stream], secure_requirement())
        self.assertIsNone(result["selected"])
        self.assertEqual(result["rejected"][0]["reasons"],
                         ["CAPABILITY_STREAMING"])

        # Requirement does not ask for streaming -> capability irrelevant.
        result = match_agent_cards(
            [no_stream], secure_requirement(streaming=False))
        self.assertEqual(result["selected"], "no-stream")

        # Missing capabilities block when required (is not True).
        missing = secure_card("missing-cap", capabilities={})
        result = match_agent_cards([missing], secure_requirement())
        self.assertIn("CAPABILITY_STREAMING",
                      result["rejected"][0]["reasons"])
        self.assertIn("CAPABILITY_PUSH",
                      result["rejected"][0]["reasons"])

    def test_push_filter(self):
        no_push = secure_card("no-push",
                              capabilities={"streaming": True,
                                            "pushNotifications": False})
        result = match_agent_cards([no_push], secure_requirement())
        self.assertEqual(result["rejected"][0]["reasons"],
                         ["CAPABILITY_PUSH"])
        result = match_agent_cards([no_push], secure_requirement(pushNotifications=False))
        self.assertEqual(result["selected"], "no-push")

    def test_client_auth_filter_case_insensitive(self):
        card = secure_card("mtls-card", requiredAuth=["mtls"])
        result = match_agent_cards(
            [card], secure_requirement(clientAuthSchemes=["OAuth2"]))
        self.assertEqual(result["rejected"][0]["reasons"],
                         ["MISSING_CLIENT_AUTH"])

        # The strict fixture's "OAuth2" client satisfies an "oauth2" card.
        card_oauth = secure_card("oauth-card", requiredAuth=["oauth2"])
        result = match_agent_cards(
            [card_oauth], secure_requirement(clientAuthSchemes=["OAuth2"]))
        self.assertEqual(result["selected"], "oauth-card")

        # Every card-required scheme must be offered.
        card_multi = secure_card("multi-auth", requiredAuth=["oauth2", "mtls"])
        result = match_agent_cards(
            [card_multi], secure_requirement(clientAuthSchemes=["oauth2"]))
        self.assertEqual(result["rejected"][0]["reasons"],
                         ["MISSING_CLIENT_AUTH"])

    def test_server_auth_filter_case_insensitive(self):
        card = secure_card("bearer-card", authSchemes=["bearer"])
        result = match_agent_cards(
            [card], secure_requirement(requiredAuthSchemes=["OAuth2"]))
        self.assertEqual(result["rejected"][0]["reasons"],
                         ["MISSING_SERVER_AUTH"])

        card_ok = secure_card("oauth-card", authSchemes=["oauth2", "bearer"])
        result = match_agent_cards(
            [card_ok], secure_requirement(requiredAuthSchemes=["OAUTH2"]))
        self.assertEqual(result["selected"], "oauth-card")

    def test_all_rejection_reasons_collected_in_order(self):
        bad = secure_card(
            "bad-all",
            capabilities={"streaming": False, "pushNotifications": False},
            authSchemes=["bearer"],
            requiredAuth=["mtls"],
            defaultInputModes=["text/plain"],
            defaultOutputModes=["text/plain"],
            skills=[{"id": "sX", "tags": ["unrelated"]}],
        )
        result = match_agent_cards([bad], secure_requirement())
        self.assertIsNone(result["selected"])
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["rejected"], [{
            "id": "bad-all",
            "reasons": [
                "CAPABILITY_STREAMING",
                "CAPABILITY_PUSH",
                "MISSING_CLIENT_AUTH",
                "MISSING_SERVER_AUTH",
                "NO_MATCHING_SKILL",
            ],
        }])

    def test_rejected_sorted_by_id_and_cards_order_independent(self):
        cards = [
            secure_card("zeta"),
            secure_card("alpha",
                        capabilities={"streaming": False, "pushNotifications": True}),
            secure_card("mid", requiredAuth=["nope"]),
        ]
        result = match_agent_cards(cards, secure_requirement())
        self.assertEqual([r["id"] for r in result["rejected"]],
                         ["alpha", "mid"])
        self.assertEqual(result["selected"], "zeta")

    def test_no_candidate_returns_empty_selection(self):
        card = secure_card("no-skill",
                           skills=[{"id": "s", "tags": ["other"]}])
        result = match_agent_cards([card], secure_requirement())
        self.assertIsNone(result["selected"])
        self.assertEqual(result["matched_skills"], [])
        self.assertEqual(result["candidates"], [])
        self.assertEqual(len(result["rejected"]), 1)
        self.assertEqual(result["rejected"][0]["reasons"],
                         ["NO_MATCHING_SKILL"])

    def test_route_schema_validation(self):
        req = secure_requirement()
        with self.assertRaises(A2AError):
            match_agent_cards("not-a-list", req)
        with self.assertRaises(A2AError):
            match_agent_cards([secure_card()], "not-a-dict")
        with self.assertRaises(A2AError):
            match_agent_cards([secure_card()],
                              {**req, "inputMode": "*/concrete"})
        with self.assertRaises(A2AError):
            match_agent_cards([secure_card("x"), secure_card("x")], req)
        with self.assertRaises(A2AError):
            match_agent_cards(
                [secure_card("dup-skill",
                             skills=[{"id": "s", "tags": []},
                                     {"id": "s", "tags": []}])],
                bare_requirement())
        with self.assertRaises(A2AError):
            match_agent_cards([secure_card("bad-prio", priority=1.5)], req)
        with self.assertRaises(A2AError):
            match_agent_cards([secure_card("bool-prio", priority=True)], req)
        with self.assertRaises(A2AError):
            match_agent_cards([secure_card("", )], req)
        with self.assertRaises(A2AError):
            match_agent_cards(
                [{"id": "c", "name": "n", "url": "u", "skills": [{"id": "s"}]}],
                {"inputMode": "bad-mime", "outputMode": "text/plain"})


# ---------------------------------------------------------------------------
# 5. End-to-end fixtures and case evaluation / CLI
# ---------------------------------------------------------------------------

class StrictFixtureContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.case = load_fixture("strict_a2a.json")
        cls.report = evaluate_case(cls.case)
        cls.results = cls.report["results"]

    def test_case_is_schema_valid(self):
        self.assertTrue(self.report["valid"], self.report.get("error"))
        self.assertIsNone(self.report["error"])
        self.assertEqual(len(self.results), len(self.case["operations"]))

    def test_protocol_error_code_sequence(self):
        expected = [
            (True, None),                        # 0 create task-1 @ ctx-1
            (False, "DUPLICATE_TASK_ID"),        # 1 duplicate task-1 @ ctx-2
            (False, "INVALID_TRANSITION"),        # 2 submitted -> completed
            (False, "INVALID_ARTIFACT_STATE"),   # 3 art-0 while submitted
            (True, None),                        # 4 submitted -> working
            (False, "ARTIFACT_NOT_FOUND"),       # 5 append art-1 missing
            (True, None),                        # 6 replace art-1 = draft
            (True, None),                        # 7 replace art-1 = part1
            (True, None),                        # 8 append + seal assembly
            (False, "ARTIFACT_CLOSED"),          # 9 late append after seal
            (True, None),                        # 10 working -> input-required
            (True, None),                        # 11 input-required -> working
            (True, None),                        # 12 working -> completed
            (False, "TERMINAL_STATE_LOCKED"),    # 13 completed -> failed
            (False, "TERMINAL_STATE_LOCKED"),    # 14 art-2 after terminal
            (True, None),                        # 15 create task-2 @ ctx-1
            (True, None),                        # 16 get_context ctx-1
            (True, None),                        # 17 route envelope
        ]
        self.assertEqual(len(self.results), len(expected))
        for index, (want_ok, want_code) in enumerate(expected):
            result = self.results[index]
            self.assertEqual(result["ok"], want_ok,
                             f"op {index}: {result}")
            self.assertEqual(result["error_code"], want_code,
                             f"op {index}: {result}")

    def test_assembled_artifact_after_sealed_append(self):
        chunk = self.results[8]
        self.assertEqual(chunk["artifactId"], "art-1")
        self.assertEqual(chunk["chunk_count"], 3)
        self.assertTrue(chunk["closed"])
        self.assertEqual(chunk["parts"], [
            {"kind": "text", "text": "part1+part2"},
            {"kind": "data", "data": {"k": 1}},
        ])
        # The sealed late write changed nothing.
        self.assertEqual(self.results[9]["error_code"], "ARTIFACT_CLOSED")

    def test_context_snapshot_after_scenario(self):
        ctx = self.results[16]
        self.assertEqual(ctx["contextId"], "ctx-1")
        self.assertEqual(ctx["total_tasks"], 2)
        self.assertEqual(ctx["active_tasks"], 1)
        self.assertEqual(ctx["tasks"], [
            {"taskId": "task-1", "state": "completed", "terminal": True,
             "artifact_count": 1},
            {"taskId": "task-2", "state": "submitted", "terminal": False,
             "artifact_count": 0},
        ])

    def test_route_decision(self):
        route = self.results[17]
        self.assertEqual(route["selected"], "agent-exact")
        self.assertEqual(route["matched_skills"], ["s1"])
        self.assertEqual(
            [(c["id"], c["mime_score"], c["priority"]) for c in route["candidates"]],
            [("agent-exact", 4, 5), ("agent-wild", 1, 90)],
        )
        self.assertEqual(
            [(r["id"], r["reasons"]) for r in route["rejected"]],
            [("agent-no-auth", ["MISSING_CLIENT_AUTH"]),
             ("agent-no-stream", ["CAPABILITY_STREAMING"])],
        )


class CaseEvaluationSchemaTest(unittest.TestCase):
    @staticmethod
    def run(operations, **case_overrides):
        case = {"name": "unit-case", "operations": operations}
        case.update(case_overrides)
        return evaluate_case(case)

    def test_unknown_op_invalidates_case(self):
        report = self.run([{"op": "frobnicate"}])
        self.assertFalse(report["valid"])
        self.assertIn("unsupported op", report["error"])
        self.assertEqual(report["results"], [])

    def test_bad_state_value_invalidates_case(self):
        report = self.run([{"op": "transition", "taskId": "t", "state": "done"}])
        self.assertFalse(report["valid"])
        self.assertIn("VALID_STATES", report["error"])

    def test_missing_required_identity_invalidates_case(self):
        report = self.run([{"op": "create_task", "taskId": "", "contextId": "c"}])
        self.assertFalse(report["valid"])
        report = self.run([{"op": "get_context"}])
        self.assertFalse(report["valid"])

    def test_malformed_part_invalidates_case(self):
        report = self.run([{
            "op": "artifact_chunk", "taskId": "t", "artifactId": "a",
            "parts": [{"kind": "file", "mimeType": "nope", "uri": "u"}],
        }])
        self.assertFalse(report["valid"])
        self.assertIn("invalid MIME", report["error"])

    def test_empty_or_missing_operations_invalidates(self):
        self.assertFalse(evaluate_case({"name": "x", "operations": []})["valid"])
        self.assertFalse(evaluate_case({"name": "x"})["valid"])
        self.assertFalse(evaluate_case([])["valid"])
        self.assertFalse(evaluate_case("not-a-case")["valid"])

    def test_bad_name_invalidates(self):
        report = evaluate_case({"name": "", "operations": []})
        self.assertFalse(report["valid"])

    def test_protocol_failures_keep_case_valid_and_continue(self):
        # A sequence where the first op fails at protocol level but the
        # second still executes against the shared store.
        report = self.run([
            {"op": "transition", "taskId": "missing", "state": "working"},
            {"op": "create_task", "taskId": "t", "contextId": "c"},
            {"op": "get_task", "taskId": "t"},
        ])
        self.assertTrue(report["valid"], report["error"])
        self.assertFalse(report["results"][0]["ok"])
        self.assertEqual(report["results"][0]["error_code"], "TASK_NOT_FOUND")
        self.assertTrue(report["results"][1]["ok"])
        self.assertTrue(report["results"][2]["ok"])


class CliTest(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "a2a_check.py"), *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def test_no_arguments_exits_2(self):
        proc = self.run_cli()
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("Usage", proc.stderr)

    def test_fixtures_exit_0_and_emit_reports(self):
        proc = self.run_cli(
            str(FIXTURES / "basic_a2a.json"),
            str(FIXTURES / "strict_a2a.json"),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual([r["name"] for r in reports],
                         ["basic_a2a", "strict_a2a"])
        self.assertTrue(all(r["valid"] for r in reports))
        strict = reports[1]
        self.assertEqual(strict["results"][1]["error_code"], "DUPLICATE_TASK_ID")
        self.assertEqual(strict["results"][17]["selected"], "agent-exact")

    def test_missing_file_exits_1_with_read_error(self):
        proc = self.run_cli(str(FIXTURES / "does_not_exist.json"))
        self.assertEqual(proc.returncode, 1)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertFalse(reports[0]["valid"])
        self.assertIn("read error", reports[0]["error"])

    def test_schema_invalid_case_file_exits_1(self):
        tmp_case = ROOT / ".tmp_invalid_case_for_tests.json"
        tmp_case.write_text(
            json.dumps({"name": "bad-cli-case",
                        "operations": [{"op": "nope"}]}),
            encoding="utf-8",
        )
        self.addCleanup(lambda: tmp_case.unlink(missing_ok=True))
        proc = self.run_cli(str(tmp_case))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(reports[0]["name"], "bad-cli-case")
        self.assertFalse(reports[0]["valid"])
        self.assertEqual(reports[0]["results"], [])


if __name__ == "__main__":
    unittest.main()
