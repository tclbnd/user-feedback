"""Basic SemVer parsing and simple comparator matching prototype."""


class SemverError(ValueError):
    """Raised on invalid SemVer versions, ranges, or case schemas."""


def parse_version(raw):
    if not isinstance(raw, str) or not raw:
        raise SemverError("version must be a non-empty string")
    base, build = (raw.split("+", 1) if "+" in raw else (raw, ""))
    core, pre = (base.split("-", 1) if "-" in base else (base, ""))
    parts = core.split(".")
    if len(parts) != 3:
        raise SemverError(f"invalid version: {raw!r}")
    try:
        major, minor, patch = int(parts[0]), int(parts[1]), int(parts[2])
    except ValueError as exc:
        raise SemverError(f"invalid numeric version: {raw!r}") from exc
    pre_list = pre.split(".") if pre else []
    build_list = build.split(".") if build else []
    canon = f"{major}.{minor}.{patch}" + (f"-{pre}" if pre else "") + (f"+{build}" if build else "")
    return {"major": major, "minor": minor, "patch": patch, "prerelease": pre_list, "build": build_list, "canonical": canon}


def compare_versions(a, b):
    va = parse_version(a) if isinstance(a, str) else a
    vb = parse_version(b) if isinstance(b, str) else b
    ka = (va["major"], va["minor"], va["patch"], 0 if va["prerelease"] else 1, va["prerelease"], va["build"])
    kb = (vb["major"], vb["minor"], vb["patch"], 0 if vb["prerelease"] else 1, vb["prerelease"], vb["build"])
    return -1 if ka < kb else (1 if ka > kb else 0)


def parse_range(expr):
    if not isinstance(expr, str) or not expr.strip():
        raise SemverError("empty range")
    s = expr.strip()
    if s.startswith("^"):
        v = parse_version(s[1:])
        return [(">=", v), ("<", {"major": v["major"] + 1, "minor": 0, "patch": 0, "prerelease": [], "build": [], "canonical": ""})]
    for op in (">=", "<=", ">", "<", "="):
        if s.startswith(op):
            return [(op, parse_version(s[len(op):].strip()))]
    return [("=", parse_version(s))]


def satisfies(version, expr):
    v = parse_version(version) if isinstance(version, str) else version
    for op, target in parse_range(expr):
        c = compare_versions(v, target)
        if op == "=" and c != 0:
            return False
        if op == ">" and c <= 0:
            return False
        if op == ">=" and c < 0:
            return False
        if op == "<" and c >= 0:
            return False
        if op == "<=" and c > 0:
            return False
    return True
