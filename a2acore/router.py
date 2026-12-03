"""Agent Card capability discovery and deterministic routing.

Implements the third core protocol block from the repository README:

* strict Agent Card / requirement schema validation;
* MIME normalization with exact / ``type/*`` / ``*/*`` intersection and
  specificity scoring;
* per-skill MIME + tag matching with card-level mode fallback;
* the ordered rejection pipeline (streaming -> push -> client auth ->
  server auth -> no matching skill), collecting every applicable reason
  in the canonical order;
* multi-level deterministic ranking of eligible cards and id-sorted
  rejection output.
"""
from .tasks import (
    A2AError,
    TaskStore,
    best_mime_specificity,
    mime_match_score,  # re-exported for the package public API
    parse_mime,        # re-exported for the package public API
)

__all__ = [
    "parse_mime",
    "mime_match_score",
    "match_agent_cards",
    "evaluate_case",
]

REASON_STREAMING = "CAPABILITY_STREAMING"
REASON_PUSH = "CAPABILITY_PUSH"
REASON_CLIENT_AUTH = "MISSING_CLIENT_AUTH"
REASON_SERVER_AUTH = "MISSING_SERVER_AUTH"
REASON_NO_SKILL = "NO_MATCHING_SKILL"


# ---------------------------------------------------------------------------
# Schema validation helpers
# ---------------------------------------------------------------------------

