"""RAG metadata filter evaluator and pushdown planner."""
from __future__ import annotations

import re


class FilterSchemaError(ValueError):
    """Raised when filter AST, capabilities, or document schema is invalid."""


def evaluate_filter(expr: dict, meta: dict) -> str:
    op = expr["op"]
    if op == "and":
        return "TRUE" if all(evaluate_filter(a, meta) == "TRUE" for a in expr["args"]) else "FALSE"
    if op == "or":
        return "TRUE" if any(evaluate_filter(a, meta) == "TRUE" for a in expr["args"]) else "FALSE"
    if op == "not":
        return "FALSE" if evaluate_filter(expr["arg"], meta) == "TRUE" else "TRUE"
    f = expr["field"]
    if op == "exists":
        return "TRUE" if f in meta and meta[f] is not None else "FALSE"
    if f not in meta or meta[f] is None:
        return "FALSE"
    v = meta[f]
    if op == "eq":
        return "TRUE" if v == expr["value"] else "FALSE"
    if op == "ne":
        return "TRUE" if v != expr["value"] else "FALSE"
    if op == "gt":
        return "TRUE" if v > expr["value"] else "FALSE"
    if op == "gte":
        return "TRUE" if v >= expr["value"] else "FALSE"
    if op == "lt":
        return "TRUE" if v < expr["value"] else "FALSE"
    if op == "lte":
        return "TRUE" if v <= expr["value"] else "FALSE"
    if op == "in":
        return "TRUE" if v in expr["values"] else "FALSE"
    if op == "regex":
        return "TRUE" if isinstance(v, str) and re.search(expr["pattern"], v) else "FALSE"
    if op == "contains":
        return "TRUE" if isinstance(v, list) and expr["value"] in v else "FALSE"
    raise FilterSchemaError(f"unsupported op: {op}")


def plan_filter(expr: dict, capabilities: dict) -> dict:
    indexed = set(capabilities.get("indexed_fields", []))
    supported = set(capabilities.get("supported_ops", ["eq", "ne", "gt", "gte", "lt", "lte", "in", "exists"]))
    items = expr["args"] if expr.get("op") == "and" else [expr]
    push, res = [], []
    for it in items:
        if it.get("op") == "or":
            for sub in it["args"]:
                if sub.get("op") in supported and sub.get("field") in indexed:
                    push.append(sub)
                else:
                    res.append(sub)
        elif it.get("op") in supported and it.get("field") in indexed:
            push.append(it)
        else:
            res.append(it)
    return {
        "short_circuit_empty": False,
        "pushdown": None if not push else (push[0] if len(push) == 1 else {"op": "and", "args": push}),
        "residual": None if not res else (res[0] if len(res) == 1 else {"op": "and", "args": res}),
    }


def execute_filter(expr: dict, capabilities: dict, documents: list[dict]) -> dict:
    plan = plan_filter(expr, capabilities)
    cands = [d for d in documents if plan["pushdown"] is None or evaluate_filter(plan["pushdown"], d["meta"]) == "TRUE"]
    matched = [d for d in cands if plan["residual"] is None or evaluate_filter(plan["residual"], d["meta"]) == "TRUE"]
    return {
        "plan": plan,
        "candidate_ids": [d["id"] for d in cands],
        "matched_ids": [d["id"] for d in matched],
    }


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise FilterSchemaError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise FilterSchemaError("operations must be non-empty list")
    results = []
    for item in ops:
        op = item.get("op")
        if op == "eval":
            results.append({"op": "eval", "result": evaluate_filter(item["filter"], item["meta"])})
        elif op == "plan":
            results.append({"op": "plan", "plan": plan_filter(item["filter"], item["capabilities"])})
        elif op == "execute":
            results.append({"op": "execute", **execute_filter(item["filter"], item["capabilities"], item["documents"])})
        else:
            raise FilterSchemaError(f"unsupported op: {op}")
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
