"""Read a configuration with literal values and simple variable substitutions."""
import json
import re


class SchemaError(ValueError):
    pass


class SourceError(Exception):
    pass


ATTR = re.compile(r"([\w-]+)\s*=\s*(.+)")
BLOCK = re.compile(r'([\w-]+)(?:\s+"([^"]*)")?\s*\{')
VARIABLE = re.compile(r"var\.([\w-]+)")
INTERPOLATION = re.compile(r"\$\{\s*(var\.[\w-]+)\s*\}")


def lookup(expression, variables):
    name = VARIABLE.fullmatch(expression).group(1)
    if name not in variables:
        raise SourceError("UNDEFINED_VARIABLE")
    return variables[name]


def literal(text, variables):
    if VARIABLE.fullmatch(text):
        return lookup(text, variables)
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise SourceError("SYNTAX_ERROR") from exc
    if isinstance(value, str):
        def replace(match):
            item = lookup(match.group(1), variables)
            return item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)

        return INTERPOLATION.sub(replace, value)
    return value


def body(lines, variables, nested=False):
    attributes, blocks = {}, []
    for line in lines:
        line = line.strip()
        if not line or line.startswith(("#", "//")):
            continue
        if line == "}" and nested:
            return {"attributes": attributes, "blocks": blocks}
        attr = ATTR.fullmatch(line)
        if attr:
            attributes[attr[1]] = literal(attr[2], variables)
            continue
        block = BLOCK.fullmatch(line)
        if not block:
            raise SourceError("SYNTAX_ERROR")
        labels = [] if block[2] is None else [block[2]]
        blocks.append({"type": block[1], "labels": labels, **body(lines, variables, nested=True)})
    if nested:
        raise SourceError("SYNTAX_ERROR")
    return {"attributes": attributes, "blocks": blocks}


def variables(raw, location):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise SchemaError(f"{location}.vars must be an object")
    return raw


def run_source(source, bindings):
    try:
        value = body(iter(source.splitlines()), bindings)
    except SourceError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "value": value}


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise SchemaError("input must be an object")
    name = payload.get("name")
    cases = payload.get("cases")
    if not isinstance(name, str) or not name:
        raise SchemaError("name must be a non-empty string")
    if not isinstance(cases, list) or not cases:
        raise SchemaError("cases must be a non-empty array")
    base = variables(payload.get("vars"), "input")
    results = []
    seen = set()
    for case in cases:
        if not isinstance(case, dict):
            raise SchemaError("each case must be an object")
        cid, source = case.get("id"), case.get("source")
        if not isinstance(cid, str) or not cid or not isinstance(source, str):
            raise SchemaError("each case requires an id and source")
        if cid in seen:
            raise SchemaError(f"duplicate case id: {cid}")
        seen.add(cid)
        bindings = {**base, **variables(case.get("vars"), f"case {cid}")}
        results.append({"id": cid, **run_source(source, bindings)})
    return {"name": name, "valid": True, "error": None, "results": results}
