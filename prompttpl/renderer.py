"""Simple prompt renderer prototype."""
import hashlib
import json
import re

from .parser import TAG_RE, TemplateError, analyze_dependencies, parse_template

IF_RE = re.compile(r"\{\{\s*#if\s+([A-Za-z0-9_.]+)\s*\}\}(.*?)\{\{\s*/if\s*\}\}", re.DOTALL)
EACH_RE = re.compile(r"\{\{\s*#each\s+([A-Za-z0-9_.]+)\s*\}\}(.*?)\{\{\s*/each\s*\}\}", re.DOTALL)
TYPE_MAP = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def validate_variables(schema, variables, strict_vars=False):
    resolved = dict(variables)
    for k, spec in schema.items():
        if k not in resolved and "default" in spec:
            resolved[k] = spec["default"]
    missing = [k for k in sorted(schema) if schema[k].get("required") and k not in resolved]
    if missing:
        return None, "MISSING_REQUIRED", f"missing required: {', '.join(missing)}"
    for k, spec in schema.items():
        t = spec.get("type", "any")
        if k in resolved and resolved[k] is not None and t in TYPE_MAP and not isinstance(resolved[k], TYPE_MAP[t]):
            return None, "TYPE_MISMATCH", f"{k} must be {t}"
    return resolved, None, None


def sanitize_untrusted(text, delimiter="user_input"):
    return f"<{delimiter}>{text}</{delimiter}>", 0


def _lookup(path, data):
    cur = data
    for seg in path.split("."):
        cur = cur[seg] if isinstance(cur, dict) and seg in cur else None
    return cur


def _render_text(content, variables):
    text = IF_RE.sub(lambda m: m.group(2) if _lookup(m.group(1), variables) else "", content)
    text = EACH_RE.sub(lambda m: "".join(m.group(2).replace("{{this}}", str(x)) for x in (_lookup(m.group(1), variables) or [])), text)
    for _ in range(3):
        if "{{" not in text:
            break
        def repl(m):
            parts = m.group(1).split("|")
            cur = "" if (v := _lookup(parts[0].strip(), variables)) is None else str(v)
            for raw in parts[1:]:
                f = raw.strip()
                if f == "trim": cur = cur.strip()
                elif f == "upper": cur = cur.upper()
                elif f == "lower": cur = cur.lower()
                elif f.startswith("default(") and f.endswith(")") and not cur: cur = f[8:-1].strip().strip('"')
                elif f.startswith("truncate(") and f.endswith(")"): cur = cur[:int(f[9:-1].strip())]
            return cur
        nxt = TAG_RE.sub(repl, text)
        if nxt == text:
            break
        text = nxt
    return text


def _build_audit(schema, deps, provided):
    decl, ref = sorted(schema), deps["all_vars"]
    miss = sorted(k for k in decl if schema[k].get("required") and k not in provided and "default" not in schema[k])
    return {
        "declared_vars": decl, "referenced_vars": ref, "missing_required": miss,
        "undeclared_referenced": sorted(v for v in ref if v not in schema),
        "undeclared_provided": sorted(v for v in provided if v not in schema),
        "unused_declared": sorted(v for v in decl if v not in ref),
        "untrusted_vars": sorted(v for v, r in deps["by_var"].items() if r["untrusted"]), "escape_count": 0,
    }


def inspect_template(template, variables=None):
    schema = template.get("schema", {})
    parsed = [{"role": m["role"], "ast": parse_template(m["content"])} for m in template["messages"]]
    deps = analyze_dependencies(parsed, schema)
    return {"ok": True, "error_code": None, "error": None, "dependencies": deps, "audit": _build_audit(schema, deps, variables or {})}


def render_messages(template, variables):
    schema = template.get("schema", {})
    parsed = [{"role": m["role"], "ast": parse_template(m["content"])} for m in template["messages"]]
    deps = analyze_dependencies(parsed, schema)
    audit = _build_audit(schema, deps, variables)
    resolved, err_code, err_msg = validate_variables(schema, variables, template.get("strict_vars", False))
    if err_code:
        return {"ok": False, "error_code": err_code, "error": err_msg, "messages": [], "dependencies": deps, "audit": audit, "fingerprint": None}
    rendered = [{"role": m["role"], "content": _render_text(m["content"], resolved)} for m in template["messages"]]
    fp = hashlib.sha256(json.dumps({"messages": rendered}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return {"ok": True, "error_code": None, "error": None, "messages": rendered, "dependencies": deps, "audit": audit, "fingerprint": fp}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list) or not case["operations"]:
            raise TemplateError("case requires non-empty operations")
        results = []
        for op in case["operations"]:
            k = op.get("op")
            if k == "render": out = render_messages(op.get("template"), op.get("variables"))
            elif k == "inspect": out = inspect_template(op.get("template"), op.get("variables"))
            else: raise TemplateError(f"unsupported op: {k!r}")
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except TemplateError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
