"""Static graph validation, case schema validation and condition evaluation.

The rules implemented here are the normative contract described in README.md
(sections "CLI & Input JSON" and "Specification Rules" 1-2).
"""


class WorkflowError(ValueError):
    """Raised on malformed workflow case schemas."""


ALLOWED_OPS = ("==", "!=", ">", ">=", "<", "<=", "in", "exists")
ALLOWED_JOIN_POLICIES = ("all", "any")
ALLOWED_REDUCERS = ("sum", "append", "merge_dict", "last_wins")


def is_real_int(value):
    """True for genuine integers; ``bool`` is deliberately excluded."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_real_number(value):
    """True for non-bool int/float values."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_workflow_schema(workflow):
    """Validate the structural schema of one workflow.

    Schema violations are case-level errors and raise :class:`WorkflowError`
    (the CLI reports ``valid: false``).  Graph-semantic violations such as
    duplicate node ids or cycles are reported by :func:`validate_graph` as
    ``invalid_graph`` results instead.
    """
    if not isinstance(workflow, dict):
        raise WorkflowError("workflow must be a JSON object")

    wf_id = workflow.get("id")
    if not isinstance(wf_id, str) or not wf_id:
        raise WorkflowError("workflow 'id' must be a non-empty string")

    if "initial_state" in workflow and not isinstance(workflow["initial_state"], dict):
        raise WorkflowError(f"workflow {wf_id!r}: 'initial_state' must be an object")

    if "max_steps" in workflow:
        max_steps = workflow["max_steps"]
        if not is_real_int(max_steps) or max_steps < 1:
            raise WorkflowError(
                f"workflow {wf_id!r}: 'max_steps' must be a positive integer (not bool)"
            )

    if "entry_nodes" in workflow:
        entry_nodes = workflow["entry_nodes"]
        if not isinstance(entry_nodes, list) or not all(
            isinstance(item, str) and item for item in entry_nodes
        ):
            raise WorkflowError(
                f"workflow {wf_id!r}: 'entry_nodes' must be a list of non-empty strings"
            )

    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        raise WorkflowError(f"workflow {wf_id!r}: 'nodes' must be a list")

    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise WorkflowError(f"workflow {wf_id!r}: nodes[{index}] must be an object")
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id:
            raise WorkflowError(
                f"workflow {wf_id!r}: nodes[{index}] 'id' must be a non-empty string"
            )

        policy = node.get("join_policy", "all")
        if policy not in ALLOWED_JOIN_POLICIES:
            raise WorkflowError(
                f"workflow {wf_id!r}: node {node_id!r} 'join_policy' must be "
                f"one of {ALLOWED_JOIN_POLICIES}"
            )

        if "max_retries" in node:
            max_retries = node["max_retries"]
            if not is_real_int(max_retries) or max_retries < 0:
                raise WorkflowError(
                    f"workflow {wf_id!r}: node {node_id!r} 'max_retries' must be a "
                    "non-negative integer (not bool)"
                )

        if "reducer" in node:
            reducer = node["reducer"]
            if not isinstance(reducer, dict) or not all(
                isinstance(key, str) and name in ALLOWED_REDUCERS
                for key, name in reducer.items()
            ):
                raise WorkflowError(
                    f"workflow {wf_id!r}: node {node_id!r} 'reducer' must map state "
                    f"keys to one of {ALLOWED_REDUCERS}"
                )

        if "writes" in node and not isinstance(node["writes"], dict):
            raise WorkflowError(
                f"workflow {wf_id!r}: node {node_id!r} 'writes' must be an object"
            )

        if "attempts" in node:
            attempts = node["attempts"]
            if not isinstance(attempts, list) or not attempts:
                raise WorkflowError(
                    f"workflow {wf_id!r}: node {node_id!r} 'attempts' must be a "
                    "non-empty list"
                )
            for attempt_index, attempt in enumerate(attempts):
                if not isinstance(attempt, dict):
                    raise WorkflowError(
                        f"workflow {wf_id!r}: node {node_id!r} attempts[{attempt_index}] "
                        "must be an object"
                    )
                if not isinstance(attempt.get("ok"), bool):
                    raise WorkflowError(
                        f"workflow {wf_id!r}: node {node_id!r} attempts[{attempt_index}] "
                        "requires boolean 'ok'"
                    )
                if "writes" in attempt and not isinstance(attempt["writes"], dict):
                    raise WorkflowError(
                        f"workflow {wf_id!r}: node {node_id!r} attempts[{attempt_index}] "
                        "'writes' must be an object"
                    )
                if "error" in attempt and not isinstance(attempt["error"], str):
                    raise WorkflowError(
                        f"workflow {wf_id!r}: node {node_id!r} attempts[{attempt_index}] "
                        "'error' must be a string"
                    )

    edges = workflow.get("edges", [])
    if not isinstance(edges, list):
        raise WorkflowError(f"workflow {wf_id!r}: 'edges' must be a list")

    for index, edge in enumerate(edges):
        if not isinstance(edge, dict):
            raise WorkflowError(f"workflow {wf_id!r}: edges[{index}] must be an object")
        source = edge.get("from")
        target = edge.get("to")
        if not isinstance(source, str) or not source:
            raise WorkflowError(
                f"workflow {wf_id!r}: edges[{index}] 'from' must be a non-empty string"
            )
        if not isinstance(target, str) or not target:
            raise WorkflowError(
                f"workflow {wf_id!r}: edges[{index}] 'to' must be a non-empty string"
            )

        if "loop" in edge and not isinstance(edge["loop"], bool):
            raise WorkflowError(
                f"workflow {wf_id!r}: edge {source!r}->{target!r} 'loop' must be a bool"
            )

        condition = edge.get("condition")
        if condition is not None:
            if not isinstance(condition, dict):
                raise WorkflowError(
                    f"workflow {wf_id!r}: edge {source!r}->{target!r} condition must be "
                    "an object or null"
                )
            field = condition.get("field")
            op = condition.get("op")
            if not isinstance(field, str) or not field:
                raise WorkflowError(
                    f"workflow {wf_id!r}: edge {source!r}->{target!r} condition "
                    "'field' must be a non-empty string"
                )
            if op not in ALLOWED_OPS:
                raise WorkflowError(
                    f"workflow {wf_id!r}: edge {source!r}->{target!r} condition op "
                    f"{op!r} is unsupported; expected one of {ALLOWED_OPS}"
                )
            if op == "in" and not isinstance(condition.get("value"), list):
                raise WorkflowError(
                    f"workflow {wf_id!r}: edge {source!r}->{target!r} 'in' condition "
                    "requires a list 'value'"
                )
            if op == "exists" and "value" in condition and not isinstance(
                condition["value"], bool
            ):
                raise WorkflowError(
                    f"workflow {wf_id!r}: edge {source!r}->{target!r} 'exists' condition "
                    "'value' must be a boolean"
                )

    return True


