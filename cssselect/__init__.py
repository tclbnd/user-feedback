"""Selector matching and specificity for server-side document trees."""
import re

IDENT = r"-?(?:[A-Za-z_]|[^\x00-\x7f])(?:[\w-]|[^\x00-\x7f])*"
TAG, NAME = re.compile(r"\*|" + IDENT), re.compile(IDENT)
ATTR = re.compile(r"\[\s*(" + IDENT + r")\s*(?:([~|^$*]?=)\s*(\"[^\"]*\"|'[^']*'|" + IDENT + r")\s*(?:[iIsS]\s*)?)?\]")
NTH = re.compile(r"odd|even|(\d*)n(?:\+(\d+))?|(\d+)")
COMBINATOR = re.compile(r"\s*([>+~])\s*|\s+")

class SelectorError(Exception):
    pass

def fail(code):
    raise SelectorError(code)

def split_top(text):
    parts, depth, last = [], 0, 0
    for i, ch in enumerate(text):
        depth += (ch in "([") - (ch in ")]")
        if ch == "," and depth == 0:
            parts, last = parts + [text[last:i]], i + 1
    return parts + [text[last:]]

def parse_nth(arg):
    formula, _, of = arg.partition(" of ")
    m = NTH.fullmatch(formula.strip().lower()) or fail("INVALID_SELECTOR")
    a, b = (2, int(m.group(0) == "odd")) if m.group(0) in ("odd", "even") else \
        (0, int(m.group(3))) if m.group(3) else (int(m.group(1) or 1), int(m.group(2) or 0))
    return a, b, parse_list(of, compound=True) if of.strip() else None

def parse_compound(text, i=0):
    tag, parts = None, []
    m = TAG.match(text, i)
    if m:
        tag, i = m.group(0), m.end()
    while i < len(text) and text[i] in "#.[:":
        ch = text[i]
        m = (ATTR.match(text, i) if ch == "[" else NAME.match(text, i + 1)) or fail("INVALID_SELECTOR")
        name, i = m.group(0), m.end()
        if ch == "[":
            value = m.group(3)[1:-1] if m.group(3) and m.group(3)[0] in "\"'" else m.group(3)
            parts.append(("attr", m.group(1).lower(), m.group(2), value))
        elif ch != ":":
            parts.append(("id" if ch == "#" else "class", name))
        elif text[i:i + 1] == "(":
            end = next((j for j in range(i, len(text)) if text.count("(", i, j + 1) == text.count(")", i, j + 1)), None)
            end = fail("INVALID_SELECTOR") if end is None else end
            arg, i = text[i + 1:end], end + 1
            if name in ("is", "where", "not"):
                parts.append(("logic", name, parse_list(arg, compound=True)))
            elif name in ("nth-child", "nth-last-child"):
                parts.append(("nth", name == "nth-last-child") + parse_nth(arg))
            else:
                fail("INVALID_SELECTOR")
        elif name in ("first-child", "last-child", "only-child", "root"):
            parts.append(("pseudo", name))
        else:
            fail("INVALID_SELECTOR")
    if tag is None and not parts:
        fail("INVALID_SELECTOR")
    return (tag, parts), i

def parse_complex(text):
    text, steps, comb, i = text.strip(), [], None, 0
    while True:
        compound, i = parse_compound(text, i)
        steps.append((comb, compound))
        if i == len(text):
            return steps
        m = COMBINATOR.match(text, i) or fail("INVALID_SELECTOR")
        comb, i = m.group(1) or " ", m.end()

def parse_list(text, compound=False):
    if not isinstance(text, str) or not text.strip():
        fail("INVALID_SELECTOR" if isinstance(text, str) else "BAD_INPUT")
    if not compound:
        return [parse_complex(part) for part in split_top(text)]
    out = [(parse_compound(part.strip()), part.strip()) for part in split_top(text)]
    return [[(None, item)] if end == len(part) else fail("INVALID_SELECTOR") for (item, end), part in out]

def weight(steps):
    a = b = c = 0
    for _, (tag, parts) in steps:
        c += tag is not None
        for part in parts:
            for x in map(weight, part[2]) if part[0] == "logic" else [(part[0] == "id", part[0] != "id", 0)]:
                a, b, c = a + x[0], b + x[1], c + x[2]
    return a, b, c

def build(tree, nodes, parent=None):
    if not isinstance(tree, dict) or not isinstance(tree.get("tag"), str):
        fail("INVALID_DOCUMENT")
    node = {"index": len(nodes), "tag": tree["tag"], "attrs": tree.get("attrs", {}), "parent": parent, "kids": []}
    nodes.append(node)
    (parent or {"kids": []})["kids"].append(node)
    for kid in tree.get("children", []):
        build(kid, nodes, node)
    return nodes

def before(node, last=False):
    sibs = node["parent"]["kids"] if node["parent"] is not None else [node]
    sibs = sibs[::-1] if last else sibs
    return sibs[:next(i for i, s in enumerate(sibs) if s is node)]

def match_steps(steps, node):
    k = len(steps) - 1
    if not match_compound(steps[k][1], node):
        return False
    while k > 0:
        comb, k = steps[k][0], k - 1
        if comb in "> ":
            node = node["parent"]
            while comb == " " and node is not None and not match_compound(steps[k][1], node):
                node = node["parent"]
        else:
            cands = before(node)[-1:] if comb == "+" else before(node)[::-1]
            node = next((s for s in cands if match_compound(steps[k][1], s)), None)
        if node is None or not match_compound(steps[k][1], node):
            return False
    return True

def match_attr(op, want, have):
    if have is None or op is None:
        return have is not None
    return {"=": have == want, "~=": want in have.split(" "), "|=": have == want or have.startswith(want + "-"),
            "^=": have.startswith(want), "$=": have.endswith(want), "*=": want in have}[op]

def match_nth(node, last, a, b, of):
    idx = 1 + sum(1 for s in before(node, last) if of is None or any(match_steps(x, s) for x in of))
    return idx == b if a == 0 else (idx - b) % a == 0 and (idx - b) // a >= 0

def match_compound(compound, node):
    (tag, parts), attrs = compound, node["attrs"]
    if tag not in (None, "*") and node["tag"] != tag:
        return False
    for part in parts:
        if part[0] in ("id", "class"):
            ok = part[1] == attrs.get("id") if part[0] == "id" else part[1] in attrs.get("class", "").split(" ")
        elif part[0] == "attr":
            ok = match_attr(part[2], part[3], attrs.get(part[1]))
        elif part[0] == "logic":
            ok = any(match_steps(s, node) for s in part[2]) != (part[1] == "not")
        elif part[0] == "nth":
            ok = match_nth(node, *part[1:])
        else:
            first, last = (not before(node, side) for side in (False, True))
            ok = {"root": node["parent"] is None, "first-child": first, "last-child": last}.get(part[1], first and last)
        if not ok:
            return False
    return True

def specificity(text):
    return [weight(steps) for steps in parse_list(text)]

def select(text, tree):
    selectors, nodes = parse_list(text), build(tree, [])
    return [node["index"] for steps in selectors for node in nodes if match_steps(steps, node)]
