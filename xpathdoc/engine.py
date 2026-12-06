"""Small path reader for previews of structured documents."""
import re


def entry(raw, address):
    kind = raw["type"]
    result = {"type": kind, "path": address, "name": raw.get("tag", ""), "children": []}
    if kind in ("text", "comment", "processing-instruction"):
        result["value"] = raw["value"]
        return result
    if kind not in ("root", "element"):
        raise ValueError(kind)
    result["attributes"] = [
        {"type": "attribute", "name": attr["name"], "value": attr["value"],
         "path": f"{address}/@{index}", "children": []}
        for index, attr in enumerate(raw.get("attributes", []))
    ]
    for index, child in enumerate(raw.get("children", [])):
        path = f"{address.rstrip('/')}/{index}"
        result["children"].append(entry(child, path))
    return result


def text(node):
    if node["type"] in ("root", "element"):
        return "".join(text(child) for child in node["children"]
                       if child["type"] in ("text", "element"))
    return node["value"]


def children(node, step):
    if step.startswith("@"):
        pool = node.get("attributes", [])
        name = step[1:]
    else:
        pool = [child for child in node["children"] if child["type"] == "element"]
        name = step
    if name == "*":
        return pool
    return [child for child in pool if child["name"] == name]


def location(root, source):
    if source in ("/", "."):
        return [root]
    parts = source.lstrip("/").split("/")
    selected = [root]
    for part in parts:
        match = re.fullmatch(r"(@?(?:[\w.-]+|\*))(?:\[([1-9][0-9]*)\])?", part)
        if match is None:
            raise ValueError("SYNTAX_ERROR")
        step, ordinal = match.groups()
        next_nodes = []
        for node in selected:
            candidates = children(node, step)
            if ordinal is not None:
                index = int(ordinal) - 1
                candidates = candidates[index:index + 1]
            next_nodes.extend(candidates)
        selected = next_nodes
    return selected


def evaluate(root, query):
    query = query.strip()
    function = re.fullmatch(r"(count|string)\((.*)\)", query)
    if function:
        name, argument = function.groups()
        nodes = location(root, argument)
        if name == "count":
            return {"type": "number", "value": len(nodes)}
        return {"type": "string", "value": text(nodes[0]) if nodes else ""}
    if len(query) >= 2 and query[0] in ("'", '"') and query[0] == query[-1]:
        return {"type": "string", "value": query[1:-1]}
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", query):
        return {"type": "number", "value": float(query)}
    return {"type": "nodeset", "value": [node["path"] for node in location(root, query)]}


def run(fixture):
    if not isinstance(fixture, dict) or not isinstance(fixture.get("queries"), list):
        raise ValueError("INVALID_FIXTURE")
    if fixture["tree"]["type"] != "root":
        raise ValueError("INVALID_FIXTURE")
    root = entry(fixture["tree"], "/")
    results = []
    for query in fixture["queries"]:
        if not isinstance(query, str):
            raise ValueError("INVALID_FIXTURE")
        try:
            result = evaluate(root, query)
        except ValueError:
            result = {"error": "SYNTAX_ERROR"}
        results.append(result)
    return {"results": results, "error": None}
