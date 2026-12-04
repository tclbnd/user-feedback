"""Unit tests for the full reactchk state machine, circuit breaker and compressor."""
import json
import unittest
from pathlib import Path

from reactchk import (
    TraceSchemaError,
    analyze_trace,
    canonical_call_signature,
    compress_trace,
    evaluate_case,
    validate_trace,
)

ROOT = Path(__file__).resolve().parent.parent


def thought(sid, content, checkpoint_id=None):
    st = {"step_id": sid, "type": "thought", "content": content}
    if checkpoint_id is not None:
        st["checkpoint_id"] = checkpoint_id
    return st


def action(sid, cid, tool, args=None):
    return {"step_id": sid, "type": "action", "call_id": cid, "tool": tool, "args": args or {}}


def actions(sid, calls):
    return {"step_id": sid, "type": "actions", "calls": calls}


def call(cid, tool, args=None):
    return {"call_id": cid, "tool": tool, "args": args or {}}


def observation(sid, cid, status="ok", output=None):
    return {"step_id": sid, "type": "observation", "call_id": cid,
            "status": status, "output": output}


def backtrack_cp(sid, cp, reason="retry"):
    return {"step_id": sid, "type": "backtrack", "target_checkpoint": cp, "reason": reason}


def backtrack_step(sid, target_id, reason="retry"):
    return {"step_id": sid, "type": "backtrack", "target_step_id": target_id, "reason": reason}


def final(sid, content="done"):
    return {"step_id": sid, "type": "final_answer", "content": content}


def codes(result):
    return [v["code"] for v in result["violations"]]


def alert_kinds(result):
    return [a["kind"] for a in result["loop_alerts"]]


class CanonicalSignatureTest(unittest.TestCase):
    def test_key_order_insensitive(self):
        self.assertEqual(
            canonical_call_signature("sql", {"limit": 10, "offset": 0}),
            canonical_call_signature("sql", {"offset": 0, "limit": 10}),
        )

    def test_integral_float_normalization(self):
        self.assertEqual(
            canonical_call_signature("sql", {"limit": 10, "offset": 0}),
            canonical_call_signature("sql", {"limit": 10.0, "offset": 0.0}),
        )
        self.assertEqual(
            canonical_call_signature("sql", {"offset": -0.0})[1],
            '{"offset":0}',
        )

    def test_bool_distinct_from_int(self):
        self.assertNotEqual(
            canonical_call_signature("t", {"retry": True}),
            canonical_call_signature("t", {"retry": 1}),
        )

    def test_nested_structures_and_unicode(self):
        a = {"filter": {"b": 2, "a": [1, {"x": 1.0}]}, "q": "東京"}
        b = {"q": "東京", "filter": {"a": [1, {"x": 1}], "b": 2}}
        self.assertEqual(canonical_call_signature("search", a),
                         canonical_call_signature("search", b))


class SchemaValidationTest(unittest.TestCase):
    def test_empty_steps_rejected(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([])

    def test_step_id_must_be_strictly_increasing_positive_int(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1, "a"), thought(1, "b")])
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(0, "a")])
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(True, "a")])

    def test_unknown_type_and_bad_fields_rejected(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([{"step_id": 1, "type": "nope"}])
        with self.assertRaises(TraceSchemaError):
            validate_trace([{"step_id": 1, "type": "thought"}])
        with self.assertRaises(TraceSchemaError):
            validate_trace([{"step_id": 1, "type": "action", "call_id": "c1",
                            "tool": "t", "args": "not-an-object"}, thought(2, "x")])
        with self.assertRaises(TraceSchemaError):
            validate_trace([{"step_id": 1, "type": "actions", "calls": []}])
        with self.assertRaises(TraceSchemaError):
            validate_trace([{"step_id": 1, "type": "observation", "call_id": "c1",
                             "status": "maybe", "output": None}])

    def test_backtrack_needs_exactly_one_target(self):
        steps = [thought(1, "a"),
                 {"step_id": 2, "type": "backtrack", "reason": "r"}]
        with self.assertRaises(TraceSchemaError):
            validate_trace(steps)
        steps = [thought(1, "a", "cp1"),
                 {"step_id": 2, "type": "backtrack", "reason": "r",
                  "target_step_id": 1, "target_checkpoint": "cp1"}]
        with self.assertRaises(TraceSchemaError):
            validate_trace(steps)

    def test_non_finite_values_rejected(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1, "a"), action(2, "c1", "t", {"x": float("nan")}),
                            observation(3, "c1"), final(4, "z")])

    def test_config_validation(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1, "a")], {"max_repeat": 1})
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1, "a")], {"max_repeat": True})
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1, "a")], {"require_final_answer": "yes"})

    def test_duplicate_checkpoint_id_rejected(self):
        with self.assertRaises(TraceSchemaError):
            validate_trace([thought(1, "a", "cp"), thought(2, "b", "cp")])


