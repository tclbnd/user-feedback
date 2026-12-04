"""Basic robots.txt group selection and URL matcher prototype."""
from urllib.parse import unquote, urlsplit
from .parser import RobotsError, parse_robots


def extract_ua_token(user_agent):
    if not isinstance(user_agent, str) or not user_agent.strip():
        raise RobotsError("user_agent must be a non-empty string")
    return user_agent.strip().lower()


def normalize_path(target):
    if not isinstance(target, str) or not target:
        raise RobotsError("target must be a non-empty string")
    if target.startswith(("http://", "https://")):
        parts = urlsplit(target)
        return unquote(parts.path or "/")
    return unquote(target)


def normalize_pattern(pattern):
    return pattern


def pattern_matches(pattern, path):
    return path.startswith(pattern)


def select_groups(parsed, user_agent):
    ua = extract_ua_token(user_agent)
    for g in parsed["groups"]:
        if ua in g["user_agents"]:
            return {"ua_token": ua, "matched_agents": [ua], "group_count": 1, "rules": list(g["rules"])}
    for g in parsed["groups"]:
        if "*" in g["user_agents"]:
            return {"ua_token": ua, "matched_agents": ["*"], "group_count": 1, "rules": list(g["rules"])}
    return {"ua_token": ua, "matched_agents": [], "group_count": 0, "rules": []}


def evaluate_url(robots_txt, user_agent, targets):
    if not isinstance(targets, list) or not targets:
        raise RobotsError("targets must be a non-empty list")
    parsed = parse_robots(robots_txt)
    sel = select_groups(parsed, user_agent)
    decisions = []
    for target in targets:
        norm = normalize_path(target)
        matched = None
        for r in sel["rules"]:
            if pattern_matches(r["pattern"], norm):
                if matched is None or len(r["pattern"]) > len(matched["pattern"]):
                    matched = r
        if matched is None:
            decisions.append({"target": target, "normalized_path": norm, "allowed": True, "matched_rule": None})
        else:
            decisions.append({
                "target": target,
                "normalized_path": norm,
                "allowed": matched["directive"] == "allow",
                "matched_rule": {"directive": matched["directive"], "pattern": matched["pattern"], "length": len(matched["pattern"])},
            })
    return {
        "ua_token": sel["ua_token"],
        "matched_agents": sel["matched_agents"],
        "group_count": sel["group_count"],
        "decisions": decisions,
    }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise RobotsError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "parse":
                out = parse_robots(op.get("robots_txt"))
            elif k == "check":
                out = evaluate_url(op.get("robots_txt"), op.get("user_agent"), op.get("targets"))
            else:
                raise RobotsError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except RobotsError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
