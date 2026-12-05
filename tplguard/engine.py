"""Prompt template renderer."""
from __future__ import annotations

import re


class TemplateError(ValueError):
    """Raised on template syntax, sandbox, or schema violation."""


def render_template(template: str, context: dict, untrusted_vars=None, escape_mode: str = "xml", max_iterations: int = 200) -> str:
    if not isinstance(template, str) or not isinstance(context, dict):
        raise TemplateError("invalid template or context")

    def repl(m):
        key = m.group(1).strip()
        if key not in context:
            raise TemplateError(f"undefined variable: {key}")
        val = context[key]
        if isinstance(val, bool):
            return "true" if val else "false"
        return "" if val is None else str(val)

    return re.sub(r"\{\{([^}]+)\}\}", repl, template)


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise TemplateError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise TemplateError("operations must be non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict) or item.get("op") != "render":
            raise TemplateError("unsupported op")
        out = render_template(
            item["template"],
            item["context"],
            item.get("untrusted_vars"),
            item.get("escape_mode", "xml"),
            item.get("max_iterations", 200),
        )
        results.append({"op": "render", "output": out})
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
