"""Skill routing and case evaluation prototype."""
from .manifest import RegistrySchemaError, audit_manifests


def route_request(manifests, request, allowed_capabilities=None):
    """Score skills by intent and substring keyword matching."""
    if not isinstance(request, dict) or not isinstance(request.get("text"), str):
        raise RegistrySchemaError("request must be a dict with string text")
    audit = audit_manifests(manifests, allowed_capabilities)
    text_lower = request["text"].strip().lower()
    req_intents = {i.strip().lower() for i in request.get("intents", []) if isinstance(i, str) and i.strip()}
    top_k = request.get("top_k", 3)
    min_score = request.get("min_score", 1.0)

    candidates = []
    for entry in manifests:
        sid = entry.get("skill_id")
        if sid not in audit["active_skills"]:
            continue
        skill_intents = {i.strip().lower() for i in entry.get("intents", []) if i.strip()}
        matched_intents = sorted(skill_intents & req_intents)
        matched_keywords = sorted({k.strip().lower() for k in entry.get("keywords", []) if k.strip() and k.strip().lower() in text_lower})
        priority = entry.get("priority", 0)
        base_score = 3.0 * len(matched_intents) + 2.0 * len(matched_keywords)
        priority_bonus = round(priority * 0.05, 4)
        score = round(base_score + priority_bonus, 4)
        if score < min_score:
            continue
        reasons = [f"intent:{t}" for t in matched_intents] + [f"keyword:{k}" for k in matched_keywords]
        if priority != 0:
            reasons.append(f"priority:{priority}")
        candidates.append({
            "skill_id": sid,
            "score": score,
            "base_score": base_score,
            "priority_bonus": priority_bonus,
            "priority": priority,
            "matched_intents": matched_intents,
            "matched_keywords": matched_keywords,
            "reasons": reasons,
        })

    candidates.sort(key=lambda c: -c["score"])
    return {
        "op": "route",
        "mode": "scored",
        "unresolved_command": None,
        "candidates": candidates[:top_k],
        "vetoed": [],
        "skipped_inactive": [],
    }


def evaluate_plan(manifests, requests, allowed_capabilities=None):
    """Audit manifests once and route a list of requests."""
    if not isinstance(requests, list):
        raise RegistrySchemaError("requests must be a list")
    audit = audit_manifests(manifests, allowed_capabilities)
    routes = [route_request(manifests, req, allowed_capabilities) for req in requests]
    return {"op": "plan", "audit": audit, "routes": routes}


def evaluate_case(case, default_name="case"):
    """Evaluate a complete registry case JSON object."""
    name = case["name"] if isinstance(case, dict) and isinstance(case.get("name"), str) and case["name"] else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
            raise RegistrySchemaError("case must define a non-empty operations list")
        results = []
        for item in case["operations"]:
            op = item.get("op")
            if op == "audit":
                results.append(audit_manifests(item.get("manifests"), item.get("allowed_capabilities")))
            elif op == "route":
                results.append(route_request(item.get("manifests"), item.get("request"), item.get("allowed_capabilities")))
            elif op == "plan":
                results.append(evaluate_plan(item.get("manifests"), item.get("requests"), item.get("allowed_capabilities")))
            else:
                raise RegistrySchemaError(f"unsupported op: {op}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
