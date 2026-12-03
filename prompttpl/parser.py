"""Simple tag scanner and dependency collector prototype."""
import re

TAG_RE = re.compile(r"\{\{([^{}]+)\}\}")


class TemplateError(ValueError):
    """Raised on invalid template inputs."""


def parse_template(content):
    if not isinstance(content, str):
        raise TemplateError("template content must be a string")
    return [{"type": "raw", "value": content, "tags": [m.group(1).strip() for m in TAG_RE.finditer(content)]}]


def analyze_dependencies(parsed_messages, schema=None):
    schema = schema or {}
    all_vars, by_role, info = set(), [], {}
    for idx, msg in enumerate(parsed_messages):
        mvars = set()
        for raw_tag in msg["ast"][0]["tags"]:
            if raw_tag.startswith(("#", "/")) or raw_tag == "else":
                continue
            head = raw_tag.split("|", 1)[0].strip().split(".", 1)[0]
            if not head or head.startswith("@") or head == "this":
                continue
            all_vars.add(head)
            mvars.add(head)
            rec = info.setdefault(head, {"roles": set(), "used_in_conditions": False, "used_in_loops": False,
                                         "interpolated": True, "untrusted": bool(schema.get(head, {}).get("untrusted", False))})
            rec["roles"].add(msg["role"])
        by_role.append({"index": idx, "role": msg["role"], "vars": sorted(mvars)})
    by_var = {v: {**r, "roles": sorted(r["roles"])} for v, r in sorted(info.items())}
    return {"all_vars": sorted(all_vars), "by_role": by_role, "by_var": by_var}