class StateMachineTest(unittest.TestCase):
    def _happy(self):
        return [thought(1, "plan"), action(2, "c1", "weather", {"city": "Tokyo"}),
                observation(3, "c1", output={"temp": 22}), thought(4, "reply"),
                final(5, "22C")]

    def test_happy_path(self):
        res = validate_trace(self._happy())
        self.assertTrue(res["valid_trace"])
        self.assertEqual(res["tool_calls_count"], 1)

    def test_unclosed_pending_and_missing_final(self):
        res = validate_trace([thought(1, "p"), action(2, "c1", "t")])
        self.assertIn("unclosed_pending_calls", codes(res))
        self.assertIn("missing_final_answer", codes(res))

    def test_require_final_answer_false(self):
        steps = [thought(1, "p"), action(2, "c1", "t"), observation(3, "c1")]
        res = validate_trace(steps, {"require_final_answer": False})
        self.assertTrue(res["valid_trace"])

    def test_action_without_thought(self):
        res = validate_trace([action(1, "c1", "t"), observation(2, "c1"), final(3, "z")])
        self.assertIn("action_without_thought", codes(res))
        self.assertIn("final_answer_without_thought", codes(res))

    def test_consecutive_thought(self):
        res = validate_trace([thought(1, "a"), thought(2, "b"), final(3, "z")])
        self.assertIn("consecutive_thought", codes(res))

    def test_step_after_final_answer(self):
        res = validate_trace(self._happy() + [thought(6, "extra")])
        self.assertIn("step_after_final_answer", codes(res))

    def test_duplicate_call_id_and_duplicate_observation(self):
        steps = [thought(1, "p"),
                 action(2, "c1", "t"),
                 observation(3, "c1"),
                 thought(4, "p2"),
                 action(5, "c1", "t"),
                 observation(6, "c1"),
                 thought(7, "p3"), final(8, "z")]
        res = validate_trace(steps)
        self.assertIn("duplicate_call_id", codes(res))
        self.assertIn("duplicate_observation", codes(res))

    def test_orphan_observation(self):
        steps = [thought(1, "p"), action(2, "c1", "t"),
                 observation(3, "ghost"), observation(4, "c1"),
                 thought(5, "x"), final(6, "z")]
        res = validate_trace(steps)
        self.assertEqual(codes(res), ["orphan_observation"])
        self.assertFalse(res["valid_trace"])

    def test_parallel_actions_must_fully_converge(self):
        steps = [thought(1, "p"),
                 actions(2, [call("a", "t1"), call("b", "t2")]),
                 observation(3, "b"),
                 thought(4, "too early"),
                 observation(5, "a"),
                 final(6, "z")]
        res = validate_trace(steps)
        self.assertIn("unresolved_pending_calls", codes(res))

    def test_parallel_actions_converge_out_of_order(self):
        steps = [thought(1, "p"),
                 actions(2, [call("a", "t1"), call("b", "t2")]),
                 observation(3, "b"), observation(4, "a"),
                 thought(5, "all done"), final(6, "z")]
        res = validate_trace(steps)
        self.assertTrue(res["valid_trace"], res["violations"])
        self.assertEqual(res["tool_calls_count"], 2)

    def test_action_while_pending(self):
        steps = [thought(1, "p"), action(2, "a", "t"), action(3, "b", "t"),
                 observation(4, "a"), observation(5, "b"),
                 thought(6, "x"), final(7, "z")]
        res = validate_trace(steps)
        self.assertIn("action_while_pending", codes(res))

    def test_backtrack_while_pending_rejected(self):
        steps = [thought(1, "p", "cp"), action(2, "a", "t"),
                 backtrack_cp(3, "cp"), thought(4, "x"), final(5, "z")]
        res = validate_trace(steps)
        self.assertIn("backtrack_while_pending", codes(res))

    def test_invalid_backtrack_target(self):
        steps = [thought(1, "p"), action(2, "a", "t"), observation(3, "a"),
                 backtrack_step(4, 2), thought(5, "x"), final(6, "z")]
        res = validate_trace(steps)
        self.assertIn("invalid_backtrack_target", codes(res))
        steps2 = [thought(1, "p"), action(2, "a", "t"), observation(3, "a"),
                  backtrack_cp(4, "missing"), thought(5, "x"), final(6, "z")]
        res2 = validate_trace(steps2)
        self.assertIn("invalid_backtrack_target", codes(res2))


