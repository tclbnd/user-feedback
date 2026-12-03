"""Round-based DAG execution engine.

Implements README.md sections 3-5:

* round-based scheduling with a skip/readiness fixed point and AND/OR join
  propagation (including cascade skipping);
* per-node retries driven by the ``attempts`` script;
* staged per-round writes with parallel write-conflict detection and
  ``sum``/``append``/``merge_dict``/``last_wins`` reducers, committed
  atomically (any failure rolls the whole round back);
* controlled explicit loop edges with ``max_iterations`` caps, forward-graph
  reachability reset and per-edge iteration counters;
* the ``max_steps`` round budget.
"""

import copy

from .validator import (
    WorkflowError,
    eval_condition,
    is_real_number,
    validate_graph,
    validate_workflow_schema,
)


class _ReducerTypeError(Exception):
    """Raised when a reducer encounters a value of an incompatible type."""


# ---------------------------------------------------------------------------
# Node attempt handling
# ---------------------------------------------------------------------------


def _consume_attempt(node, attempt_index):
    """Consume one attempt of a node's script.

    Returns ``(ok, writes, error)``.  With an ``attempts`` list each call takes
    the next item, repeating the last item once the script is exhausted.
    Nodes without an ``attempts`` script have a single implicit successful
    attempt carrying their static ``writes``.
    """
    attempts = node.get("attempts")
    if attempts:
        item = attempts[min(attempt_index, len(attempts) - 1)]
        ok = bool(item.get("ok", True))
        writes = copy.deepcopy(item.get("writes", {}))
        error = item.get("error")
        return ok, writes, error
    return True, copy.deepcopy(node.get("writes", {})), None


# ---------------------------------------------------------------------------
# Result construction
# ---------------------------------------------------------------------------


def _make_result(workflow, status, error_code, error, state, executed_order,
                 skipped_nodes, node_attempts, loop_iterations, conflict_keys,
                 trace):
    return {
        "id": workflow.get("id"),
        "status": status,
        "error_code": error_code,
        "error": error,
        "final_state": copy.deepcopy(state),
        "executed_order": list(executed_order),
        "skipped_nodes": list(skipped_nodes),
        "node_attempts": dict(sorted(node_attempts.items())),
        "loop_iterations": dict(sorted(loop_iterations.items())),
        "conflict_keys": list(conflict_keys),
        "trace": copy.deepcopy(trace),
    }


# ---------------------------------------------------------------------------
# Reducer application
# ---------------------------------------------------------------------------


def _apply_writes(state, writers_by_key, nodes):
    """Apply a round's staged writes onto a deep copy of ``state``.

    ``writers_by_key`` maps a state key to ``[(node_id, value), ...]`` collected
    in ascending node-id order.  Raises :class:`_ReducerTypeError` without
    touching the original ``state`` on any type mismatch.
    """
    new_state = copy.deepcopy(state)

    for key in sorted(writers_by_key):
        writers = sorted(writers_by_key[key], key=lambda entry: entry[0])

        if len(writers) >= 2:
            # Agreement was already enforced by conflict detection; take the
            # shared reducer name from the first (smallest id) writer.
            reducer_name = (nodes[writers[0][0]].get("reducer") or {}).get(key)
        else:
            reducer_name = (nodes[writers[0][0]].get("reducer") or {}).get(key)

        if reducer_name is None or reducer_name == "last_wins":
            # Last writer in ascending node-id order wins.
            new_state[key] = copy.deepcopy(writers[-1][1])
            continue

        if reducer_name == "sum":
            if key in new_state and not is_real_number(new_state[key]):
                raise _ReducerTypeError(
                    f"reducer 'sum' for key {key!r}: existing value "
                    f"{new_state[key]!r} is not a non-bool number"
                )
            total = new_state[key] if key in new_state else 0
            for node_id, value in writers:
                if not is_real_number(value):
                    raise _ReducerTypeError(
                        f"reducer 'sum' for key {key!r}: write from node "
                        f"{node_id!r} is not a non-bool number"
                    )
                total += value
            new_state[key] = total
            continue

        if reducer_name == "append":
            if key in new_state and not isinstance(new_state[key], list):
                raise _ReducerTypeError(
                    f"reducer 'append' for key {key!r}: existing value "
                    f"{new_state[key]!r} is not a list"
                )
            base = new_state[key] if key in new_state else []
            new_state[key] = base + [copy.deepcopy(value) for _, value in writers]
            continue

        if reducer_name == "merge_dict":
            if key in new_state and not isinstance(new_state[key], dict):
                raise _ReducerTypeError(
                    f"reducer 'merge_dict' for key {key!r}: existing value "
                    f"{new_state[key]!r} is not a dict"
                )
            merged = dict(new_state[key]) if key in new_state else {}
            for node_id, value in writers:
                if not isinstance(value, dict):
                    raise _ReducerTypeError(
                        f"reducer 'merge_dict' for key {key!r}: write from node "
                        f"{node_id!r} is not a dict"
                    )
                merged.update(copy.deepcopy(value))
            new_state[key] = merged
            continue

        # Schema validation restricts reducer names; this is a defensive guard.
        raise WorkflowError(f"unknown reducer {reducer_name!r} for key {key!r}")

    return new_state


