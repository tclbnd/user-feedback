"""Match simple selectors in a small extraction fixture."""
import re

WORD = r"[A-Za-z_][\w-]*"
SIMPLE = re.compile(rf"([#.])({WORD})|\[({WORD})(?:=(\"[^\"]*\"|{WORD}))?\]")


def compounds(query):
    result = []
    weight = [0, 0, 0]
    for part in query.split():
        tests = []
        start = 0
        tag = re.match(rf"\*|{WORD}", part)
        if tag:
            start = tag.end()
            if tag[0] != "*":
                weight[2] += 1
                tests.append(("tag", tag[0], None))
        while start < len(part):
            match = SIMPLE.match(part, start)
            if match is None:
                raise ValueError("UNSUPPORTED")
            marker, name, attr, value = match.groups()
            if marker == "#":
                tests.append(("id", name, None))
                weight[0] += 1
            elif marker == ".":
                tests.append(("class", name, None))
                weight[1] += 1
            else:
                tests.append(("attr", attr, value.strip('"') if value is not None else None))
                weight[1] += 1
            start = match.end()
        result.append(tests)
    if not result:
        raise ValueError("SYNTAX")
    return result, weight


def flatten(raw, parent=None):
    node = dict(raw, parent=parent)
    yield node
    for child in raw.get("children", []):
        if isinstance(child, dict) and "tag" in child:
            yield from flatten(child, node)


def accepts(node, tests):
    for kind, name, value in tests:
        if kind == "tag" and node["tag"] != name:
            return False
        if kind == "id" and node["id"] != name:
            return False
        if kind == "class" and name not in node.get("classes", []):
            return False
        if kind == "attr":
            actual = node.get("attributes", {}).get(name)
            if actual is None or (value is not None and actual != value):
                return False
    return True


def matches(node, parts):
    if not accepts(node, parts[-1]):
        return False
    for tests in reversed(parts[:-1]):
        node = node["parent"]
        while node is not None and not accepts(node, tests):
            node = node["parent"]
        if node is None:
            return False
    return True


def evaluate(fixture):
    nodes = list(flatten(fixture["dom"]))
    queries = fixture["selectors"]
    if not isinstance(queries, list) or not all(isinstance(q, str) for q in queries):
        raise ValueError
    results = []
    for query in queries:
        try:
            parts, weight = compounds(query)
        except ValueError as exc:
            results.append({"selector": query, "error": str(exc)})
            continue
        results.append({"selector": query, "ids": [n["id"] for n in nodes if matches(n, parts)],
                        "specificity": weight})
    return {"results": results}
