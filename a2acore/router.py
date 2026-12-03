"""Basic Agent Card routing prototype."""
from .tasks import A2AError, TaskStore


def parse_mime(text):
    base = text.split(";", 1)[0].strip().lower()
    t, s = base.split("/", 1)
    return t.strip(), s.strip()


def mime_match_score(card_mime, req_mime):
    return 2 if parse_mime(card_mime) == parse_mime(req_mime) else None


def match_agent_cards(cards, requirement):
    in_m, out_m = requirement["inputMode"], requirement["outputMode"]
    candidates, rejected = [], []
    for card in cards:
        def_in = card.get("defaultInputModes", [])
        def_out = card.get("defaultOutputModes", [])
        matched = []
        for sk in card.get("skills", []):
            if in_m in sk.get("inputModes", def_in) and out_m in sk.get("outputModes", def_out):
                matched.append(sk["id"])
        if matched:
            candidates.append({"id": card["id"], "matched_skills": sorted(matched), "mime_score": 4, "priority": card.get("priority", 0)})
        else:
            rejected.append({"id": card["id"], "reasons": ["NO_MATCHING_SKILL"]})
    rejected.sort(key=lambda r: r["id"])
    best = candidates[0] if candidates else None
    return {
        "op": "route", "ok": True, "error_code": None, "error": None,
        "selected": best["id"] if best else None,
        "matched_skills": best["matched_skills"] if best else [],
        "candidates": candidates, "rejected": rejected,
    }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
            raise A2AError("case must contain a non-empty operations list")
        store, results = TaskStore(), []
        for op in case["operations"]:
            k = op.get("op")
            if k == "create_task":
                out = store.create_task(op["taskId"], op["contextId"], op.get("metadata"))
            elif k == "transition":
                out = store.transition(op["taskId"], op["state"], op.get("message"))
            elif k == "artifact_chunk":
                out = store.artifact_chunk(op["taskId"], op["artifactId"], op["parts"], op.get("append", False), op.get("lastChunk", False), op.get("name"))
            elif k == "get_task":
                out = store.get_task(op["taskId"])
            elif k == "get_context":
                out = store.get_context(op["contextId"])
            elif k == "route":
                out = match_agent_cards(op["cards"], op["requirement"])
            else:
                raise A2AError(f"unsupported op: {k!r}")
            results.append(out)
        return {"name": name, "valid": True, "error": None, "results": results}
    except A2AError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