def _string_list(value, label):
    """Validate an optional list of non-empty strings (None -> [])."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise A2AError(f"{label} must be a list of strings")
    result = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item:
            raise A2AError(f"{label}[{index}] must be a non-empty string")
        result.append(item)
    return result


def _mime_mode_list(value, label):
    """Validate a list of MIME strings and return parsed tuples."""
    return [parse_mime(mime) for mime in _string_list(value, label)]


def _strict_bool(mapping, key, label, default=False):
    if key not in mapping or mapping[key] is None:
        return default
    value = mapping[key]
    if not isinstance(value, bool):
        raise A2AError(f"{label} must be a boolean")
    return value


def _parse_card(card, index):
    if not isinstance(card, dict):
        raise A2AError(f"cards[{index}] must be an Agent Card object")

    card_id = card.get("id")
    if not isinstance(card_id, str) or not card_id:
        raise A2AError(f"cards[{index}].id must be a unique non-empty string")

    name = card.get("name")
    if not isinstance(name, str) or not name:
        raise A2AError(f"card {card_id!r}.name must be a non-empty string")

    url = card.get("url")
    if not isinstance(url, str) or not url:
        raise A2AError(f"card {card_id!r}.url must be a non-empty string")

    # priority is a strict int (bool is a int subclass and is rejected).
    priority = card.get("priority", 0)
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise A2AError(f"card {card_id!r}.priority must be a strict integer")

    capabilities = card.get("capabilities", {})
    if capabilities is None:
        capabilities = {}
    if not isinstance(capabilities, dict):
        raise A2AError(f"card {card_id!r}.capabilities must be an object")
    streaming_cap = _strict_bool(
        capabilities, "streaming", f"card {card_id!r}.capabilities.streaming")
    push_cap = _strict_bool(
        capabilities, "pushNotifications",
        f"card {card_id!r}.capabilities.pushNotifications")

    default_inputs = _mime_mode_list(
        card.get("defaultInputModes", []),
        f"card {card_id!r}.defaultInputModes")
    default_outputs = _mime_mode_list(
        card.get("defaultOutputModes", []),
        f"card {card_id!r}.defaultOutputModes")

    auth_schemes = [
        scheme.lower()
        for scheme in _string_list(card.get("authSchemes", []),
                                   f"card {card_id!r}.authSchemes")
    ]
    required_auth = [
        scheme.lower()
        for scheme in _string_list(card.get("requiredAuth", []),
                                   f"card {card_id!r}.requiredAuth")
    ]

    raw_skills = card.get("skills", [])
    if not isinstance(raw_skills, list):
        raise A2AError(f"card {card_id!r}.skills must be a list")

    skills = []
    seen_skill_ids = set()
    for skill_index, skill in enumerate(raw_skills):
        if not isinstance(skill, dict):
            raise A2AError(f"card {card_id!r}.skills[{skill_index}] must be an object")
        skill_id = skill.get("id")
        if not isinstance(skill_id, str) or not skill_id:
            raise A2AError(
                f"card {card_id!r}.skills[{skill_index}].id must be a non-empty string")
        if skill_id in seen_skill_ids:
            raise A2AError(
                f"duplicate skill id {skill_id!r} within card {card_id!r}")
        seen_skill_ids.add(skill_id)

        tags = [tag.lower() for tag in _string_list(
            skill.get("tags", []), f"card {card_id!r}.skill {skill_id!r}.tags")]

        # Skill-local mode lists override card defaults only when provided.
        if "inputModes" in skill and skill["inputModes"] is not None:
            skill_inputs = _mime_mode_list(
                skill["inputModes"],
                f"card {card_id!r}.skill {skill_id!r}.inputModes")
        else:
            skill_inputs = default_inputs
        if "outputModes" in skill and skill["outputModes"] is not None:
            skill_outputs = _mime_mode_list(
                skill["outputModes"],
                f"card {card_id!r}.skill {skill_id!r}.outputModes")
        else:
            skill_outputs = default_outputs

        skills.append({
            "id": skill_id,
            "tags": tags,
            "inputs": skill_inputs,
            "outputs": skill_outputs,
        })

    return {
        "id": card_id,
        "priority": priority,
        "streaming": streaming_cap,
        "push": push_cap,
        "auth_schemes": auth_schemes,
        "required_auth": required_auth,
        "skills": skills,
    }


def _parse_requirement(requirement):
    if not isinstance(requirement, dict):
        raise A2AError("route.requirement must be an object")

    input_raw = requirement.get("inputMode")
    output_raw = requirement.get("outputMode")
    if not isinstance(input_raw, str) or not input_raw:
        raise A2AError("requirement.inputMode is required and must be a MIME string")
    if not isinstance(output_raw, str) or not output_raw:
        raise A2AError("requirement.outputMode is required and must be a MIME string")
    input_mode = parse_mime(input_raw)
    output_mode = parse_mime(output_raw)

    required_tags = [
        tag.lower()
        for tag in _string_list(requirement.get("requiredTags", []),
                                "requirement.requiredTags")
    ]
    want_streaming = _strict_bool(
        requirement, "streaming", "requirement.streaming", default=False)
    want_push = _strict_bool(
        requirement, "pushNotifications",
        "requirement.pushNotifications", default=False)

    client_auth = {
        scheme.lower()
        for scheme in _string_list(
            requirement.get("clientAuthSchemes", []),
            "requirement.clientAuthSchemes")
    }
    required_server_auth = [
        scheme.lower()
        for scheme in _string_list(
            requirement.get("requiredAuthSchemes", []),
            "requirement.requiredAuthSchemes")
    ]
    return {
        "input": input_mode,
        "output": output_mode,
        "tags": required_tags,
        "streaming": want_streaming,
        "push": want_push,
        "client_auth": client_auth,
        "required_server_auth": required_server_auth,
    }


# ---------------------------------------------------------------------------
# Matching and ranking
# ---------------------------------------------------------------------------

def _match_skills(card, requirement):
    """Return ``(matched_ids_sorted, best_skill_mime_score)``."""
    matched = []
    best_mime_score = 0
    for skill in card["skills"]:
        in_score = best_mime_specificity(skill["inputs"], requirement["input"])
        out_score = best_mime_specificity(skill["outputs"], requirement["output"])
        if in_score is None or out_score is None:
            continue
        if not all(tag in skill["tags"] for tag in requirement["tags"]):
            continue
        matched.append(skill["id"])
        best_mime_score = max(best_mime_score, in_score + out_score)
    return sorted(matched), best_mime_score


def match_agent_cards(cards, requirement):
    """Discover and route Agent Cards for a capability requirement.

    Returns the route result envelope::

        {"op": "route", "ok": True, ..., "selected": <id|None>,
         "matched_skills": [...], "candidates": [...], "rejected": [...]}

    Eligible cards are ranked by matched-skill count desc, best skill MIME
    score desc, priority desc and id asc.  Rejected cards carry the ordered
    list of rejection reason codes and are sorted by id.
    """
    if not isinstance(cards, list):
        raise A2AError("route.cards must be a list of Agent Cards")
    req = _parse_requirement(requirement)

    parsed_cards = []
    seen_ids = set()
    for index, raw_card in enumerate(cards):
        card = _parse_card(raw_card, index)
        if card["id"] in seen_ids:
            raise A2AError(f"duplicate Agent Card id {card['id']!r}")
        seen_ids.add(card["id"])
        parsed_cards.append(card)

    candidates = []
    rejected = []

    for card in parsed_cards:
        reasons = []

        # 1. Streaming capability gate (identity check against True).
        if req["streaming"] and card["streaming"] is not True:
            reasons.append(REASON_STREAMING)

        # 2. Push-notifications capability gate.
        if req["push"] and card["push"] is not True:
            reasons.append(REASON_PUSH)

        # 3. Card-required client auth schemes must be offered by client.
        if any(scheme not in req["client_auth"] for scheme in card["required_auth"]):
            reasons.append(REASON_CLIENT_AUTH)

        # 4. Client-required server auth schemes must be advertised by card.
        card_auth = set(card["auth_schemes"])
        if any(scheme not in card_auth for scheme in req["required_server_auth"]):
            reasons.append(REASON_SERVER_AUTH)

        matched_skills, mime_score = _match_skills(card, req)

        # 5. At least one skill must satisfy MIME intersections + tags.
        if not matched_skills:
            reasons.append(REASON_NO_SKILL)

        if reasons:
            rejected.append({"id": card["id"], "reasons": reasons})
        else:
            candidates.append({
                "id": card["id"],
                "matched_skills": matched_skills,
                "mime_score": mime_score,
                "priority": card["priority"],
            })

    # Multi-level deterministic ranking.
    candidates.sort(key=lambda c: (
        -len(c["matched_skills"]),
        -c["mime_score"],
        -c["priority"],
        c["id"],
    ))
    rejected.sort(key=lambda r: r["id"])

    best = candidates[0] if candidates else None
    return {
        "op": "route",
        "ok": True,
        "error_code": None,
        "error": None,
        "selected": best["id"] if best is not None else None,
        "matched_skills": best["matched_skills"] if best is not None else [],
        "candidates": candidates,
        "rejected": rejected,
    }


# ---------------------------------------------------------------------------
# Case execution
# ---------------------------------------------------------------------------

def evaluate_case(case, default_name="case"):
    """Execute a JSON case against a fresh :class:`TaskStore`.

    Schema violations raise :class:`A2AError` internally and are turned
    into a ``valid: False`` report; per-operation protocol failures are
    ordinary ``ok: False`` result envelopes and execution continues with
    the remaining operations.
    """
    name = default_name
    try:
        if not isinstance(case, dict):
            raise A2AError("case must be a JSON object")

        raw_name = case.get("name")
        if raw_name is not None:
            if not isinstance(raw_name, str) or not raw_name:
                raise A2AError("case.name must be a non-empty string")
            name = raw_name

        operations = case.get("operations")
        if not isinstance(operations, list) or not operations:
            raise A2AError("case must contain a non-empty 'operations' list")

        store = TaskStore()
        results = []
        for operation in operations:
            if not isinstance(operation, dict):
                raise A2AError("each operation must be a JSON object")
            op = operation.get("op")

            if op == "create_task":
                out = store.create_task(
                    operation.get("taskId"),
                    operation.get("contextId"),
                    operation.get("metadata"),
                )
            elif op == "transition":
                out = store.transition(
                    operation.get("taskId"),
                    operation.get("state"),
                    operation.get("message"),
                )
            elif op == "artifact_chunk":
                out = store.artifact_chunk(
                    operation.get("taskId"),
                    operation.get("artifactId"),
                    operation.get("parts"),
                    operation.get("append", False),
                    operation.get("lastChunk", False),
                    operation.get("name"),
                )
            elif op == "get_task":
                out = store.get_task(operation.get("taskId"))
            elif op == "get_context":
                out = store.get_context(operation.get("contextId"))
            elif op == "route":
                out = match_agent_cards(
                    operation.get("cards"), operation.get("requirement"))
            else:
                raise A2AError(f"unsupported op: {op!r}")

            results.append(out)

        return {"name": name, "valid": True, "error": None, "results": results}
    except A2AError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
