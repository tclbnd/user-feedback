"""Basic flat YAML line parser prototype."""
from .scalars import YamlSchemaError, YamlParseError, parse_plain_scalar


def parse_yaml_stream(yaml_text, max_expanded_nodes=1000):
    if not isinstance(yaml_text, str):
        raise YamlSchemaError("yaml must be a string")
    doc = {}
    for line in yaml_text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s in ("---", "..."):
            continue
        if ":" in s:
            k, v = s.split(":", 1)
            doc[k.strip()] = parse_plain_scalar(v)
    return {"ok": True, "error_code": None, "error": None, "documents": [doc] if doc else []}


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) and case.get("name") else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise YamlSchemaError("case must be an object with operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise YamlSchemaError("operation must be an object")
            if op.get("op") != "parse_stream":
                raise YamlSchemaError(f"unsupported op: {op.get('op')!r}")
            res = parse_yaml_stream(op.get("yaml"), op.get("max_expanded_nodes", 1000))
            results.append({"op": "parse_stream", **res})
        return {"name": name, "valid": True, "error": None, "results": results}
    except YamlSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
