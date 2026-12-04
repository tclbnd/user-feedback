"""Basic lexical helpers for TOML values and keys."""
import re


class TomlError(ValueError):
    """Raised on malformed TOML documents or invalid case schemas."""


def parse_key_path(raw):
    parts = [p.strip() for p in raw.split(".")]
    out = []
    for p in parts:
        if not p:
            raise TomlError("empty key segment")
        if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'"):
            out.append(p[1:-1])
        else:
            out.append(p)
    return out


def parse_datetime(raw):
    s = raw.strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}", s):
        return {"type": "datetime", "value": s}
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return {"type": "date-local", "value": s}
    return None


def parse_value(raw):
    s = raw.strip()
    if s in ("true", "false"):
        return {"type": "bool", "value": s}
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return {"type": "string", "value": s[1:-1]}
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return {"type": "string", "value": s[1:-1]}
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        return [parse_value(x) for x in inner.split(",") if x.strip()] if inner else []
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        tbl = {}
        if inner:
            for item in inner.split(","):
                if "=" in item:
                    k, v = item.split("=", 1)
                    tbl[k.strip()] = parse_value(v)
        return tbl
    dt = parse_datetime(s)
    if dt is not None:
        return dt
    clean = s.replace("_", "")
    try:
        return {"type": "integer", "value": str(int(clean, 0))}
    except ValueError:
        pass
    try:
        return {"type": "float", "value": str(float(clean))}
    except ValueError as exc:
        raise TomlError(f"unsupported value: {raw!r}") from exc
