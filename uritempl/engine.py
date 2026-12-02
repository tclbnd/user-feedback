"""Level 1 simple URI template prototype."""
import re
from urllib.parse import quote


class TemplateError(ValueError):
    """Raised on template syntax or expansion errors."""


_SIMPLE_EXPR = re.compile(r"\{([^{}]+)\}")


class UriTemplate:
    """Minimal Level 1 URI template prototype."""

    def __init__(self, template):
        if not isinstance(template, str):
            raise TemplateError("template must be a string")
        self.template = template
        self.expressions = []
        self.variables = []
        seen = set()
        for match in _SIMPLE_EXPR.finditer(template):
            name = match.group(1)
            self.expressions.append({
                "operator": "",
                "varspecs": [{"name": name, "prefix": None, "explode": False}],
            })
            if name not in seen:
                seen.add(name)
                self.variables.append(name)
        self.level = 1

    def inspect(self):
        return {
            "level": self.level,
            "variables": list(self.variables),
            "expressions": [
                {
                    "operator": expr["operator"],
                    "varspecs": [dict(spec) for spec in expr["varspecs"]],
                }
                for expr in self.expressions
            ],
        }

    def expand(self, variables=None):
        mapping = variables or {}

        def _replace(match):
            name = match.group(1)
            val = mapping.get(name)
            if val is None:
                return ""
            return quote(str(val), safe="-._~")

        return _SIMPLE_EXPR.sub(_replace, self.template)


def expand(template, variables=None):
    return UriTemplate(template).expand(variables)


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict):
            raise TemplateError("case must be a JSON object")
        base_vars = case.get("variables", {})
        if not isinstance(base_vars, dict):
            raise TemplateError("variables must be an object")
        operations = case.get("operations", [])
        if not isinstance(operations, list):
            raise TemplateError("operations must be a list")
        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise TemplateError("operation must be an object")
            kind = op.get("op")
            if kind == "expand":
                tmpl = UriTemplate(op.get("template"))
                merged = dict(base_vars)
                if "variables" in op:
                    if not isinstance(op["variables"], dict):
                        raise TemplateError("operation variables must be an object")
                    merged.update(op["variables"])
                results.append({
                    "op": "expand",
                    "uri": tmpl.expand(merged),
                    "level": tmpl.level,
                    "variables": list(tmpl.variables),
                })
            elif kind == "inspect":
                tmpl = UriTemplate(op.get("template"))
                info = tmpl.inspect()
                results.append({"op": "inspect", **info})
            elif kind == "expand_batch":
                tmpl = UriTemplate(op.get("template"))
                items = op.get("items")
                if not isinstance(items, list):
                    raise TemplateError("items must be a list")
                uris = []
                for item in items:
                    if not isinstance(item, dict):
                        raise TemplateError("batch item must be an object")
                    merged = dict(base_vars)
                    merged.update(item)
                    uris.append(tmpl.expand(merged))
                results.append({
                    "op": "expand_batch",
                    "uris": uris,
                    "level": tmpl.level,
                    "variables": list(tmpl.variables),
                })
            else:
                raise TemplateError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except TemplateError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
