"""Unit tests for the reactchk ReAct / Tool-Use trace checker."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from reactchk import (
    TraceSchemaError,
    canonical_call_signature,
    compress_trace,
    evaluate_case,
    validate_trace,
)

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # pragma: no cover - allow `python -m unittest`
    sys.path.insert(0, str(ROOT))


# --------------------------------------------------------------------------- #
# Step builders
# --------------------------------------------------------------------------- #
def thought(sid, content="think", **kw):
    st = {"step_id": sid, "type": "thought", "content": content}
    st.update(kw)
    return st


def action(sid, cid, tool="tool", args=None):
    return {"step_id": sid, "type": "action", "call_id": cid, "tool": tool,
            "args": args if args is not None else {}}


def actions(sid, calls):
    return {"step_id": sid, "type": "actions",
            "calls": [action(0, cid, tool, args) for cid, tool, args in calls]}


def observation(sid, cid, status="ok", output=None):
    return {"step_id": sid, "type": "observation", "call_id": cid,
            "status": status, "output": output}


def backtrack(sid, reason="retry", **target):
    return {"step_id": sid, "type": "backtrack", "reason": reason, **target}


def final_answer(sid, content="done"):
    return {"step_id": sid, "type": "final_answer", "content": content}


def call_cycle_trace(signatures):
    """Wrap a sequence of (tool, args) call signatures in a valid ReAct trace."""
    steps = []
    sid = 0
    for idx, (tool, args) in enumerate(signatures):
        sid += 1
        steps.append(thought(sid, "t%d" % idx))
        sid += 1
        steps.append(action(sid, "c%d" % idx, tool, args))
        sid += 1
        steps.append(observation(sid, "c%d" % idx))
    sid += 1
    steps.append(thought(sid, "wrap up"))
    sid += 1
    steps.append(final_answer(sid))
    return steps


def codes(report):
    return [v["code"] for v in report["violations"]]


def alert_kinds(report):
    return [a["kind"] for a in report["loop_alerts"]]


# --------------------------------------------------------------------------- #
# Canonical signatures
# --------------------------------------------------------------------------- #
class CanonicalSignatureTest(unittest.TestCase):
    def test_key_order_insensitive(self):
        self.assertEqual(
            canonical_call_signature("t", {"a": 1, "b": 2}),
            canonical_call_signature("t", {"b": 2, "a": 1}),
        )

    def test_nested_key_order_insensitive(self):
        left = {"filter": {"city": "Tokyo", "kind": "weather"}, "n": [{"x": 1, "y": 2}]}
        right = {"n": [{"y": 2, "x": 1}], "filter": {"kind": "weather", "city": "Tokyo"}}
        self.assertEqual(canonical_call_signature("t", left),
                         canonical_call_signature("t", right))

    def test_float_integer_normalization(self):
        self.assertEqual(
            canonical_call_signature("sql", {"limit": 10, "offset": 0}),
            canonical_call_signature("sql", {"offset": 0.0, "limit": 10.0}),
        )
        self.assertEqual(
            canonical_call_signature("sql", {"offset": -0.0}),
            canonical_call_signature("sql", {"offset": 0}),
        )

    def test_bool_distinct_from_int(self):
        self.assertNotEqual(
            canonical_call_signature("t", {"flag": True}),
            canonical_call_signature("t", {"flag": 1}),
        )
        self.assertNotEqual(
            canonical_call_signature("t", {"flag": False}),
            canonical_call_signature("t", {"flag": 0}),
        )

    def test_tool_participates_in_signature(self):
        self.assertNotEqual(
            canonical_call_signature("a", {"k": 1}),
            canonical_call_signature("b", {"k": 1}),
        )

    def test_compact_json_and_unicode(self):
        tool, payload = canonical_call_signature("t", {"k": "東京"})
        self.assertEqual(tool, "t")
        self.assertEqual(payload, '{"k":"東京"}')
        self.assertNotIn(" ", payload)


# --------------------------------------------------------------------------- #
# Schema validation
# --------------------------------------------------------------------------- #
class SchemaValidationTest(unittest.TestCase):
    def _case(self, steps, config=None):
        return {"name": "schema", "config": config or {},
                "operations": [{"op": "validate", "steps": steps}]}

    def test_empty_steps_rejected(self):
        rep = evaluate_case(self._case([]))
        self.assertFalse(rep["valid"])
        self.assertIn("non-empty steps list", rep["error"])

    def test_non_increasing_and_bool_step_id_rejected(self):
        good = [thought(1), final_answer(2)]
        bad_order = [thought(1), thought(1)]
        with self.assertRaises(TraceSchemaError):
            validate_trace(bad_order)
        bool_id = [{"step_id": True, "type": "thought", "content": "x"}]
        with self.assertRaises(TraceSchemaError):
            validate_trace(bool_id)
        self.assertTrue(validate_trace(good)["valid_trace"])

    def test_unknown_type_rejected(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([{"step_id": 1, "type": "reflection", "content": "x"}])

    def test_action_requires_fields(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1), {"step_id": 2, "type": "action",
                                         "call_id": "c", "tool": "t"}])
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1), {"step_id": 2, "type": "action",
                                         "call_id": "", "tool": "t", "args": {}}])

    def test_actions_requires_non_empty_calls(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1), {"step_id": 2, "type": "actions", "calls": []}])

    def test_observation_status_and_output(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1), action(2, "c"),
                            observation(3, "c", status="boom")])
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1), action(2, "c"),
                            observation(3, "c", output=float("inf"))])

    def test_backtrack_needs_exactly_one_target(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1), backtrack(2, reason="r")])
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1),
                            backtrack(2, target_step_id=1, target_checkpoint="cp")])
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1), backtrack(2, target_step_id=True)])

    def test_duplicate_checkpoint_rejected(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1, checkpoint_id="cp"),
                            thought(2, checkpoint_id="cp"), final_answer(3)])

    def test_config_knob_validation(self):
        steps = call_cycle_trace([("t", {})])
        with self.assertRaises(TraceSchemaError):
            validate_trace(steps, {"max_repeat": True})
        with self.assertRaises(TraceSchemaError):
            validate_trace(steps, {"max_repeat": 1})
        with self.assertRaises(TraceSchemaError):
            validate_trace(steps, {"max_oscillation_cycles": 1})
        with self.assertRaises(TraceSchemaError):
            validate_trace(steps, {"max_consecutive_errors": 0})
        with self.assertRaises(TraceSchemaError):
            validate_trace(steps, {"require_final_answer": "yes"})

    def test_bad_case_shape(self):
        self.assertFalse(evaluate_case({"operations": []})["valid"])
        self.assertFalse(evaluate_case({"operations": [{"op": "validate"}]})["valid"])
        self.assertFalse(
            evaluate_case({"operations": [{"op": "frobnicate",
                                           "steps": [thought(1)]}]})["valid"]
        )


# --------------------------------------------------------------------------- #
# State machine lifecycle violations
# --------------------------------------------------------------------------- #
class StateMachineTest(unittest.TestCase):
    def test_happy_linear_and_basic_counts(self):
        steps = [thought(1), action(2, "c1"), observation(3, "c1"),
                 thought(4), final_answer(5)]
        rep = validate_trace(steps)
        self.assertTrue(rep["valid_trace"])
        self.assertEqual(rep["tool_calls_count"], 1)
        self.assertEqual(rep["total_steps"], 5)
        self.assertEqual(rep["violations"], [])

    def test_unclosed_and_missing_final_answer(self):
        rep = validate_trace([thought(1), action(2, "c1")])
        self.assertIn("unclosed_pending_calls", codes(rep))
        self.assertIn("missing_final_answer", codes(rep))
        # End-of-trace violations carry step_id None.
        self.assertIsNone(rep["violations"][-1]["step_id"])

    def test_require_final_answer_false_suppresses_missing(self):
        rep = validate_trace([thought(1), action(2, "c1"), observation(3, "c1")],
                             {"require_final_answer": False})
        self.assertNotIn("missing_final_answer", codes(rep))
        self.assertTrue(rep["valid_trace"])

    def test_action_without_thought(self):
        rep = validate_trace([action(1, "c1")])
        self.assertIn("action_without_thought", codes(rep))

    def test_consecutive_thought(self):
        rep = validate_trace([thought(1), thought(2), final_answer(3)])
        self.assertIn("consecutive_thought", codes(rep))

    def test_action_while_pending_and_parallel_convergence(self):
        # Parallel calls converge in any order: valid.
        happy = [thought(1), actions(2, [("a", "t1", {}), ("b", "t2", {})]),
                 observation(3, "b"), observation(4, "a"),
                 thought(5), final_answer(6)]
        self.assertTrue(validate_trace(happy)["valid_trace"])
        # A thought while one parallel call is still pending violates.
        unresolved = [thought(1), actions(2, [("a", "t1", {}), ("b", "t2", {})]),
                      observation(3, "a"), thought(4), final_answer(5)]
        self.assertIn("unresolved_pending_calls", codes(validate_trace(unresolved)))

    def test_orphan_and_duplicate_observation(self):
        orphan = validate_trace([thought(1), action(2, "c1"),
                                 observation(3, "ghost"), observation(4, "c1"),
                                 thought(5), final_answer(6)])
        self.assertIn("orphan_observation", codes(orphan))
        dup = validate_trace([thought(1), action(2, "c1"), observation(3, "c1"),
                              observation(4, "c1"), thought(5), final_answer(6)])
        self.assertIn("duplicate_observation", codes(dup))

    def test_duplicate_call_id_global_and_in_parallel(self):
        reused = validate_trace([
            thought(1, checkpoint_id="cp"), action(2, "c1"), observation(3, "c1"),
            thought(4), backtrack(5, target_checkpoint="cp"),
            action(6, "c1"), observation(7, "c1", status="error"),
            thought(8), final_answer(9),
        ])
        self.assertIn("duplicate_call_id", codes(reused))
        same_batch = validate_trace([
            thought(1), actions(2, [("x", "t", {}), ("x", "t", {})]),
            observation(3, "x"), thought(4), final_answer(5),
        ])
        self.assertIn("duplicate_call_id", codes(same_batch))

    def test_step_after_final_answer_and_final_without_thought(self):
        after = validate_trace([thought(1), final_answer(2), thought(3)])
        self.assertIn("step_after_final_answer", codes(after))
        bare = validate_trace([final_answer(1)])
        self.assertIn("final_answer_without_thought", codes(bare))

    def test_backtrack_while_pending(self):
        rep = validate_trace([thought(1, checkpoint_id="cp"), action(2, "c1"),
                              backtrack(3, target_checkpoint="cp")])
        self.assertIn("backtrack_while_pending", codes(rep))

    def test_invalid_backtrack_targets(self):
        unknown = validate_trace([thought(1), backtrack(2, target_checkpoint="nope"),
                                  final_answer(3)])
        self.assertIn("invalid_backtrack_target", codes(unknown))
        non_thought = validate_trace([thought(1), action(2, "c1"),
                                      backtrack(3, target_step_id=2)])
        self.assertIn("invalid_backtrack_target", codes(non_thought))
        # Checkpoint already reverted by an earlier backtrack.
        reverted = validate_trace([
            thought(1, checkpoint_id="root"),
            thought(2, checkpoint_id="branch"),
            backtrack(3, target_checkpoint="root"),
            backtrack(4, target_checkpoint="branch"),
            thought(5), final_answer(6),
        ])
        self.assertIn("invalid_backtrack_target", codes(reverted))

    def test_backtrack_resets_thought_adjacency(self):
        # thought -> backtrack -> thought is legal; thought -> backtrack -> action legal.
        steps = [
            thought(1, checkpoint_id="cp"), action(2, "c1"), observation(3, "c1"),
            backtrack(4, target_checkpoint="cp"),
            thought(5), action(6, "c2"), observation(7, "c2"),
            thought(8), final_answer(9),
        ]
        self.assertTrue(validate_trace(steps)["valid_trace"])


# --------------------------------------------------------------------------- #
# Repeat / oscillation / error circuit breaker
# --------------------------------------------------------------------------- #
class LoopBreakerTest(unittest.TestCase):
    def test_repeat_loop_fires_once_at_threshold(self):
        sigs = [("sql", {"q": 1})] * 4
        rep = validate_trace(call_cycle_trace(sigs), {"max_repeat": 3})
        repeats = [a for a in rep["loop_alerts"] if a["kind"] == "repeat_loop"]
        self.assertEqual(len(repeats), 1)
        self.assertEqual(repeats[0]["count"], 3)
        self.assertEqual(repeats[0]["args_json"], '{"q":1}')
        self.assertTrue(rep["circuit_broken"])

    def test_repeat_uses_canonical_key_order(self):
        sigs = [("sql", {"a": 1, "b": 2}),
                ("sql", {"b": 2, "a": 1}),
                ("sql", {"a": 1, "b": 2})]
        rep = validate_trace(call_cycle_trace(sigs), {"max_repeat": 3})
        self.assertEqual(alert_kinds(rep), ["repeat_loop"])

    def test_period_two_oscillation_with_rotation_dedup(self):
        sigs = [("fetch", {}), ("parse", {})] * 4  # A B A B A B A B
        rep = validate_trace(call_cycle_trace(sigs), {"max_oscillation_cycles": 3})
        osc = [a for a in rep["loop_alerts"] if a["kind"] == "oscillation_loop"]
        self.assertEqual(len(osc), 1)  # one continuous episode, rotation-deduped
        self.assertEqual(osc[0]["period"], 2)
        self.assertEqual(osc[0]["cycles"], 3)
        self.assertEqual(osc[0]["tools"], ["fetch", "parse"])

    def test_new_oscillation_episode_after_break(self):
        sigs = [("a", {}), ("b", {}), ("a", {}), ("b", {}),
                ("x", {}),
                ("a", {}), ("b", {}), ("a", {}), ("b", {})]
        rep = validate_trace(call_cycle_trace(sigs), {"max_oscillation_cycles": 2})
        osc = [a for a in rep["loop_alerts"] if a["kind"] == "oscillation_loop"]
        self.assertEqual(len(osc), 2)

    def test_period_three_oscillation(self):
        sigs = [("a", {}), ("b", {}), ("c", {})] * 2
        rep = validate_trace(call_cycle_trace(sigs), {"max_oscillation_cycles": 2})
        osc = [a for a in rep["loop_alerts"] if a["kind"] == "oscillation_loop"]
        self.assertEqual(len(osc), 1)
        self.assertEqual(osc[0]["period"], 3)
        self.assertEqual(osc[0]["tools"], ["a", "b", "c"])

    def test_uniform_run_never_oscillates(self):
        sigs = [("a", {})] * 6
        rep = validate_trace(call_cycle_trace(sigs),
                             {"max_repeat": 3, "max_oscillation_cycles": 2})
        self.assertEqual(alert_kinds(rep), ["repeat_loop"])

    def test_consecutive_error_breaker_and_ok_reset(self):
        def error_trace(statuses):
            steps = [thought(1)]
            sid = 2
            for idx, status in enumerate(statuses):
                cid = "e%d" % idx
                steps.append(action(sid, cid, "rpc", {"n": idx}))
                sid += 1
                steps.append(observation(sid, cid, status=status, output="x"))
                sid += 1
                steps.append(thought(sid))
                sid += 1
            steps.append(final_answer(sid))
            return steps

        tripped = validate_trace(error_trace(["error", "error", "error"]),
                                 {"max_consecutive_errors": 3})
        errs = [a for a in tripped["loop_alerts"] if a["kind"] == "consecutive_errors"]
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]["count"], 3)
        self.assertEqual(errs[0]["call_id"], "e2")

        reset = validate_trace(error_trace(["error", "error", "ok", "error", "error"]),
                               {"max_consecutive_errors": 3})
        self.assertNotIn("consecutive_errors", alert_kinds(reset))
        self.assertFalse(reset["circuit_broken"])


# --------------------------------------------------------------------------- #
# Backtrack compression
# --------------------------------------------------------------------------- #
class CompressionTest(unittest.TestCase):
    def test_plain_trace_renumbering_keeps_orig_ids(self):
        steps = [thought(1), action(2, "c1"), observation(3, "c1"),
                 thought(4), final_answer(5)]
        out = compress_trace(steps)
        self.assertTrue(out["valid_trace"])
        self.assertEqual([s["step_id"] for s in out["compressed_steps"]], [1, 2, 3, 4, 5])
        self.assertEqual([s["orig_step_id"] for s in out["compressed_steps"]], [1, 2, 3, 4, 5])
        self.assertEqual(out["compression_stats"]["saved_steps"], 0)
        self.assertEqual(out["compression_stats"]["compression_ratio"], 0.0)

    def test_nested_multilevel_backtrack_stats(self):
        steps = [
            thought(1, checkpoint_id="cp1"),
            action(2, "a1"), observation(3, "a1"),
            thought(4, checkpoint_id="cp2"),
            action(5, "a2"), observation(6, "a2"),
            backtrack(7, target_checkpoint="cp1"),          # reverts 4,5,6
            thought(8), action(9, "a3"), observation(10, "a3"),
            backtrack(11, target_step_id=1),                # reverts 8,9,10
            thought(12), action(13, "a4"), observation(14, "a4"),
            thought(15), final_answer(16),
        ]
        out = compress_trace(steps)
        self.assertTrue(out["valid_trace"])
        stats = out["compression_stats"]
        self.assertEqual(stats["original_steps"], 16)
        # First backtrack (to step 1) pops 4/5/6: 3 pops.  Second backtrack
        # (also to step 1) pops the live stack above it: 2/3/8/9/10: 5 pops.
        self.assertEqual(stats["reverted_steps"], 8)
        self.assertEqual(stats["backtrack_markers"], 2)
        self.assertEqual(stats["effective_steps"], 6)
        self.assertEqual(stats["saved_steps"], 10)
        self.assertEqual(stats["compression_ratio"], 0.625)
        self.assertEqual(
            [s["orig_step_id"] for s in out["compressed_steps"]],
            [1, 12, 13, 14, 15, 16],
        )
        self.assertEqual(
            [s["step_id"] for s in out["compressed_steps"]], list(range(1, 7))
        )
        # No backtrack marker survives on the mainline.
        self.assertTrue(all(s["type"] != "backtrack" for s in out["compressed_steps"]))

    def test_invalid_trace_not_compressed(self):
        out = compress_trace([thought(1), action(2, "c1")])
        self.assertFalse(out["valid_trace"])
        self.assertIsNone(out["compressed_steps"])
        self.assertIsNone(out["compression_stats"])

    def test_analyze_combines_validation_and_compression(self):
        steps = [
            thought(1, checkpoint_id="cp"), action(2, "c1"),
            observation(3, "c1", status="error"),
            thought(4), backtrack(5, target_checkpoint="cp"),
            thought(6), action(7, "c2"), observation(8, "c2"),
            thought(9), final_answer(10),
        ]
        out = compress_trace(steps)
        stats = out["compression_stats"]
        self.assertEqual(stats["reverted_steps"], 3)
        self.assertEqual(stats["backtrack_markers"], 1)
        self.assertEqual(stats["effective_steps"], 6)


# --------------------------------------------------------------------------- #
# Fixture and CLI integration
# --------------------------------------------------------------------------- #
class FixtureIntegrationTest(unittest.TestCase):
    def test_basic_fixture(self):
        case = json.loads((ROOT / "fixtures/basic_trace.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertTrue(r0["valid_trace"])
        self.assertFalse(r0["circuit_broken"])
        self.assertEqual(r0["tool_calls_count"], 1)
        stats = r0["compression_stats"]
        self.assertEqual(stats["original_steps"], 5)
        self.assertEqual(stats["effective_steps"], 5)
        self.assertEqual(stats["saved_steps"], 0)

    def test_strict_fixture_all_operations(self):
        case = json.loads((ROOT / "fixtures/strict_trace.json").read_text(encoding="utf-8"))
        report = evaluate_case(case)
        # Case-level schema is valid even though one trace has lifecycle violations.
        self.assertTrue(report["valid"])
        self.assertEqual([r["op"] for r in report["results"]],
                         ["analyze", "validate", "validate", "validate", "analyze"])

        backtrack_op, repeat_op, osc_op, error_op, broken_op = report["results"]

        stats = backtrack_op["compression_stats"]
        self.assertEqual((stats["original_steps"], stats["effective_steps"],
                          stats["reverted_steps"], stats["backtrack_markers"],
                          stats["saved_steps"]), (10, 6, 3, 1, 4))
        self.assertEqual(stats["compression_ratio"], 0.4)
        self.assertEqual(backtrack_op["tool_calls_count"], 3)

        self.assertEqual(alert_kinds(repeat_op), ["repeat_loop"])
        self.assertEqual(alert_kinds(osc_op), ["oscillation_loop"])
        self.assertEqual(osc_op["loop_alerts"][0]["period"], 2)
        self.assertEqual(alert_kinds(error_op), ["consecutive_errors"])

        self.assertFalse(broken_op["valid_trace"])
        self.assertIsNone(broken_op["compressed_steps"])
        self.assertEqual(
            codes(broken_op),
            ["action_while_pending", "action_without_thought",
             "orphan_observation", "step_after_final_answer"],
        )

    def test_cli_exit_codes_and_output_order(self):
        import react_check

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = react_check.main([])
        self.assertEqual(code, 2)

        basic = str(ROOT / "fixtures/basic_trace.json")
        strict = str(ROOT / "fixtures/strict_trace.json")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = react_check.main([basic, strict])
        self.assertEqual(code, 0)
        reports = json.loads(buf.getvalue())
        self.assertEqual([r["name"] for r in reports], ["basic_trace", "strict_trace"])

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write("{not json")
            bad_path = fh.name
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = react_check.main([bad_path])
        self.assertEqual(code, 1)
        report = json.loads(buf.getvalue())[0]
        self.assertFalse(report["valid"])
        self.assertIn("read error", report["error"])


if __name__ == "__main__":
    unittest.main()