class LoopDetectionTest(unittest.TestCase):
    def _tool_loop(self, tool, args_list):
        steps = [thought(1, "start")]
        sid = 2
        for i, args in enumerate(args_list):
            steps.append(action(sid, "c" + str(sid), tool, args))
            sid += 1
            steps.append(observation(sid, "c" + str(sid - 1)))
            sid += 1
            steps.append(thought(sid, "t" + str(i)))
            sid += 1
        steps.append(final(sid, "z"))
        return steps

    def test_repeat_loop_fires_once_with_canonical_args(self):
        args_list = [{"limit": 10, "offset": 0},
                     {"offset": 0.0, "limit": 10.0},
                     {"limit": 10, "offset": -0.0}]
        res = validate_trace(self._tool_loop("sql", args_list))
        loops = [a for a in res["loop_alerts"] if a["kind"] == "repeat_loop"]
        self.assertEqual(len(loops), 1)
        self.assertEqual(loops[0]["count"], 3)
        self.assertEqual(loops[0]["args_json"], '{"limit":10,"offset":0}')
        self.assertTrue(res["circuit_broken"])

    def test_repeat_loop_threshold_configurable(self):
        steps = self._tool_loop("t", [{"k": 1}, {"k": 1}])
        res = validate_trace(steps, {"max_repeat": 2})
        self.assertEqual(alert_kinds(res).count("repeat_loop"), 1)

    def test_period_two_oscillation(self):
        args_list = [{"k": "a"}, {"k": "b"}, {"k": "a"}, {"k": "b"}]
        res = validate_trace(self._tool_loop("fetch", args_list))
        osc = [a for a in res["loop_alerts"] if a["kind"] == "oscillation_loop"]
        self.assertEqual(len(osc), 1)
        self.assertEqual(osc[0]["period"], 2)
        self.assertEqual(osc[0]["cycles"], 2)

    def test_period_three_oscillation(self):
        args_list = [{"k": "a"}, {"k": "b"}, {"k": "c"},
                     {"k": "a"}, {"k": "b"}, {"k": "c"}]
        res = validate_trace(self._tool_loop("t", args_list))
        osc = [a for a in res["loop_alerts"] if a["kind"] == "oscillation_loop"]
        self.assertEqual(len(osc), 1)
        self.assertEqual(osc[0]["period"], 3)
        self.assertEqual(osc[0]["tools"], ["t", "t", "t"])

    def test_uniform_calls_are_repeat_not_oscillation(self):
        args_list = [{"k": 1}, {"k": 1}, {"k": 1}, {"k": 1}]
        res = validate_trace(self._tool_loop("t", args_list),
                             {"max_repeat": 3, "max_oscillation_cycles": 2})
        kinds = alert_kinds(res)
        self.assertEqual(kinds.count("repeat_loop"), 1)
        self.assertNotIn("oscillation_loop", kinds)

    def test_oscillation_dedup_across_rotation_and_rearm(self):
        # A,B,A,B fires once; continuing B,A,B,A is the same cyclic episode.
        args_list = [{"k": "a"}, {"k": "b"}, {"k": "a"}, {"k": "b"},
                     {"k": "a"}, {"k": "b"}]
        res = validate_trace(self._tool_loop("t", args_list))
        osc = [a for a in res["loop_alerts"] if a["kind"] == "oscillation_loop"]
        self.assertEqual(len(osc), 1)
        # Breaking the pattern, then re-entering the same oscillation re-arms.
        args_list2 = [{"k": "a"}, {"k": "b"}, {"k": "a"}, {"k": "b"},
                      {"k": "z"},
                      {"k": "a"}, {"k": "b"}, {"k": "a"}, {"k": "b"}]
        res2 = validate_trace(self._tool_loop("t", args_list2))
        osc2 = [a for a in res2["loop_alerts"] if a["kind"] == "oscillation_loop"]
        self.assertEqual(len(osc2), 2)

    def test_consecutive_error_circuit_breaker_resets_on_ok(self):
        steps = [thought(1, "p"),
                 action(2, "e1", "rpc"), observation(3, "e1", "error"),
                 thought(4, "p2"),
                 action(5, "e2", "rpc"), observation(6, "e2", "error"),
                 thought(7, "p3"),
                 action(8, "e3", "rpc"), observation(9, "e3", "ok"),
                 thought(10, "p4"),
                 action(11, "e4", "rpc"), observation(12, "e4", "error"),
                 thought(13, "p5"),
                 action(14, "e5", "rpc"), observation(15, "e5", "error"),
                 thought(16, "p6"),
                 action(17, "e6", "rpc"), observation(18, "e6", "error"),
                 thought(19, "end"), final(20, "z")]
        res = validate_trace(steps)
        errs = [a for a in res["loop_alerts"] if a["kind"] == "consecutive_errors"]
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]["count"], 3)
        self.assertEqual(errs[0]["call_id"], "e6")
        self.assertTrue(res["circuit_broken"])