def _forward_reachable(targets, forward_edges, node_ids):
    """All nodes reachable from ``targets`` following forward edges (incl. targets)."""
    adjacency = {node_id: [] for node_id in node_ids}
    for edge in forward_edges:
        adjacency[edge["from"]].append(edge["to"])

    reachable = set(targets)
    stack = list(targets)
    while stack:
        current = stack.pop()
        for nxt in adjacency.get(current, []):
            if nxt not in reachable:
                reachable.add(nxt)
                stack.append(nxt)
    return reachable


def _edge_key(edge):
    return (edge["from"], edge["to"], bool(edge.get("loop", False)))


# ---------------------------------------------------------------------------
# Workflow execution
# ---------------------------------------------------------------------------


def execute_workflow(workflow):
    """Validate and execute one workflow, returning the output contract dict."""
    # Case schema problems are WorkflowErrors handled by evaluate_case.
    validate_workflow_schema(workflow)

    state = copy.deepcopy(workflow.get("initial_state", {}))

    check = validate_graph(workflow)
    if not check["ok"]:
        return _make_result(
            workflow, "invalid_graph", check["error_code"], check["error"],
            state, [], [], {}, {}, [], [],
        )

    nodes = {node["id"]: node for node in workflow["nodes"]}
    all_edges = workflow.get("edges", [])
    forward_edges = [edge for edge in all_edges if not edge.get("loop", False)]
    loop_edges = [edge for edge in all_edges if edge.get("loop", False)]

    incoming = {node_id: [] for node_id in nodes}
    outgoing_forward = {node_id: [] for node_id in nodes}
    outgoing_loop = {node_id: [] for node_id in nodes}
    for edge in forward_edges:
        incoming[edge["to"]].append(edge)
        outgoing_forward[edge["from"]].append(edge)
    for edge in loop_edges:
        outgoing_loop[edge["from"]].append(edge)

    # Edge lifecycle: pending -> active/inactive.  Forward edges only participate
    # in join resolution; loop edges are evaluated after their source runs.
    edge_state = {_edge_key(edge): "pending" for edge in forward_edges}

    # Node lifecycle: pending -> ready -> done | skipped; loop resets R to
    # pending and forces targets back to ready.
    node_status = {node_id: "pending" for node_id in nodes}

    entry_nodes = workflow.get("entry_nodes")
    initial_skipped = []
    if entry_nodes is not None:
        entry_set = set(entry_nodes)
        for node_id in entry_set:
            node_status[node_id] = "ready"
        # Explicit entry list: every other zero-forward-in-degree node is
        # skipped up front and its forward outgoing edges are deactivated.
        for node_id in nodes:
            if node_id not in entry_set and not incoming[node_id]:
                node_status[node_id] = "skipped"
                initial_skipped.append(node_id)
                for edge in outgoing_forward[node_id]:
                    edge_state[_edge_key(edge)] = "inactive"
    else:
        for node_id in nodes:
            if not incoming[node_id]:
                node_status[node_id] = "ready"

    max_steps = workflow.get("max_steps", 100)

    executed_order = []
    # Up-front skips (explicit entry_nodes mode) are part of the result even
    # though they are not produced by a round resolution pass.
    skipped_nodes = sorted(initial_skipped)
    node_attempts = {}
    # Cumulative position in each node's ``attempts`` script.  Every attempt
    # (initial, retry, or a re-execution after a loop reset) consumes the next
    # item; the last item is repeated once the script is exhausted.
    attempt_cursor = {}
    loop_iterations = {}
    trace = []

    # Loop targets T carried into the round about to start.
    loop_targets = []
    round_no = 0

    while True:
        round_no += 1
        if round_no > max_steps:
            return _make_result(
                workflow, "failed", "MAX_STEPS_EXCEEDED",
                f"round budget max_steps={max_steps} exceeded at round {round_no}",
                state, executed_order, skipped_nodes, node_attempts,
                loop_iterations, [], trace,
            )

        # Controlled-loop targets become directly ready, bypassing external
        # incoming-edge gating (section 5).
        for target in loop_targets:
            if target in node_status:
                node_status[target] = "ready"

        # --- Skip/readiness resolution to a fixed point --------------------
        skipped_this_round = set()
        while True:
            progressed = False
            for node_id in sorted(nodes):
                if node_status[node_id] != "pending":
                    continue

                incoming_edges = incoming[node_id]
                if not incoming_edges:
                    # Defensive: a pending node with no forward incoming edges
                    # is an entry candidate.
                    node_status[node_id] = "ready"
                    progressed = True
                    continue

                if any(
                    edge_state[_edge_key(edge)] == "pending"
                    for edge in incoming_edges
                ):
                    # Wait for predecessor edges to be resolved.
                    continue

                active_edges = [
                    edge for edge in incoming_edges
                    if edge_state[_edge_key(edge)] == "active"
                ]
                policy = nodes[node_id].get("join_policy", "all")

                if policy == "any":
                    # OR join: ready if any incoming edge is active; only skip
                    # when every incoming edge is inactive.
                    if active_edges:
                        node_status[node_id] = "ready"
                    else:
                        node_status[node_id] = "skipped"
                        skipped_this_round.add(node_id)
                        for edge in outgoing_forward[node_id]:
                            edge_state[_edge_key(edge)] = "inactive"
                else:
                    # AND join: ready only when every incoming edge is active;
                    # a single inactive edge skips the node and cascades.
                    if len(active_edges) == len(incoming_edges):
                        node_status[node_id] = "ready"
                    else:
                        node_status[node_id] = "skipped"
                        skipped_this_round.add(node_id)
                        for edge in outgoing_forward[node_id]:
                            edge_state[_edge_key(edge)] = "inactive"
                progressed = True

            if not progressed:
                break

        skipped_sorted = sorted(skipped_this_round)
        if skipped_sorted:
            skipped_nodes.extend(skipped_sorted)

        # Ready nodes are collected in ascending id order.
        batch = sorted(
            node_id for node_id, status in node_status.items() if status == "ready"
        )

        if not batch:
            if skipped_sorted:
                trace.append({
                    "round": round_no,
                    "executed": [],
                    "skipped": skipped_sorted,
                    "retries": {},
                    "loop_triggered": [],
                })
            return _make_result(
                workflow, "completed", None, None, state,
                executed_order, skipped_nodes, node_attempts,
                loop_iterations, [], trace,
            )

        # --- Execute the batch with per-node retries -----------------------
        staged_writes = []  # [(node_id, writes)] in ascending id order
        round_retries = {}

        for node_id in batch:
            node = nodes[node_id]
            max_retries = node.get("max_retries", 0)

            attempts_used = 0
            succeeded = False
            writes = {}
            for _retry_index in range(max_retries + 1):
                attempts_used += 1
                script_index = attempt_cursor.get(node_id, 0)
                ok, writes, _error = _consume_attempt(node, script_index)
                attempt_cursor[node_id] = script_index + 1
                if ok:
                    succeeded = True
                    break

            node_attempts[node_id] = node_attempts.get(node_id, 0) + attempts_used
            # Number of retry attempts beyond the initial one.
            round_retries[node_id] = attempts_used - 1

            if not succeeded:
                # No writes from this round are committed; prior rounds' state
                # is untouched because all writes are staged first.
                return _make_result(
                    workflow, "failed", "NODE_FAILED",
                    f"node {node_id!r} failed after {attempts_used} attempt(s) "
                    f"(max_retries={max_retries})",
                    state, executed_order, skipped_nodes, node_attempts,
                    loop_iterations, [], trace,
                )

            staged_writes.append((node_id, writes))
            executed_order.append(node_id)
            node_status[node_id] = "done"

        # --- Group staged writes by state key ------------------------------
        writers_by_key = {}
        for node_id, writes in staged_writes:
            for key, value in writes.items():
                writers_by_key.setdefault(key, []).append((node_id, value))

        # --- Parallel write-conflict / reducer agreement detection ----------
        conflict_keys = []
        for key, writers in writers_by_key.items():
            if len(writers) < 2:
                continue
            reducer_names = set()
            for node_id, _value in writers:
                reducer_map = nodes[node_id].get("reducer")
                reducer_names.add(
                    reducer_map.get(key) if isinstance(reducer_map, dict) else None
                )
            # Every writer must declare the exact same (non-null) reducer.
            if len(reducer_names) != 1 or None in reducer_names:
                conflict_keys.append(key)
        conflict_keys = sorted(conflict_keys)

        if conflict_keys:
            return _make_result(
                workflow, "failed", "WRITE_CONFLICT",
                "parallel nodes write the same state key without a common reducer "
                "strategy: " + ", ".join(conflict_keys),
                state, executed_order, skipped_nodes, node_attempts,
                loop_iterations, conflict_keys, trace,
            )

        # --- Atomic reducer commit on a copy of state ----------------------
        try:
            state = _apply_writes(state, writers_by_key, nodes)
        except _ReducerTypeError as exc:
            return _make_result(
                workflow, "failed", "REDUCER_TYPE_ERROR", str(exc),
                state, executed_order, skipped_nodes, node_attempts,
                loop_iterations, [], trace,
            )

        # --- Evaluate outgoing edges against the updated state --------------
        loop_triggered = []
        new_loop_targets = set()
        loop_limit_failure = None

        for node_id in batch:
            for edge in outgoing_forward[node_id]:
                edge_state[_edge_key(edge)] = (
                    "active" if eval_condition(edge.get("condition"), state)
                    else "inactive"
                )

            for edge in outgoing_loop[node_id]:
                condition_ok = eval_condition(edge.get("condition"), state)
                if not condition_ok:
                    continue
                label = f"{edge['from']}->{edge['to']}"
                count = loop_iterations.get(label, 0)
                if count + 1 > edge["max_iterations"]:
                    loop_limit_failure = (label, edge["max_iterations"])
                    break
                loop_iterations[label] = count + 1
                loop_triggered.append(label)
                new_loop_targets.add(edge["to"])

            if loop_limit_failure is not None:
                break

        trace.append({
            "round": round_no,
            "executed": batch,
            "skipped": skipped_sorted,
            "retries": dict(sorted(round_retries.items())),
            "loop_triggered": loop_triggered,
        })

        if loop_limit_failure is not None:
            label, limit = loop_limit_failure
            return _make_result(
                workflow, "failed", "LOOP_LIMIT_EXCEEDED",
                f"loop edge {label} exceeded max_iterations={limit}",
                state, executed_order, skipped_nodes, node_attempts,
                loop_iterations, [], trace,
            )

        # --- Controlled loop reset: revive the forward reachable region -----
        if new_loop_targets:
            reachable = _forward_reachable(
                new_loop_targets, forward_edges, list(nodes.keys())
            )
            for node_id in reachable:
                node_status[node_id] = "pending"
            for edge in forward_edges:
                if edge["from"] in reachable:
                    edge_state[_edge_key(edge)] = "pending"
            loop_targets = sorted(new_loop_targets)
        else:
            loop_targets = []

    # Unreachable in practice: the loop always returns.
    return _make_result(
        workflow, "completed", None, None, state,
        executed_order, skipped_nodes, node_attempts, loop_iterations, [], trace,
    )


def evaluate_case(case, default_name="case"):
    """Validate a whole case document and execute every workflow.

    Case/schema problems produce ``{"valid": False, ...}``; per-workflow
    graph problems are carried inside ``results`` as ``invalid_graph``.
    """
    if isinstance(case, dict) and isinstance(case.get("name"), str) and case["name"]:
        name = case["name"]
    else:
        name = default_name

    try:
        if not isinstance(case, dict):
            raise WorkflowError("case must be a JSON object")
        workflows = case.get("workflows")
        if not isinstance(workflows, list) or not workflows:
            raise WorkflowError("case must contain a non-empty 'workflows' list")

        results = []
        workflow_ids = set()
        for workflow in workflows:
            validate_workflow_schema(workflow)
            workflow_id = workflow["id"]
            if workflow_id in workflow_ids:
                raise WorkflowError(f"duplicate workflow id within case: {workflow_id!r}")
            workflow_ids.add(workflow_id)
            results.append(execute_workflow(workflow))

        return {"name": name, "valid": True, "error": None, "results": results}
    except WorkflowError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