def _invalid(error_code, message):
    return {"ok": False, "error_code": error_code, "error": message}


def validate_graph(workflow):
    """Run the ordered static graph checks from README section 1.

    Returns ``{"ok": True, ...}`` or ``{"ok": False, "error_code": ...,
    "error": ...}``.  Checks run in the normative order; the first failure
    wins.
    """
    if not isinstance(workflow, dict):
        return _invalid("UNKNOWN_NODE", "workflow must be an object")

    nodes = workflow.get("nodes", [])
    edges = workflow.get("edges", [])
    entry_nodes = workflow.get("entry_nodes")

    # 1. NO_ENTRY_NODE -----------------------------------------------------
    if not isinstance(nodes, list) or len(nodes) == 0 or entry_nodes == []:
        return _invalid(
            "NO_ENTRY_NODE",
            "workflow has no entry node: 'nodes' is empty or 'entry_nodes' is []",
        )

    # 2. DUPLICATE_NODE -----------------------------------------------------
    node_ids = []
    seen_node_ids = set()
    for node in nodes:
        node_id = node.get("id") if isinstance(node, dict) else None
        if node_id in seen_node_ids:
            return _invalid("DUPLICATE_NODE", f"duplicate node id: {node_id!r}")
        seen_node_ids.add(node_id)
        node_ids.append(node_id)

    # 3. UNKNOWN_NODE -------------------------------------------------------
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        source = edge.get("from")
        target = edge.get("to")
        if source not in seen_node_ids or target not in seen_node_ids:
            return _invalid(
                "UNKNOWN_NODE",
                f"edge references unknown node: {source!r} -> {target!r}",
            )

    if isinstance(entry_nodes, list):
        for entry in entry_nodes:
            if entry not in seen_node_ids:
                return _invalid(
                    "UNKNOWN_NODE", f"entry_nodes references unknown node: {entry!r}"
                )

    # 4. DUPLICATE_EDGE -----------------------------------------------------
    seen_edge_keys = set()
    for edge in edges:
        key = (edge.get("from"), edge.get("to"), bool(edge.get("loop", False)))
        if key in seen_edge_keys:
            return _invalid(
                "DUPLICATE_EDGE",
                f"duplicate edge (from, to, loop): {edge.get('from')!r} -> "
                f"{edge.get('to')!r} (loop={key[2]})",
            )
        seen_edge_keys.add(key)

    # 5. INVALID_LOOP_CONFIG ------------------------------------------------
    for edge in edges:
        is_loop = bool(edge.get("loop", False))
        has_max_iterations = "max_iterations" in edge
        max_iterations = edge.get("max_iterations")
        label = f"{edge.get('from')!r}->{edge.get('to')!r}"
        if is_loop:
            if (
                not has_max_iterations
                or not is_real_int(max_iterations)
                or max_iterations < 1
            ):
                return _invalid(
                    "INVALID_LOOP_CONFIG",
                    f"loop edge {label} requires 'max_iterations' to be an integer "
                    ">= 1 (bool is not accepted)",
                )
        elif has_max_iterations and max_iterations is not None:
            return _invalid(
                "INVALID_LOOP_CONFIG",
                f"non-loop edge {label} must not set a non-null 'max_iterations'",
            )

    # 6. ILLEGAL_CYCLE on the forward graph (loop: false edges) ------------
    adjacency = {node_id: [] for node_id in node_ids}
    indegree = {node_id: 0 for node_id in node_ids}
    for edge in edges:
        if bool(edge.get("loop", False)):
            continue
        source = edge.get("from")
        target = edge.get("to")
        adjacency[source].append(target)
        indegree[target] += 1

    # Kahn's algorithm; deterministic seed order, stack for the rest.
    queue = sorted(node_id for node_id in node_ids if indegree[node_id] == 0)
    visited = 0
    while queue:
        current = queue.pop()
        visited += 1
        for target in adjacency[current]:
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)

    if visited != len(node_ids):
        return _invalid(
            "ILLEGAL_CYCLE",
            "cycle detected in the forward (non-loop) graph; declare back edges as "
            "loop edges with 'max_iterations'",
        )

    return {"ok": True, "error_code": None, "error": None}


