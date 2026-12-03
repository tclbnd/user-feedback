"""Deterministic multi-signal routing and case evaluation."""
import math
import re

from .manifest import (
    RegistrySchemaError,
    SKILL_ID_RE,
    audit_manifests,
)

SLASH_LEAD_RE = re.compile(r"^/([a-z][a-z0-9_-]{0,63})(?:\s|$)")
ASCII_TERM_RE = re.compile(r"^[a-z0-9 _-]+$")
WHITESPACE_RE = re.compile(r"\s+")


def _validate_request(request):
    if not isinstance(request, dict) or not isinstance(request.get("text"), str):
        raise RegistrySchemaError("request must be a dict with string text")
    top_k = request.get("top_k", 3)
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise RegistrySchemaError("top_k must be an integer >= 1")
    min_score = request.get("min_score", 1.0)
    if isinstance(min_score, bool) or not isinstance(min_score, (int, float)):
        raise RegistrySchemaError("min_score must be a finite number")
    if not math.isfinite(min_score):
        raise RegistrySchemaError("min_score must be a finite number")
    intents = request.get("intents")
    if intents is not None and not isinstance(intents, list):
        raise RegistrySchemaError("request intents must be a list")
    return top_k, float(min_score)


def _term_matches(term, lower_text):
    """Match a normalized keyword term against the normalized request text."""
    if not term:
        return False
    if ASCII_TERM_RE.match(term):
        collapsed = WHITESPACE_RE.sub(" ", term).strip()
        boundary = r"(?<![a-z0-9_-])" + re.escape(collapsed) + r"(?![a-z0-9_-])"
        return re.search(boundary, lower_text) is not None
    return term in lower_text


def _normalize_terms(raw):
    terms = set()
    for item in raw or []:
        if isinstance(item, str):
            term = item.strip().lower()
            if term:
                terms.add(term)
    return terms


def _skill_view(manifests, active_skills):
    views = {}
    for entry in manifests:
        sid = entry.get("skill_id")
        if not isinstance(sid, str) or sid not in active_skills or sid in views:
            continue
        views[sid] = {
            "skill_id": sid,
            "intents": _normalize_terms(entry.get("intents")),
            "keywords": _normalize_terms(entry.get("keywords")),
            "negative_keywords": _normalize_terms(entry.get("negative_keywords")),
            "slash_aliases": {
                alias for alias in entry.get("slash_aliases", [])
                if isinstance(alias, str)
            },
            "priority": entry.get("priority", 0),
        }
    return views


def route_request(manifests, request, allowed_capabilities=None):
    """Route a single request against freshly audited manifests."""
    top_k, min_score = _validate_request(request)
    audit = audit_manifests(manifests, allowed_capabilities)
    return _route_with_audit(audit, manifests, request, top_k, min_score)


