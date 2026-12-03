"""Unit tests for agentdag: static validation, conditions, scheduling, loops,
write conflict / reducers and retries.

Run with::

    python3 -B -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agentdag import evaluate_case, eval_condition, execute_workflow, validate_graph  # noqa: E402

import dag_check  # noqa: E402


def load_fixture(name):
    return json.loads((ROOT / "fixtures" / name).read_text(encoding="utf-8"))


STRICT_CASE = load_fixture("strict_dag.json")
STRICT_REPORT = evaluate_case(STRICT_CASE)
STRICT_RESULTS = {r["id"]: r for r in STRICT_REPORT["results"]}
BASIC_CASE = load_fixture("basic_dag.json")


def workflow(**overrides):
    """Build a minimal valid workflow, applying overrides."""
    base = {"id": "w", "nodes": [{"id": "a"}], "edges": []}
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Existing smoke tests for the shipped basic fixture
# ---------------------------------------------------------------------------


class BasicAgentDagTest(unittest.TestCase):
    def test_basic_linear_and_branch(self):
        report = evaluate_case(BASIC_CASE)
        self.assertTrue(report["valid"])
        r0 = report["results"][0]
        self.assertEqual(r0["status"], "completed")
        self.assertEqual(r0["executed_order"], ["fetch", "score", "publish"])
        self.assertEqual(r0["final_state"]["published"], True)
        self.assertEqual(r0["trace"][-1]["executed"], ["publish"])

    def test_basic_parallel_fanout(self):
        report = evaluate_case(BASIC_CASE)
        self.assertTrue(report["valid"])
        r1 = report["results"][1]
        self.assertEqual(r1["status"], "completed")
        self.assertEqual(r1["executed_order"], ["start", "branch_a", "branch_b", "merge"])
        self.assertEqual(r1["final_state"]["merged"], True)
        # The two parallel branches run in ascending id order in one round.
        self.assertEqual(r1["trace"][1]["executed"], ["branch_a", "branch_b"])


# ---------------------------------------------------------------------------
# Section 2: condition evaluation
# ---------------------------------------------------------------------------


class ConditionEvalTests(unittest.TestCase):
    def test_none_condition_is_true(self):
        self.assertTrue(eval_condition(None, {}))

    def test_dotted_nested_lookup(self):
        state = {"meta": {"tier": "gold"}, "score": 70}
        cond = {"field": "meta.tier", "op": "==", "value": "gold"}
        self.assertTrue(eval_condition(cond, state))
        cond["value"] = "silver"
        self.assertFalse(eval_condition(cond, state))
        self.assertTrue(
            eval_condition({"field": "score", "op": ">=", "value": 70}, state)
        )

    def test_missing_or_non_dict_intermediate_is_absent(self):
        state = {"meta": {"tier": "gold"}, "list": [1, 2]}
        # Missing segment.
        self.assertFalse(
            eval_condition({"field": "meta.region.code", "op": "==", "value": "x"}, state)
        )
        # Final segment missing inside existing dict.
        self.assertFalse(
            eval_condition({"field": "meta.tier.deep", "op": ">", "value": 0}, state)
        )
        # An intermediate segment that is not a dict.
        self.assertFalse(
            eval_condition({"field": "list.x", "op": "exists"}, state)
        )
        self.assertFalse(
            eval_condition({"field": "meta.tier.x", "op": "in", "value": ["g"]}, state)
        )

    def test_exists_counts_falsy_present_values(self):
        for falsy in (None, 0, False, "", []):
            self.assertTrue(
                eval_condition({"field": "k", "op": "exists"}, {"k": falsy}),
                msg=f"exists default should see {falsy!r} as present",
            )
        self.assertFalse(eval_condition({"field": "missing", "op": "exists"}, {}))
        # expected=False flips the semantics.
        self.assertTrue(
            eval_condition({"field": "missing", "op": "exists", "value": False}, {})
        )
        self.assertFalse(
            eval_condition({"field": "k", "op": "exists", "value": False}, {"k": True})
        )
        self.assertFalse(
            eval_condition({"field": "k", "op": "exists", "value": False}, {"k": None})
        )

    def test_absent_field_is_false_for_all_value_ops(self):
        for op, value in (
            ("==", 1), ("!=", 1), (">", 1), (">=", 1),
            ("<", 1), ("<=", 1), ("in", [1]),
        ):
            self.assertFalse(
                eval_condition({"field": "missing", "op": op, "value": value}, {}),
                msg=op,
            )

    def test_bool_is_strictly_distinct_from_numbers(self):
        self.assertFalse(
            eval_condition({"field": "flag", "op": "==", "value": 1}, {"flag": True})
        )
        self.assertFalse(
            eval_condition({"field": "flag", "op": "==", "value": 0}, {"flag": False})
        )
        self.assertTrue(
            eval_condition({"field": "flag", "op": "==", "value": True}, {"flag": True})
        )
        self.assertTrue(
            eval_condition({"field": "flag", "op": "!=", "value": 1}, {"flag": True})
        )
        self.assertTrue(
            eval_condition({"field": "flag", "op": "!=", "value": 0}, {"flag": False})
        )
        # 'in' membership uses the same strict equality.
        self.assertFalse(
            eval_condition({"field": "flag", "op": "in", "value": [1, 2]}, {"flag": True})
        )
        self.assertTrue(
            eval_condition({"field": "flag", "op": "in", "value": [True, 2]}, {"flag": True})
        )
        # Non-bool int/float still compare equal across numeric kinds.
        self.assertTrue(
            eval_condition({"field": "n", "op": "==", "value": 1.0}, {"n": 1})
        )
        self.assertTrue(
            eval_condition({"field": "n", "op": "in", "value": [2.5, 1]}, {"n": 1})
        )

    def test_ordering_numeric_and_string(self):
        state = {"n": 7, "s": "banana"}
        self.assertTrue(eval_condition({"field": "n", "op": ">", "value": 6}, state))
        self.assertTrue(eval_condition({"field": "n", "op": ">=", "value": 7}, state))
        self.assertTrue(eval_condition({"field": "n", "op": "<", "value": 8}, state))
        self.assertTrue(eval_condition({"field": "n", "op": "<=", "value": 7}, state))
        self.assertTrue(eval_condition({"field": "s", "op": ">", "value": "apple"}, state))
        self.assertTrue(eval_condition({"field": "s", "op": "<", "value": "cherry"}, state))
        self.assertFalse(eval_condition({"field": "n", "op": "<", "value": 7}, state))

    def test_ordering_type_mismatch_returns_false(self):
        self.assertFalse(
            eval_condition({"field": "f", "op": ">", "value": 0}, {"f": True})
        )
        self.assertFalse(
            eval_condition({"field": "s", "op": ">", "value": 1}, {"s": "x"})
        )
        self.assertFalse(
            eval_condition({"field": "n", "op": ">", "value": "1"}, {"n": 1})
        )
        self.assertFalse(
            eval_condition({"field": "f", "op": ">=", "value": 1.0}, {"f": False})
        )


# ---------------------------------------------------------------------------
# Section 1: ordered static graph validation
# ---------------------------------------------------------------------------


class StaticValidationTests(unittest.TestCase):
    def test_no_entry_when_nodes_empty(self):
        self.assertEqual(
            validate_graph(workflow(nodes=[]))["error_code"], "NO_ENTRY_NODE"
        )

    def test_no_entry_when_entry_nodes_empty_list(self):
        w = workflow(nodes=[{"id": "a"}], entry_nodes=[])
        self.assertEqual(validate_graph(w)["error_code"], "NO_ENTRY_NODE")

    def test_duplicate_node(self):
        w = workflow(nodes=[{"id": "a"}, {"id": "a"}])
        check = validate_graph(w)
        self.assertEqual(check["error_code"], "DUPLICATE_NODE")
        self.assertIn("a", check["error"])

    def test_unknown_edge_node(self):
        w = workflow(
            nodes=[{"id": "a"}],
            edges=[{"from": "a", "to": "ghost"}],
        )
        self.assertEqual(validate_graph(w)["error_code"], "UNKNOWN_NODE")

    def test_unknown_entry_node(self):
        w = workflow(nodes=[{"id": "a"}], entry_nodes=["ghost"])
        self.assertEqual(validate_graph(w)["error_code"], "UNKNOWN_NODE")

    def test_duplicate_edge_tuple(self):
        w = workflow(
            nodes=[{"id": "a"}, {"id": "b"}],
            edges=[
                {"from": "a", "to": "b"},
                {"from": "a", "to": "b"},
            ],
        )
        self.assertEqual(validate_graph(w)["error_code"], "DUPLICATE_EDGE")

    def test_same_pair_forward_and_loop_are_distinct_edges(self):
        w = workflow(
            nodes=[{"id": "a"}, {"id": "b"}],
            edges=[
                {"from": "a", "to": "b"},
                {"from": "b", "to": "a", "loop": True, "max_iterations": 3},
            ],
        )
        self.assertTrue(validate_graph(w)["ok"])

    def test_invalid_loop_configs(self):
        bad_edges = [
            [{"from": "a", "to": "b", "loop": True}],  # omitted max_iterations
            [{"from": "a", "to": "b", "loop": True, "max_iterations": 0}],
            [{"from": "a", "to": "b", "loop": True, "max_iterations": -2}],
            [{"from": "a", "to": "b", "loop": True, "max_iterations": True}],
            [{"from": "a", "to": "b", "loop": True, "max_iterations": 3.0}],
            [{"from": "a", "to": "b", "loop": True, "max_iterations": "3"}],
            [{"from": "a", "to": "b", "loop": False, "max_iterations": 2}],
        ]
        for edges in bad_edges:
            w = workflow(nodes=[{"id": "a"}, {"id": "b"}], edges=edges)
            check = validate_graph(w)
            self.assertEqual(
                check["error_code"], "INVALID_LOOP_CONFIG", msg=edges
            )

    def test_loop_false_with_null_max_iterations_is_valid(self):
        w = workflow(
            nodes=[{"id": "a"}, {"id": "b"}],
            edges=[{"from": "a", "to": "b", "max_iterations": None}],
        )
        self.assertTrue(validate_graph(w)["ok"], validate_graph(w))

    def test_illegal_cycle_in_forward_graph(self):
        w = workflow(
            nodes=[{"id": "a"}, {"id": "b"}, {"id": "c"}],
            edges=[
                {"from": "a", "to": "b"},
                {"from": "b", "to": "c"},
                {"from": "c", "to": "b"},
            ],
        )
        self.assertEqual(validate_graph(w)["error_code"], "ILLEGAL_CYCLE")

    def test_forward_self_loop_is_illegal(self):
        w = workflow(nodes=[{"id": "a"}], edges=[{"from": "a", "to": "a"}])
        self.assertEqual(validate_graph(w)["error_code"], "ILLEGAL_CYCLE")

    def test_declared_loop_backedge_is_not_an_illegal_cycle(self):
        w = workflow(
            nodes=[{"id": "a"}, {"id": "b"}],
            edges=[
                {"from": "a", "to": "b"},
                {"from": "b", "to": "a", "loop": True, "max_iterations": 2},
            ],
        )
        self.assertTrue(validate_graph(w)["ok"])

    def test_validation_order_first_failure_wins(self):
        # DUPLICATE_NODE (rule 2) precedes UNKNOWN_NODE (rule 3).
        w = workflow(
            nodes=[{"id": "a"}, {"id": "a"}],
            edges=[{"from": "a", "to": "ghost"}],
        )
        self.assertEqual(validate_graph(w)["error_code"], "DUPLICATE_NODE")

        # UNKNOWN_NODE (rule 3) precedes DUPLICATE_EDGE (rule 4).
        w2 = workflow(
            nodes=[{"id": "a"}, {"id": "b"}],
            edges=[
                {"from": "a", "to": "ghost"},
                {"from": "a", "to": "b"},
                {"from": "a", "to": "b"},
            ],
        )
        self.assertEqual(validate_graph(w2)["error_code"], "UNKNOWN_NODE")

    def test_execute_workflow_reports_invalid_graph_result(self):
        r = execute_workflow(workflow(nodes=[{"id": "n1"}, {"id": "n1"}]))
        self.assertEqual(r["status"], "invalid_graph")
        self.assertEqual(r["error_code"], "DUPLICATE_NODE")
        self.assertEqual(r["executed_order"], [])
        self.assertEqual(r["trace"], [])
        self.assertEqual(r["node_attempts"], {})


# ---------------------------------------------------------------------------
# Case-level schema validation and CLI
# ---------------------------------------------------------------------------


class CaseSchemaAndCliTests(unittest.TestCase):
    def test_case_must_have_non_empty_workflows(self):
        self.assertFalse(evaluate_case({})["valid"])
        self.assertFalse(evaluate_case({"name": "x", "workflows": []})["valid"])
        self.assertFalse(evaluate_case("not-a-dict")["valid"])

    def test_bad_max_steps_rejected(self):
        for max_steps in (0, -1, 1.5, True, "10"):
            report = evaluate_case(
                {"workflows": [workflow(max_steps=max_steps)]}
            )
            self.assertFalse(report["valid"], msg=max_steps)
            self.assertEqual(report["results"], [])

    def test_bad_node_field_types_rejected(self):
        bad_workflows = [
            workflow(nodes=[{"id": "a", "join_policy": "xor"}]),
            workflow(nodes=[{"id": "a", "max_retries": -1}]),
            workflow(nodes=[{"id": "a", "max_retries": True}]),
            workflow(nodes=[{"id": "a", "reducer": {"k": "bogus"}}]),
            workflow(nodes=[{"id": "a", "attempts": []}]),
            workflow(nodes=[{"id": "a", "attempts": [{"writes": {}}]}]),
            workflow(nodes=[{"id": "", "writes": {}}]),
        ]
        for w in bad_workflows:
            report = evaluate_case({"workflows": [w]})
            self.assertFalse(report["valid"], msg=w)

    def test_bad_condition_schema_rejected(self):
        bad_conditions = [
            {"field": "", "op": "==", "value": 1},
            {"field": "f", "op": "~=", "value": 1},
            {"field": "f", "op": "in", "value": "not-a-list"},
            {"field": "f", "op": "exists", "value": "yes"},
        ]
        for cond in bad_conditions:
            w = workflow(
                nodes=[{"id": "a"}, {"id": "b"}],
                edges=[{"from": "a", "to": "b", "condition": cond}],
            )
            report = evaluate_case({"workflows": [w]})
            self.assertFalse(report["valid"], msg=cond)

    def test_duplicate_workflow_id_within_case_rejected(self):
        report = evaluate_case(
            {"workflows": [workflow(id="dup"), workflow(id="dup")]}
        )
        self.assertFalse(report["valid"])
        self.assertIn("duplicate workflow id", report["error"])

    def test_graph_invalid_workflow_keeps_case_valid(self):
        # Graph-rule violations are per-workflow results, not case schema errors.
        self.assertTrue(STRICT_REPORT["valid"])
        self.assertEqual(len(STRICT_REPORT["results"]), 11)

    def test_cli_no_arguments_exit_2(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = dag_check.main([])
        self.assertEqual(rc, 2)
        self.assertEqual(buf.getvalue(), "")

    def test_cli_strict_fixture_exit_0_and_json_array(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = dag_check.main([str(ROOT / "fixtures" / "strict_dag.json")])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["name"], "strict_dag")
        self.assertTrue(payload[0]["valid"])

    def test_cli_missing_file_exit_1(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = dag_check.main([str(ROOT / "fixtures" / "missing.json")])
        self.assertEqual(rc, 1)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload[0]["valid"])
        self.assertIn("read error", payload[0]["error"])


# ---------------------------------------------------------------------------
# Section 3: round scheduling and AND/OR skip propagation
# ---------------------------------------------------------------------------


class SkipPropagationTests(unittest.TestCase):
    def test_and_join_false_branch_cascades_skip(self):
        w = workflow(
            id="and_cascade",
            initial_state={"score": 50},
            nodes=[
                {"id": "root", "writes": {"ran_root": True}},
                {"id": "left", "writes": {"left_done": True}},
                {"id": "right", "writes": {"right_done": True}},
                {"id": "join", "join_policy": "all", "writes": {"join_done": True}},
                {"id": "down", "writes": {"down_done": True}},
            ],
            edges=[
                {"from": "root", "to": "left",
                 "condition": {"field": "score", "op": ">=", "value": 90}},
                {"from": "root", "to": "right"},
                {"from": "left", "to": "join"},
                {"from": "right", "to": "join"},
                {"from": "join", "to": "down"},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed", r["error"])
        self.assertEqual(r["executed_order"], ["root", "right"])
        # Per-round trace skip lists are sorted by ascending id.
        self.assertEqual(r["trace"][1]["executed"], ["right"])
        self.assertEqual(r["trace"][1]["skipped"], ["left"])
        self.assertEqual(r["trace"][2]["executed"], [])
        self.assertEqual(r["trace"][2]["skipped"], ["down", "join"])
        self.assertEqual(set(r["skipped_nodes"]), {"left", "join", "down"})
        # Skipped nodes never write.
        self.assertEqual(
            r["final_state"],
            {"score": 50, "ran_root": True, "right_done": True},
        )

    def test_or_join_ready_when_one_branch_active(self):
        # Mirrors the strict fixture's or_join_mixed semantics with strict
        # bool-vs-int equality making the 'flag == 1' edge inactive.
        w = workflow(
            id="or_mixed",
            initial_state={"flag": True},
            nodes=[
                {"id": "root", "writes": {"stage": 1}},
                {"id": "skip_branch", "writes": {"p": "bad"}},
                {"id": "ok_branch", "writes": {"p": "good"}},
                {"id": "join", "join_policy": "any", "writes": {"merged": True}},
                {"id": "tail", "writes": {"finished": True}},
            ],
            edges=[
                {"from": "root", "to": "skip_branch",
                 "condition": {"field": "flag", "op": "==", "value": 1}},
                {"from": "root", "to": "ok_branch",
                 "condition": {"field": "flag", "op": "exists", "value": True}},
                {"from": "skip_branch", "to": "join"},
                {"from": "ok_branch", "to": "join"},
                {"from": "join", "to": "tail"},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed")
        self.assertEqual(
            r["executed_order"],
            ["root", "ok_branch", "join", "tail"],
        )
        self.assertEqual(r["skipped_nodes"], ["skip_branch"])
        self.assertEqual(r["final_state"]["p"], "good")
        self.assertNotIn("bad", r["final_state"].values())

    def test_or_join_all_inactive_skips_whole_region(self):
        w = workflow(
            id="or_dead",
            initial_state={"score": 1},
            nodes=[
                {"id": "root", "writes": {"root_done": True}},
                {"id": "a"},
                {"id": "b"},
                {"id": "join", "join_policy": "any"},
                {"id": "tail"},
            ],
            edges=[
                {"from": "root", "to": "a",
                 "condition": {"field": "score", "op": ">", "value": 100}},
                {"from": "root", "to": "b",
                 "condition": {"field": "score", "op": ">", "value": 100}},
                {"from": "a", "to": "join"},
                {"from": "b", "to": "join"},
                {"from": "join", "to": "tail"},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed")
        self.assertEqual(r["executed_order"], ["root"])
        self.assertEqual(r["trace"][-1]["executed"], [])
        self.assertEqual(
            r["trace"][-1]["skipped"], ["a", "b", "join", "tail"]
        )
        self.assertEqual(set(r["skipped_nodes"]), {"a", "b", "join", "tail"})
        self.assertEqual(r["final_state"], {"score": 1, "root_done": True})

    def test_explicit_entry_nodes_skip_other_zero_indegree(self):
        w = workflow(
            id="entries",
            entry_nodes=["main"],
            nodes=[
                {"id": "main", "writes": {"m": 1}},
                {"id": "side", "writes": {"s": 1}},
                {"id": "after_side", "writes": {"a": 1}},
            ],
            edges=[{"from": "side", "to": "after_side"}],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed")
        self.assertEqual(r["executed_order"], ["main"])
        # Both the up-front skipped 'side' and the round-1 cascade 'after_side'
        # are reported; per-round trace order is the spec-pinned sorted order.
        self.assertEqual(set(r["skipped_nodes"]), {"side", "after_side"})
        self.assertEqual(r["final_state"], {"m": 1})
        # The cascade caused by the up-front skip is recorded in round 1.
        self.assertEqual(r["trace"][0]["executed"], ["main"])
        self.assertEqual(r["trace"][0]["skipped"], ["after_side"])

    def test_strict_fixture_and_skip_cascade(self):
        r = STRICT_RESULTS["and_skip_cascade"]
        self.assertEqual(r["status"], "completed")
        self.assertEqual(r["executed_order"], ["root", "right"])
        self.assertEqual(r["skipped_nodes"], ["left", "after_all", "join_all"])
        self.assertEqual(r["final_state"], {
            "meta": {"tier": "gold"}, "score": 70,
            "started": True, "r": 1,
        })
        self.assertEqual(
            [(t["round"], t["executed"], t["skipped"]) for t in r["trace"]],
            [
                (1, ["root"], []),
                (2, ["right"], ["left"]),
                (3, [], ["after_all", "join_all"]),
            ],
        )

    def test_strict_fixture_or_join_mixed(self):
        r = STRICT_RESULTS["or_join_mixed"]
        self.assertEqual(r["status"], "completed")
        self.assertEqual(
            r["executed_order"], ["root", "path_ok", "join_any", "final"]
        )
        self.assertEqual(r["skipped_nodes"], ["path_skip"])
        self.assertEqual(r["final_state"]["p"], "good")
        self.assertEqual(r["final_state"]["finished"], True)


# ---------------------------------------------------------------------------
# Section 5: controlled explicit loop edges
# ---------------------------------------------------------------------------


class ControlledLoopTests(unittest.TestCase):
    def test_strict_fixture_controlled_loop_completes(self):
        r = STRICT_RESULTS["controlled_loop"]
        self.assertEqual(r["status"], "completed", r["error"])
        self.assertEqual(
            r["executed_order"],
            ["init", "draft", "review", "draft", "review",
             "draft", "review", "publish"],
        )
        # Cumulative attempts count every loop re-execution.
        self.assertEqual(
            r["node_attempts"],
            {"draft": 3, "init": 1, "publish": 1, "review": 3},
        )
        self.assertEqual(r["loop_iterations"], {"review->draft": 2})
        self.assertEqual(r["final_state"]["quality"], 92)
        self.assertTrue(r["final_state"]["published"])
        triggered = [
            (t["round"], t["loop_triggered"])
            for t in r["trace"] if t["loop_triggered"]
        ]
        self.assertEqual(
            triggered, [(3, ["review->draft"]), (5, ["review->draft"])]
        )
        # The third review sees quality 92 and takes the publish edge instead.
        self.assertEqual(r["trace"][-1]["executed"], ["publish"])

    def test_strict_fixture_loop_limit_exceeded(self):
        r = STRICT_RESULTS["loop_exceeded"]
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["error_code"], "LOOP_LIMIT_EXCEEDED")
        self.assertEqual(r["loop_iterations"], {"review->draft": 2})
        self.assertEqual(len(r["trace"]), 6)
        # The exceeding round's trace entry is recorded.
        self.assertEqual(r["trace"][-1]["round"], 6)
        self.assertEqual(r["trace"][-1]["executed"], ["review"])
        self.assertEqual(r["final_state"]["quality"], 40)

    def test_loop_target_ready_even_when_external_edge_inactive(self):
        # 'work' is an explicit entry but also has an incoming edge from the
        # up-front-skipped 'setup'; loop resets must still force work ready.
        w = workflow(
            id="loop_bypass",
            entry_nodes=["work"],
            initial_state={"n": 1},
            nodes=[
                {"id": "work", "writes": {"n": 1}},
                {"id": "review", "writes": {"seen": True}},
                {"id": "setup", "writes": {"setup_done": True}},
            ],
            edges=[
                {"from": "setup", "to": "work"},
                {"from": "work", "to": "review"},
                {"from": "review", "to": "work", "loop": True,
                 "max_iterations": 2,
                 "condition": {"field": "n", "op": "<", "value": 100}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "failed", r["error"])
        self.assertEqual(r["error_code"], "LOOP_LIMIT_EXCEEDED")
        self.assertEqual(r["loop_iterations"], {"review->work": 2})
        self.assertEqual(r["node_attempts"]["work"], 3)
        self.assertEqual(r["node_attempts"]["review"], 3)
        self.assertIn("setup", r["skipped_nodes"])
        self.assertNotIn("setup_done", r["final_state"])

    def test_max_steps_budget_stops_workflow(self):
        nodes = [{"id": f"n{i}"} for i in range(5)]
        edges = [
            {"from": f"n{i}", "to": f"n{i + 1}"} for i in range(4)
        ]
        w = workflow(id="step_budget", max_steps=2, nodes=nodes, edges=edges)
        r = execute_workflow(w)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["error_code"], "MAX_STEPS_EXCEEDED")
        self.assertEqual(r["executed_order"], ["n0", "n1"])
        self.assertEqual(len(r["trace"]), 2)

    def test_loop_condition_false_does_not_trigger(self):
        w = workflow(
            id="loop_off",
            initial_state={"q": 100},
            nodes=[
                {"id": "a", "writes": {"q": 100}},
                {"id": "b", "writes": {"b": True}},
                {"id": "c", "writes": {"c": True}},
            ],
            edges=[
                {"from": "a", "to": "b"},
                {"from": "b", "to": "a", "loop": True, "max_iterations": 5,
                 "condition": {"field": "q", "op": "<", "value": 50}},
                {"from": "b", "to": "c",
                 "condition": {"field": "q", "op": ">=", "value": 50}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed", r["error"])
        self.assertEqual(r["loop_iterations"], {})
        self.assertEqual(r["executed_order"], ["a", "b", "c"])
        self.assertEqual(r["final_state"]["c"], True)


# ---------------------------------------------------------------------------
# Section 4: parallel write conflicts and reducers
# ---------------------------------------------------------------------------


class WriteConflictReducerTests(unittest.TestCase):
    def test_strict_fixture_write_conflict_rolls_round_back(self):
        r = STRICT_RESULTS["write_conflict"]
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["error_code"], "WRITE_CONFLICT")
        self.assertEqual(r["conflict_keys"], ["summary"])
        # Round 1 (root) was committed; the conflicting worker round is rolled
        # back, so neither 'from_a' nor 'from_b' appears.
        self.assertEqual(r["final_state"], {"go": True})
        self.assertEqual(r["trace"][-1]["executed"], ["root"])
        self.assertEqual(r["node_attempts"]["worker_a"], 1)
        self.assertEqual(r["node_attempts"]["worker_b"], 1)

    def test_strict_fixture_reducer_merge(self):
        r = STRICT_RESULTS["reducer_merge"]
        self.assertEqual(r["status"], "completed", r["error"])
        self.assertEqual(r["executed_order"], ["root", "w_a", "w_b"])
        self.assertEqual(
            r["final_state"], {"tokens": 15, "log": ["a", "b"], "ok": True}
        )

    def test_sum_reducer_aggregates_in_node_id_order(self):
        w = workflow(
            id="sum_ok",
            initial_state={"k": 10},
            nodes=[
                {"id": "a", "reducer": {"k": "sum"}, "writes": {"k": 5}},
                {"id": "b", "reducer": {"k": "sum"}, "writes": {"k": 2}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed", r["error"])
        self.assertEqual(r["final_state"]["k"], 17)

    def test_sum_reducer_starts_from_zero_when_absent(self):
        w = workflow(
            id="sum_absent",
            nodes=[
                {"id": "a", "reducer": {"k": "sum"}, "writes": {"k": 3}},
                {"id": "b", "reducer": {"k": "sum"}, "writes": {"k": 4}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["final_state"]["k"], 7)

    def test_sum_reducer_bool_write_is_type_error_and_rolls_back(self):
        w = workflow(
            id="sum_bool",
            initial_state={"k": 1},
            nodes=[
                {"id": "a", "reducer": {"k": "sum"}, "writes": {"k": 2}},
                {"id": "b", "reducer": {"k": "sum"}, "writes": {"k": True}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["error_code"], "REDUCER_TYPE_ERROR")
        self.assertEqual(r["final_state"], {"k": 1})

    def test_sum_reducer_string_existing_is_type_error(self):
        w = workflow(
            id="sum_existing_str",
            initial_state={"k": "oops"},
            nodes=[
                {"id": "a", "reducer": {"k": "sum"}, "writes": {"k": 1}},
                {"id": "b", "reducer": {"k": "sum"}, "writes": {"k": 2}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["error_code"], "REDUCER_TYPE_ERROR")
        self.assertEqual(r["final_state"], {"k": "oops"})

    def test_append_reducer_preserves_order(self):
        w = workflow(
            id="append_ok",
            initial_state={"log": ["x"]},
            nodes=[
                {"id": "a", "reducer": {"log": "append"}, "writes": {"log": "a"}},
                {"id": "b", "reducer": {"log": "append"}, "writes": {"log": "b"}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed", r["error"])
        self.assertEqual(r["final_state"]["log"], ["x", "a", "b"])

    def test_append_reducer_existing_non_list_type_error(self):
        w = workflow(
            id="append_bad",
            initial_state={"log": "nope"},
            nodes=[
                {"id": "a", "reducer": {"log": "append"}, "writes": {"log": "a"}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["error_code"], "REDUCER_TYPE_ERROR")
        self.assertEqual(r["final_state"], {"log": "nope"})

    def test_merge_dict_reducer_shallow_merges_in_order(self):
        w = workflow(
            id="merge_ok",
            initial_state={"d": {"x": 1}},
            nodes=[
                {"id": "a", "reducer": {"d": "merge_dict"},
                 "writes": {"d": {"a": 1, "x": 2}}},
                {"id": "b", "reducer": {"d": "merge_dict"},
                 "writes": {"d": {"b": 2}}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed", r["error"])
        self.assertEqual(r["final_state"]["d"], {"x": 2, "a": 1, "b": 2})

    def test_merge_dict_reducer_type_error(self):
        w = workflow(
            id="merge_bad",
            initial_state={"d": {}},
            nodes=[
                {"id": "a", "reducer": {"d": "merge_dict"}, "writes": {"d": []}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["error_code"], "REDUCER_TYPE_ERROR")
        self.assertEqual(r["final_state"]["d"], {})

    def test_explicit_last_wins_uses_ascending_id_order(self):
        w = workflow(
            id="last_wins",
            nodes=[
                {"id": "a", "reducer": {"k": "last_wins"}, "writes": {"k": "a"}},
                {"id": "b", "reducer": {"k": "last_wins"}, "writes": {"k": "b"}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed", r["error"])
        self.assertEqual(r["final_state"]["k"], "b")

    def test_reducer_disagreement_is_write_conflict(self):
        w = workflow(
            id="disagree",
            nodes=[
                {"id": "a", "reducer": {"k": "sum"}, "writes": {"k": 1}},
                {"id": "b", "reducer": {"k": "append"}, "writes": {"k": 2}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["error_code"], "WRITE_CONFLICT")
        self.assertEqual(r["conflict_keys"], ["k"])

    def test_conflict_keys_lists_only_disagreeing_keys(self):
        w = workflow(
            id="mixed_keys",
            nodes=[
                {"id": "a", "reducer": {"ok": "sum", "bad": "sum"},
                 "writes": {"ok": 1, "bad": 1}},
                {"id": "b", "reducer": {"ok": "sum", "bad": "append"},
                 "writes": {"ok": 2, "bad": 2}},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["error_code"], "WRITE_CONFLICT")
        self.assertEqual(r["conflict_keys"], ["bad"])
        # The entire round is rolled back.
        self.assertEqual(r["final_state"], {})

    def test_single_writer_reducer_is_honored(self):
        w = workflow(
            id="single_reducer",
            initial_state={"k": 4},
            nodes=[{"id": "a", "reducer": {"k": "sum"}, "writes": {"k": 3}}],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed")
        self.assertEqual(r["final_state"]["k"], 7)


# ---------------------------------------------------------------------------
# Section 4: retries and round rollback
# ---------------------------------------------------------------------------


class RetryTests(unittest.TestCase):
    def test_strict_fixture_retry_recovers(self):
        r = STRICT_RESULTS["retry_recover"]
        self.assertEqual(r["status"], "completed", r["error"])
        self.assertEqual(r["executed_order"], ["flaky", "next_step"])
        self.assertEqual(r["node_attempts"], {"flaky": 3, "next_step": 1})
        self.assertEqual(r["trace"][0]["retries"], {"flaky": 2})
        self.assertEqual(r["final_state"], {"recovered": True, "done": True})

    def test_retry_then_success_consumes_script_items_in_order(self):
        w = workflow(
            id="retry_ok",
            nodes=[
                {"id": "flaky", "max_retries": 3, "attempts": [
                    {"ok": False, "error": "timeout 1"},
                    {"ok": False, "error": "timeout 2"},
                    {"ok": True, "writes": {"recovered": True}},
                ]},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed")
        self.assertEqual(r["node_attempts"]["flaky"], 3)
        self.assertEqual(r["trace"][0]["retries"], {"flaky": 2})
        self.assertEqual(r["final_state"]["recovered"], True)

    def test_retry_exhausted_fails_node(self):
        w = workflow(
            id="retry_exhausted",
            nodes=[
                {"id": "flaky", "max_retries": 1, "attempts": [
                    {"ok": False, "error": "e1"},
                    {"ok": False, "error": "e2"},
                ]},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["error_code"], "NODE_FAILED")
        self.assertEqual(r["node_attempts"]["flaky"], 2)
        self.assertEqual("e2" in r["error"] or "attempt" in r["error"], True)

    def test_attempt_script_repeats_last_item_when_exhausted(self):
        w = workflow(
            id="repeat_last",
            nodes=[
                {"id": "flaky", "max_retries": 2,
                 "attempts": [{"ok": False, "error": "always"}]},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["error_code"], "NODE_FAILED")
        # 1 initial + 2 retries, every attempt replays the sole item.
        self.assertEqual(r["node_attempts"]["flaky"], 3)

    def test_failed_batch_round_commits_nothing(self):
        w = workflow(
            id="batch_rollback",
            nodes=[
                {"id": "aaa_ok", "writes": {"x": 1}},
                {"id": "zzz_bad", "max_retries": 1, "attempts": [
                    {"ok": False, "error": "boom"},
                    {"ok": False, "error": "boom"},
                ]},
            ],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["error_code"], "NODE_FAILED")
        # Earlier successful node in the same round staged a write that must
        # not be committed.
        self.assertEqual(r["final_state"], {})
        self.assertEqual(r["executed_order"], ["aaa_ok"])
        self.assertEqual(r["node_attempts"], {"aaa_ok": 1, "zzz_bad": 2})
        # The failed round is not appended to the trace.
        self.assertEqual(r["trace"], [])

    def test_failure_preserves_committed_previous_rounds(self):
        w = workflow(
            id="prior_state",
            nodes=[
                {"id": "root", "writes": {"seed": 1}},
                {"id": "bad", "attempts": [{"ok": False, "error": "nope"}]},
            ],
            edges=[{"from": "root", "to": "bad"}],
        )
        r = execute_workflow(w)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["error_code"], "NODE_FAILED")
        self.assertEqual(r["final_state"], {"seed": 1})
        self.assertEqual(len(r["trace"]), 1)
        self.assertEqual(r["trace"][0]["executed"], ["root"])
        self.assertEqual(r["node_attempts"]["bad"], 1)

    def test_input_workflow_is_not_mutated(self):
        w = workflow(
            id="immutable",
            initial_state={"nested": {"v": 1}},
            nodes=[{"id": "a", "writes": {"nested": {"v": 2}}}],
        )
        snapshot = json.dumps(w, sort_keys=True)
        r = execute_workflow(w)
        self.assertEqual(r["status"], "completed")
        self.assertEqual(json.dumps(w, sort_keys=True), snapshot)
        self.assertEqual(r["final_state"]["nested"], {"v": 2})


# ---------------------------------------------------------------------------
# Full strict fixture acceptance map (the production incident regression)
# ---------------------------------------------------------------------------


class StrictFixtureAcceptanceTests(unittest.TestCase):
    def test_case_report_shape(self):
        self.assertTrue(STRICT_REPORT["valid"])
        self.assertIsNone(STRICT_REPORT["error"])
        self.assertEqual(
            [r["id"] for r in STRICT_REPORT["results"]],
            [
                "bad_dup_node", "bad_unknown", "bad_cycle", "bad_no_entry",
                "and_skip_cascade", "or_join_mixed", "controlled_loop",
                "loop_exceeded", "write_conflict", "reducer_merge",
                "retry_recover",
            ],
        )

    def test_static_failures_caught_early_with_codes(self):
        expected = {
            "bad_dup_node": ("invalid_graph", "DUPLICATE_NODE"),
            "bad_unknown": ("invalid_graph", "UNKNOWN_NODE"),
            "bad_cycle": ("invalid_graph", "ILLEGAL_CYCLE"),
            "bad_no_entry": ("invalid_graph", "NO_ENTRY_NODE"),
        }
        for wid, (status, code) in expected.items():
            r = STRICT_RESULTS[wid]
            self.assertEqual(r["status"], status, msg=wid)
            self.assertEqual(r["error_code"], code, msg=wid)
            self.assertEqual(r["trace"], [], msg=wid)

    def test_all_output_contract_keys_present(self):
        required = {
            "id", "status", "error_code", "error", "final_state",
            "executed_order", "skipped_nodes", "node_attempts",
            "loop_iterations", "conflict_keys", "trace",
        }
        for r in STRICT_REPORT["results"]:
            self.assertTrue(required.issubset(r.keys()), msg=r["id"])
        for t in STRICT_RESULTS["reducer_merge"]["trace"]:
            self.assertEqual(
                set(t.keys()),
                {"round", "executed", "skipped", "retries", "loop_triggered"},
            )


if __name__ == "__main__":
    unittest.main()
