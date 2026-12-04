"""Basic line-oriented TOML document parser prototype."""
from .lexer import TomlError, parse_key_path, parse_value


def _ensure_table(root, keys):
    node = root
    for k in keys:
        if not isinstance(node.get(k), dict):
            node[k] = {}
        node = node[k]
    return node


def parse_toml(text):
    if not isinstance(text, str):
        raise TomlError("toml input must be a string")
    root = current = {}
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[[") and line.endswith("]]"):
            keys = parse_key_path(line[2:-2].strip())
            parent = _ensure_table(root, keys[:-1])
            arr = parent.get(keys[-1])
            if not isinstance(arr, list):
                arr = parent[keys[-1]] = []
            current = {}
            arr.append(current)
        elif line.startswith("[") and line.endswith("]"):
            current = _ensure_table(root, parse_key_path(line[1:-1].strip()))
        elif "=" in line:
            lhs, rhs = line.split("=", 1)
            keys = parse_key_path(lhs.strip())
            _ensure_table(current, keys[:-1])[keys[-1]] = parse_value(rhs)
        else:
            raise TomlError(f"unrecognized line: {line!r}")
    return root


def _lookup(doc, path):
    node = doc
    for seg in path:
        if isinstance(seg, str) and isinstance(node, dict) and seg in node:
            node = node[seg]
        elif isinstance(seg, int) and isinstance(node, list) and 0 <= seg < len(node):
            node = node[seg]
        else:
            return False, None
    return True, node


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise TomlError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            kind = op.get("op")
            if kind == "parse":
                try:
                    results.append({"op": "parse", "ok": True, "data": parse_toml(op["toml"])})
                except TomlError:
                    results.append({"op": "parse", "ok": False, "data": None})
            elif kind == "get":
                try:
                    found, val = _lookup(parse_toml(op["toml"]), op["path"])
                    results.append({"op": "get", "ok": True, "found": found, "value": val})
                except TomlError:
                    results.append({"op": "get", "ok": False, "found": False, "value": None})
            else:
                raise TomlError(f"unsupported op: {kind!r}")
        return {"name": name, "valid": True, "error": None, "results": results}
    except (TomlError, KeyError, TypeError) as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