def _route_with_audit(audit, manifests, request, top_k, min_score):
    active_skills = audit["active_skills"]
    skill_views = _skill_view(manifests, set(active_skills))
    skipped_inactive = sorted(
        sid for sid, state in audit["skill_states"].items() if state != "active"
    )

    trimmed = request["text"].strip()
    lower = trimmed.lower()
    req_intents = _normalize_terms(request.get("intents"))

    # Priority 1 — explicit slash command, exact short-circuit -------------
    slash_match = SLASH_LEAD_RE.match(lower)
    if slash_match:
        command = slash_match.group(1)
        for sid in active_skills:
            view = skill_views[sid]
            if sid == command or command in view["slash_aliases"]:
                return {
                    "op": "route",
                    "mode": "slash_command",
                    "unresolved_command": None,
                    "candidates": [{
                        "skill_id": sid,
                        "score": 1000.0,
                        "base_score": 1000.0,
                        "priority_bonus": 0.0,
                        "priority": view["priority"],
                        "matched_intents": [],
                        "matched_keywords": [],
                        "reasons": ["slash:/" + command],
                    }],
                    "vetoed": [],
                    "skipped_inactive": skipped_inactive,
                }
        return {
            "op": "route",
            "mode": "slash_unresolved",
            "unresolved_command": command,
            "candidates": [],
            "vetoed": [],
            "skipped_inactive": skipped_inactive,
        }

    # Priority 2 — negative keyword veto -----------------------------------
    vetoed = []
    vetoed_ids = set()
    for sid in active_skills:
        view = skill_views[sid]
        matched_neg = sorted(
            term for term in view["negative_keywords"] if _term_matches(term, lower)
        )
        if matched_neg:
            vetoed_ids.add(sid)
            vetoed.append({
                "skill_id": sid,
                "matched_negative_keywords": matched_neg,
            })
    vetoed.sort(key=lambda item: item["skill_id"])

    # Priority 3 — multi-signal weighted scoring ---------------------------
    candidates = []
    for sid in active_skills:
        if sid in vetoed_ids:
            continue
        view = skill_views[sid]
        matched_intents = sorted(view["intents"] & req_intents)
        matched_keywords = sorted(
            term for term in view["keywords"] if _term_matches(term, lower)
        )
        base_score = 3.0 * len(matched_intents) + 2.0 * len(matched_keywords)
        if base_score == 0.0:
            continue
        priority_bonus = round(view["priority"] * 0.05, 4)
        score = round(base_score + priority_bonus, 4)
        if score < min_score:
            continue
        reasons = ["intent:" + tag for tag in matched_intents]
        reasons += ["keyword:" + kw for kw in matched_keywords]
        if view["priority"] != 0:
            reasons.append("priority:" + str(view["priority"]))
        candidates.append({
            "skill_id": sid,
            "score": score,
            "base_score": base_score,
            "priority_bonus": priority_bonus,
            "priority": view["priority"],
            "matched_intents": matched_intents,
            "matched_keywords": matched_keywords,
            "reasons": reasons,
        })

    candidates.sort(key=lambda candidate: (
        -candidate["score"],
        -len(candidate["matched_intents"]),
        -len(candidate["matched_keywords"]),
        -candidate["priority"],
        candidate["skill_id"],
    ))
    return {
        "op": "route",
        "mode": "scored",
        "unresolved_command": None,
        "candidates": candidates[:top_k],
        "vetoed": vetoed,
        "skipped_inactive": skipped_inactive,
    }


def evaluate_plan(manifests, requests, allowed_capabilities=None):
    """Audit manifests once and route every request against the active set."""
    if not isinstance(requests, list):
        raise RegistrySchemaError("requests must be a list")
    audit = audit_manifests(manifests, allowed_capabilities)
    routes = []
    for request in requests:
        top_k, min_score = _validate_request(request)
        routes.append(_route_with_audit(audit, manifests, request, top_k, min_score))
    return {"op": "plan", "audit": audit, "routes": routes}


def evaluate_case(case, default_name="case"):
    """Evaluate a complete registry case JSON object."""
    name = (
        case["name"]
        if isinstance(case, dict)
        and isinstance(case.get("name"), str) and case["name"]
        else default_name
    )
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) \
                or not case["operations"]:
            raise RegistrySchemaError("case must define a non-empty operations list")
        results = []
        for item in case["operations"]:
            if not isinstance(item, dict):
                raise RegistrySchemaError("operation must be a dict")
            op = item.get("op")
            if op == "audit":
                results.append(audit_manifests(
                    item.get("manifests"), item.get("allowed_capabilities")
                ))
            elif op == "route":
                results.append(route_request(
                    item.get("manifests"), item.get("request"),
                    item.get("allowed_capabilities"),
                ))
            elif op == "plan":
                results.append(evaluate_plan(
                    item.get("manifests"), item.get("requests"),
                    item.get("allowed_capabilities"),
                ))
            else:
                raise RegistrySchemaError("unsupported op: " + str(op))
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
