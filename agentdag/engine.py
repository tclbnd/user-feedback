"""Basic DAG workflow execution engine prototype."""
import copy
from .validator import WorkflowError, eval_condition, validate_graph


def _run_node(node):
    if "attempts" in node and node["attempts"]:
        item = node["attempts"][0]
        return bool(item.get("ok", True)), copy.deepcopy(item.get("writes", {}))
    return True, copy.deepcopy(node.get("writes", {}))


def _res(wf_id, status, code, err, state, order, attempts, trace):
    return {
        "id": wf_id, "status": status, "error_code": code, "error": err,
        "final_state": state, "executed_order": order, "skipped_nodes": [],
        "node_attempts": dict(sorted(attempts.items())), "loop_iterations": {},
        "conflict_keys": [], "trace": trace,
    }


def execute_workflow(workflow):
    state = copy.deepcopy(workflow.get("initial_state", {}))
    check = validate_graph(workflow)
    if not check["ok"]:
        return _res(workflow["id"], "invalid_graph", check["error_code"], check["error"], state, [], {}, [])

    nodes = {n["id"]: n for n in workflow.get("nodes", [])}
    edges = [e for e in workflow.get("edges", []) if not e.get("loop", False)]
    incoming = {nid: [] for nid in nodes}
    outgoing = {nid: [] for nid in nodes}
    for e in edges:
        incoming[e["to"]].append(e)
        outgoing[e["from"]].append(e)

    edge_active, ready = {}, sorted(nid for nid in nodes if not incoming[nid])
    executed_order, node_attempts, trace, done, round_no = [], {}, [], set(), 0

    while ready:
        round_no += 1
        batch, ready, retries = sorted(ready), [], {}
        for nid in batch:
            ok, writes = _run_node(nodes[nid])
            node_attempts[nid] = node_attempts.get(nid, 0) + 1
            retries[nid] = 0
            if not ok:
                return _res(workflow["id"], "failed", "NODE_FAILED", f"node {nid} failed", state, executed_order, node_attempts, trace)
            state.update(writes)
            executed_order.append(nid)
            done.add(nid)
        trace.append({"round": round_no, "executed": batch, "skipped": [], "retries": dict(sorted(retries.items())), "loop_triggered": []})
        for nid in batch:
            for e in outgoing[nid]:
                edge_active[(e["from"], e["to"])] = eval_condition(e.get("condition"), state)
        for nid in sorted(nodes):
            if nid not in done and incoming[nid] and any(edge_active.get((e["from"], e["to"])) is True for e in incoming[nid]):
                ready.append(nid)

    return _res(workflow["id"], "completed", None, None, state, executed_order, node_attempts, trace)


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("workflows"), list) or not case["workflows"]:
            raise WorkflowError("case must contain a non-empty workflows list")
        return {"name": name, "valid": True, "error": None, "results": [execute_workflow(wf) for wf in case["workflows"]]}
    except WorkflowError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