class BacktrackCompressionTest(unittest.TestCase):
    def test_single_level_backtrack_compression(self):
        steps = [
            thought(1, "plan", "cp1"),
            action(2, "c1", "search", {"q": "old"}),
            observation(3, "c1", "error", "timeout"),
            thought(4, "dead end"),
            backtrack_cp(5, "cp1"),
            thought(6, "new plan"),
            action(7, "c2", "search", {"q": "new"}),
            observation(8, "c2", output="ok"),
            thought(9, "finish"),
            final(10, "answer"),
        ]
        res = analyze_trace(steps)
        self.assertTrue(res["valid_trace"])
        stats = res["compression_stats"]
        self.assertEqual(stats["original_steps"], 10)
        self.assertEqual(stats["reverted_steps"], 3)
        self.assertEqual(stats["backtrack_markers"], 1)
        self.assertEqual(stats["effective_steps"], 6)
        self.assertEqual(stats["saved_steps"], 4)
        self.assertAlmostEqual(stats["compression_ratio"], 0.4)
        mainline = res["compressed_steps"]
        self.assertEqual([s["step_id"] for s in mainline], [1, 2, 3, 4, 5, 6])
        self.assertEqual([s["orig_step_id"] for s in mainline], [1, 6, 7, 8, 9, 10])
        self.assertTrue(all(s["type"] != "backtrack" for s in mainline))

    def test_nested_multi_level_backtrack(self):
        steps = [
            thought(1, "root", "root"),
            action(2, "c1", "t"), observation(3, "c1"),
            thought(4, "branch-a", "cp_a"),
            action(5, "c2", "t"), observation(6, "c2"),
            thought(7, "branch-b", "cp_b"),
            action(8, "c3", "t"), observation(9, "c3"),
            thought(10, "fail b"),
            backtrack_cp(11, "cp_b"),
            thought(12, "retry b"),
            action(13, "c4", "t"), observation(14, "c4"),
            thought(15, "fail a"),
            backtrack_cp(16, "root"),
            thought(17, "fresh start"),
            action(18, "c5", "t"), observation(19, "c5"),
            thought(20, "done"), final(21, "z"),
        ]
        res = analyze_trace(steps)
        self.assertTrue(res["valid_trace"], res["violations"])
        stats = res["compression_stats"]
        # First backtrack reverts steps 8,9,10 (3).  The second backtrack to
        # root then reverts every surviving step above it: 2,3,4,5,6,7,12,13,14,15.
        self.assertEqual(stats["reverted_steps"], 13)
        self.assertEqual(stats["backtrack_markers"], 2)
        self.assertEqual(stats["effective_steps"], 6)
        self.assertEqual(stats["saved_steps"], 15)
        self.assertEqual(
            [s["orig_step_id"] for s in res["compressed_steps"]],
            [1, 17, 18, 19, 20, 21],
        )
        self.assertEqual([s["step_id"] for s in res["compressed_steps"]], [1, 2, 3, 4, 5, 6])

    def test_target_step_id_backtrack(self):
        steps = [thought(1, "root"),
                 action(2, "c1", "t"), observation(3, "c1"),
                 thought(4, "wrong"),
                 backtrack_step(5, 1),
                 thought(6, "right"),
                 action(7, "c2", "t"), observation(8, "c2"),
                 thought(9, "done"), final(10, "z")]
        res = compress_trace(steps)
        self.assertTrue(res["valid_trace"])
        self.assertEqual([s["orig_step_id"] for s in res["compressed_steps"]],
                         [1, 6, 7, 8, 9, 10])
        self.assertEqual(res["compression_stats"]["reverted_steps"], 3)

    def test_invalid_trace_skips_compression(self):
        steps = [thought(1, "p"), action(2, "c1", "t")]  # unclosed + no final
        res = compress_trace(steps)
        self.assertFalse(res["valid_trace"])
        self.assertIsNone(res["compressed_steps"])
        self.assertIsNone(res["compression_stats"])

    def test_backtrack_to_reverted_anchor_is_invalid(self):
        steps = [
            thought(1, "root", "root"),
            thought(2, "cp", "cp"),
            backtrack_cp(3, "root"),
            thought(4, "after"),
            backtrack_cp(5, "cp"),
            action(6, "c1", "t"), observation(7, "c1"),
            thought(8, "x"), final(9, "z"),
        ]
        res = validate_trace(steps)
        self.assertIn("invalid_backtrack_target", codes(res))


