"""Basic graph validation and condition evaluation prototype."""


class WorkflowError(ValueError):
    """Raised on malformed workflow case schemas."""


def validate_graph(workflow):
    nodes = workflow.get("nodes", [])
    edges = workflow.get("edges", [])
    node_ids = {n["id"] for n in nodes}
    for edge in edges:
        if edge["from"] not in node_ids or edge["to"] not in node_ids:
            return {"ok": False, "error_code": "UNKNOWN_NODE", "error": "edge references unknown node"}
    return {"ok": True, "error_code": None, "error": None}


def eval_condition(condition, state):
    if condition is None:
        return True
    field = condition.get("field")
    op = condition.get("op")
    value = condition.get("value")
    if field not in state:
        return False
    actual = state[field]
    if op == "==":
        return actual == value
    if op == ">":
        return actual > value
    if op == "<":
        return actual < value
    return False