# ---------------------------------------------------------------------------
# Condition evaluation (README section 2)
# ---------------------------------------------------------------------------


def _lookup_field(state, field):
    """Dotted lookup into nested dicts.

    Returns ``(present, value)``.  A segment that is missing or whose current
    container is not a dict makes the whole field absent.  Key presence is
    used (so ``null``/``0``/``false`` values still count as present).
    """
    current = state
    for segment in field.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        else:
            return False, None
    return True, current


def _strict_equal(left, right):
    """Equality with the bool-vs-number strictness rule."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    return left == right


def _orderable(left, right):
    """Ordering is only defined for two non-bool numbers or two strings."""
    if isinstance(left, bool) or isinstance(right, bool):
        return False
    if is_real_number(left) and is_real_number(right):
        return True
    if isinstance(left, str) and isinstance(right, str):
        return True
    return False


def eval_condition(condition, state):
    """Evaluate one edge condition against ``state``.

    ``condition is None`` (an unconditional edge) always yields ``True``.
    """
    if condition is None:
        return True
    if not isinstance(condition, dict):
        raise WorkflowError("condition must be an object or null")

    field = condition.get("field")
    op = condition.get("op")
    if not isinstance(field, str) or not field:
        raise WorkflowError("condition 'field' must be a non-empty string")
    if op not in ALLOWED_OPS:
        raise WorkflowError(f"unsupported condition op: {op!r}")

    present, actual = _lookup_field(state if isinstance(state, dict) else {}, field)
    expected = condition.get("value")

    if op == "exists":
        expected_present = expected if isinstance(expected, bool) else True
        return present == expected_present

    # All value-comparing operators treat an absent field as False, including
    # '!=' (per the normative spec).
    if not present:
        return False

    if op == "==":
        return _strict_equal(actual, expected)
    if op == "!=":
        return not _strict_equal(actual, expected)
    if op == "in":
        return any(_strict_equal(actual, item) for item in expected)

    # Ordering operators.
    if not _orderable(actual, expected):
        return False
    if op == ">":
        return actual > expected
    if op == ">=":
        return actual >= expected
    if op == "<":
        return actual < expected
    return actual <= expected