class FixtureAndCaseRunnerTest(unittest.TestCase):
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
        self.assertTrue(report["valid"])
        results = report["results"]
        self.assertEqual(len(results), 5)

        # Op 0: backtrack + parallel actions compression.
        r0 = results[0]
        self.assertTrue(r0["valid_trace"])
        self.assertEqual(r0["tool_calls_count"], 3)
        self.assertEqual(r0["compression_stats"]["effective_steps"], 6)
        self.assertEqual(r0["compression_stats"]["reverted_steps"], 3)
        self.assertEqual(r0["compression_stats"]["backtrack_markers"], 1)
        self.assertEqual([s["orig_step_id"] for s in r0["compressed_steps"]],
                         [1, 6, 7, 8, 9, 10])

        # Op 1: key-order-insensitive repeat.
        self.assertEqual(alert_kinds(results[1]), ["repeat_loop"])
        self.assertTrue(results[1]["circuit_broken"])

        # Op 2: period-2 oscillation.
        osc = results[2]["loop_alerts"][0]
        self.assertEqual(osc["kind"], "oscillation_loop")
        self.assertEqual(osc["period"], 2)
        self.assertEqual(osc["tools"], ["fetch", "parse"])

        # Op 3: consecutive error breaker.
        err = results[3]["loop_alerts"][0]
        self.assertEqual(err["kind"], "consecutive_errors")
        self.assertEqual(err["count"], 3)

        # Op 4: state-machine violations, compression suppressed.
        r4 = results[4]
        self.assertFalse(r4["valid_trace"])
        self.assertIsNone(r4["compressed_steps"])
        self.assertIsNone(r4["compression_stats"])
        self.assertEqual(set(codes(r4)),
                         {"action_while_pending", "action_without_thought",
                          "orphan_observation", "step_after_final_answer"})

    def test_invalid_case_schema_returns_invalid_report(self):
        report = evaluate_case({"name": "bad", "operations": []})
        self.assertFalse(report["valid"])
        self.assertEqual(report["results"], [])
        self.assertIn("operations", report["error"])

        report2 = evaluate_case({"operations": [{"op": "validate", "steps": []}]})
        self.assertFalse(report2["valid"])

        report3 = evaluate_case({"operations": [{"op": "mystery", "steps": [thought(1, "x")]}]})
        self.assertFalse(report3["valid"])


if __name__ == "__main__":
    unittest.main()
