"""Basic JSONPath parser prototype."""
import re


class JSONPathError(ValueError):
    """Raised when a JSONPath expression or case is invalid."""


_TOKEN_RE = re.compile(r"\.\.([A-Za-z_]\w*)|\.([A-Za-z_]\w*|\*)|\[([^\]]+)\]")


def parse_jsonpath(expr):
    if not isinstance(expr, str) or not expr.startswith("$"):
        raise JSONPathError("JSONPath must start with '$'")
    rest, segs, pos = expr[1:], [], 0
    while pos < len(rest):
        m = _TOKEN_RE.match(rest, pos)
        if not m:
            raise JSONPathError(f"unsupported syntax at {rest[pos:]!r}")
        if m.group(1) is not None:
            segs.append(("desc_name", m.group(1)))
        elif m.group(2) is not None:
            segs.append(("wild",) if m.group(2) == "*" else ("name", m.group(2)))
        else:
            inner = m.group(3).strip()
            if inner == "*":
                segs.append(("wild",))
            elif len(inner) >= 2 and inner[0] in ("'", '"') and inner[-1] == inner[0]:
                segs.append(("name", inner[1:-1]))
            elif ":" in inner:
                parts = ([int(p.strip()) if p.strip() else None for p in inner.split(":")] + [None, None])[:3]
                segs.append(("slice", parts[0], parts[1], parts[2]))
            elif inner.startswith("?"):
                segs.append(("filter", inner[1:].strip()))
            else:
                segs.append(("index", int(inner)))
        pos = m.end()
    return segs
