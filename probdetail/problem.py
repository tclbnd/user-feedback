"""Basic Problem Details prototype."""
from http import HTTPStatus
from .uri_pointer import resolve_uri_reference, validate_json_pointer

STANDARD_MEMBERS = ("type", "title", "status", "detail", "instance")


class ProblemError(ValueError):
    """Raised when a Problem Details case or document is invalid."""


def http_status_phrase(status):
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return f"HTTP {status}"


def select_locale(accept_language, locales, default_locale):
    if not accept_language:
        return default_locale
    first = accept_language.split(",")[0].split(";")[0].strip().lower()
    return next((t for t in locales if t.lower() == first), default_locale)


def render_template(template, params=None):
    return template.format(**(params or {}))


def build_problem_headers(extra_headers=None, *, content_language=None, vary=None):
    out = {k: (", ".join(v) if isinstance(v, list) else str(v)) for k, v in (extra_headers or {}).items()}
    out.setdefault("Content-Type", "application/problem+json")
    if content_language:
        out["Content-Language"] = content_language
    if vary:
        out["Vary"] = ", ".join(vary)
    return dict(sorted(out.items()))


def validate_problem(problem, base_uri=None, extra_headers=None):
    if not isinstance(problem, dict):
        raise ProblemError("problem must be an object")
    doc = dict(problem)
    doc["type"] = resolve_uri_reference(doc.get("type", "about:blank"), base_uri)
    if "instance" in doc:
        doc["instance"] = resolve_uri_reference(doc["instance"], base_uri)
    if doc["type"] == "about:blank" and "title" not in doc and isinstance(doc.get("status"), int):
        doc["title"] = http_status_phrase(doc["status"])
    for item in (doc.get("errors") if isinstance(doc.get("errors"), list) else []):
        if isinstance(item, dict) and "pointer" in item:
            validate_json_pointer(item["pointer"])
    return {"problem": doc, "headers": build_problem_headers(extra_headers)}


def render_problem(spec, catalog=None, base_uri=None):
    t = resolve_uri_reference(spec.get("type", "about:blank"), base_uri)
    entry = (catalog or {}).get(t)
    if entry is None:
        raise ProblemError(f"unknown type: {t}")
    lang = select_locale(spec.get("accept_language"), entry["locales"], entry["default_locale"])
    loc, params = entry["locales"][lang], spec.get("params") or {}
    doc = {"type": t, "title": render_template(loc["title"], params)}
    status = spec.get("status", entry.get("default_status"))
    if status is not None:
        doc["status"] = status
    if "detail" in loc:
        doc["detail"] = render_template(loc["detail"], params)
    if "instance" in spec:
        doc["instance"] = resolve_uri_reference(spec["instance"], base_uri)
    if spec.get("extensions"):
        doc.update(spec["extensions"])
    return {"resolved_language": lang, "problem": doc, "headers": build_problem_headers(spec.get("extra_headers"), content_language=lang, vary=["Accept-Language"])}


def merge_problems(spec, base_uri=None):
    probs = spec.get("problems") or []
    if not probs:
        raise ProblemError("problems list required")
    merged = []
    for p in probs:
        vp = validate_problem(p, base_uri)["problem"]
        merged.extend(vp.get("errors", [{"pointer": "", "detail": vp.get("detail") or vp.get("title") or vp["type"], "type": vp["type"]}]))
    doc = {
        "type": resolve_uri_reference(spec.get("summary_type", "urn:problem:batch"), base_uri),
        "title": spec.get("summary_title", "Multiple Problems Occurred"),
        "status": spec.get("summary_status", 400),
        "detail": f"{len(merged)} error(s) across {len(probs)} problem(s)",
        "problem_count": len(probs),
        "errors": merged,
    }
    return {"problem": doc, "headers": build_problem_headers(spec.get("extra_headers"))}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise ProblemError("case must be an object with an operations list")
        base_uri, catalog, results = case.get("base_uri"), case.get("catalog"), []
        for op in case["operations"]:
            k, ob = op.get("op"), op.get("base_uri", base_uri)
            if k == "validate":
                out = validate_problem(op.get("problem"), ob, op.get("extra_headers"))
            elif k == "render":
                out = render_problem(op, op.get("catalog", catalog), ob)
            elif k == "merge":
                out = merge_problems(op, ob)
            else:
                raise ProblemError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
