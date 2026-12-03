"""Strict SemVer 2.0.0 parsing, precedence comparison and range evaluation.

Implements the behavior documented in README.md:

* Strict version syntax with leading-zero rejection for core segments and
  purely-numeric prerelease identifiers (build metadata keeps its rules).
* SemVer 2.0.0 precedence (build metadata ignored).
* Comparator expressions: ``= > >= <= <``, tilde ``~``, caret ``^`` with the
  zero-major rules, x/``*`` wildcards, hyphen ranges, whitespace intersection
  and ``||`` union, plus prerelease isolation per ``||`` branch.
"""

import re
from functools import cmp_to_key


class SemverError(ValueError):
    """Raised on invalid SemVer versions, ranges, or case schemas."""


# ---------------------------------------------------------------------------
# Version parsing and precedence
# ---------------------------------------------------------------------------

_CORE_SEGMENT_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
_IDENT_RE = re.compile(r"^[0-9A-Za-z-]+$")
_NUMERIC_IDENT_RE = re.compile(r"^[0-9]+$")

_WILDCARD_TOKENS = frozenset(("*", "x", "X"))


def _parse_core_segment(segment, raw, label):
    if not isinstance(segment, str) or not _CORE_SEGMENT_RE.match(segment):
        raise SemverError(
            f"invalid {label} number in version {raw!r}: {segment!r} "
            "(must be a non-negative integer without leading zeros)"
        )
    return int(segment)


def parse_version(raw):
    """Parse a strict SemVer 2.0.0 string into a plain dict.

    Returns ``{"major", "minor", "patch", "prerelease": [str, ...],
    "build": [str, ...], "canonical": str}``.  Raises :class:`SemverError`
    for anything that does not match the strict grammar.
    """
    if not isinstance(raw, str) or not raw:
        raise SemverError("version must be a non-empty string")

    # Build metadata is split on the first '+'; '+' is not legal inside ids.
    if "+" in raw:
        base, build_raw = raw.split("+", 1)
        if build_raw == "":
            raise SemverError(f"invalid version {raw!r}: empty build metadata")
    else:
        base, build_raw = raw, ""

    # Prerelease starts at the first '-' after the core triple.
    if "-" in base:
        core_raw, pre_raw = base.split("-", 1)
        if pre_raw == "":
            raise SemverError(f"invalid version {raw!r}: empty prerelease")
    else:
        core_raw, pre_raw = base, ""

    core_parts = core_raw.split(".")
    if len(core_parts) != 3:
        raise SemverError(
            f"invalid version {raw!r}: expected major.minor.patch with "
            "exactly three numeric segments"
        )
    major = _parse_core_segment(core_parts[0], raw, "major")
    minor = _parse_core_segment(core_parts[1], raw, "minor")
    patch = _parse_core_segment(core_parts[2], raw, "patch")

    prerelease = []
    if pre_raw:
        for ident in pre_raw.split("."):
            if not ident or not _IDENT_RE.match(ident):
                raise SemverError(
                    f"invalid prerelease identifier {ident!r} in version {raw!r}"
                )
            if _NUMERIC_IDENT_RE.match(ident) and len(ident) > 1 and ident[0] == "0":
                raise SemverError(
                    f"invalid prerelease identifier {ident!r} in version {raw!r}: "
                    "purely numeric identifiers must not have leading zeros"
                )
            prerelease.append(ident)

    build = []
    if build_raw:
        for ident in build_raw.split("."):
            if not ident or not _IDENT_RE.match(ident):
                raise SemverError(
                    f"invalid build identifier {ident!r} in version {raw!r}"
                )
            build.append(ident)

    canonical = f"{major}.{minor}.{patch}"
    if prerelease:
        canonical += "-" + ".".join(prerelease)
    if build:
        canonical += "+" + ".".join(build)

    return {
        "major": major,
        "minor": minor,
        "patch": patch,
        "prerelease": prerelease,
        "build": build,
        "canonical": canonical,
    }


def _prerelease_key(prerelease):
    """Ordering key for dot-separated prerelease identifiers."""
    key = []
    for ident in prerelease or []:
        if _NUMERIC_IDENT_RE.match(ident):
            # Numeric identifiers compare numerically and sort before
            # alphanumeric identifiers.
            key.append((0, int(ident)))
        else:
            # Alphanumeric identifiers compare in ASCII order.
            key.append((1, ident))
    return tuple(key)


def precedence_key(version):
    """Return a totally-ordered key for a parsed version dict.

    Build metadata is deliberately excluded.
    """
    v = parse_version(version) if isinstance(version, str) else version
    return (
        v["major"],
        v["minor"],
        v["patch"],
        0 if v.get("prerelease") else 1,  # prerelease < same-core release
        _prerelease_key(v.get("prerelease", [])),
    )


def compare_versions(a, b):
    """Compare two SemVer strings (or parsed dicts).

    Returns ``-1`` if ``a < b``, ``0`` if equal precedence, ``1`` if
    ``a > b``.  Build metadata never affects the result.
    """
    ka = precedence_key(a)
    kb = precedence_key(b)
    if ka < kb:
        return -1
    if ka > kb:
        return 1
    return 0


def cmp_version_tie_index(a, b):
    """Comparator for ``(index, version)`` pairs, ascending precedence.

    Equal-precedence versions keep the order of their original registry/list
    index (deterministic tie handling).
    """
    idx_a, va = a
    idx_b, vb = b
    c = compare_versions(va, vb)
    if c != 0:
        return c
    if idx_a < idx_b:
        return -1
    if idx_a > idx_b:
        return 1
    return 0


def cmp_version_tie_index_desc(a, b):
    """Descending precedence with stable insertion order on precedence ties."""
    idx_a, va = a
    idx_b, vb = b
    c = compare_versions(va, vb)
    if c != 0:
        return -c
    if idx_a < idx_b:
        return -1
    if idx_a > idx_b:
        return 1
    return 0


# ---------------------------------------------------------------------------
# Range compilation
# ---------------------------------------------------------------------------

class CompiledRange:
    """A compiled range: ``branches`` is a list of ``||`` alternatives.

    Each branch is a list of comparator dicts that must all hold
    (intersection).  A comparator is::

        {"op": "="|" ">"|">="|"<"|"<="|"never",
         "target": parsed_version_dict | None,
         "unlock": (major, minor, patch) | None}

    ``unlock`` records the core triple of an *explicit* prerelease operand
    in the original expression; it drives prerelease isolation.  Desugared
    ``-0`` sentinel bounds always carry ``unlock=None``.
    """

    def __init__(self, branches, raw):
        self.branches = branches
        self.raw = raw

    def __repr__(self):  # pragma: no cover - debugging helper
        return f"CompiledRange({self.raw!r}, branches={self.branches!r})"


def _v(major, minor, patch, prerelease=()):
    pre = list(prerelease)
    canonical = f"{major}.{minor}.{patch}"
    if pre:
        canonical += "-" + ".".join(pre)
    return {
        "major": major,
        "minor": minor,
        "patch": patch,
        "prerelease": pre,
        "build": [],
        "canonical": canonical,
    }


def _sentinel(major, minor, patch):
    """The lowest possible prerelease of a core triple: ``M.m.p-0``."""
    return parse_version(f"{major}.{minor}.{patch}-0")


def _unlock_of(v):
    return (v["major"], v["minor"], v["patch"]) if v.get("prerelease") else None


def _comp(op, target, unlock=None):
    return {"op": op, "target": target, "unlock": unlock}


def _never():
    return [_comp("never", None, None)]


def _ge_zero():
    return [_comp(">=", _v(0, 0, 0), None)]


def _xrange_major(major):
    """``M`` / ``M.x`` / ``M.*`` -> ``>=M.0.0 <(M+1).0.0-0``."""
    return [
        _comp(">=", _v(major, 0, 0), None),
        _comp("<", _sentinel(major + 1, 0, 0), None),
    ]


def _xrange_minor(major, minor):
    """``M.m`` / ``M.m.x`` / ``M.m.*`` -> ``>=M.m.0 <M.(m+1).0-0``."""
    return [
        _comp(">=", _v(major, minor, 0), None),
        _comp("<", _sentinel(major, minor + 1, 0), None),
    ]


def _desugar(op, spec):
    """Expand one operator + parsed spec into primitive comparators."""
    kind = spec[0]

    if kind == "full":
        target = spec[1]
        unlock = _unlock_of(target)
        if op in ("=", ">", ">=", "<", "<="):
            return [_comp(op, target, unlock)]
        if op == "~":
            # ~M.m.p[-pre] -> >=M.m.p[-pre] <M.(m+1).0-0
            return [
                _comp(">=", target, unlock),
                _comp("<", _sentinel(target["major"], target["minor"] + 1, 0), None),
            ]
        if op == "^":
            m, mi, p = target["major"], target["minor"], target["patch"]
            if m > 0:
                upper = _sentinel(m + 1, 0, 0)
            elif mi > 0:
                upper = _sentinel(0, mi + 1, 0)
            else:
                upper = _sentinel(0, 0, p + 1)
            return [_comp(">=", target, unlock), _comp("<", upper, None)]
        raise SemverError(f"unsupported operator {op!r}")

    if kind == "any":
        if op in (">", "<"):
            return _never()  # >* and <* match nothing
        return _ge_zero()  # bare *, =*, >=*, <=*, ~*, ^* match everything

    if kind == "major":
        major = spec[1]
        if op in ("=", "~", "^"):
            return _xrange_major(major)
        if op == ">=":
            return [_comp(">=", _v(major, 0, 0), None)]
        if op == ">":
            # >M -> >=(M+1).0.0
            return [_comp(">=", _v(major + 1, 0, 0), None)]
        if op == "<":
            # <M -> <M.0.0-0
            return [_comp("<", _sentinel(major, 0, 0), None)]
        if op == "<=":
            # <=M -> <(M+1).0.0-0
            return [_comp("<", _sentinel(major + 1, 0, 0), None)]
        raise SemverError(f"unsupported operator {op!r}")

    if kind == "minor":
        major, minor = spec[1], spec[2]
        if op == "=" or op == "~":
            return _xrange_minor(major, minor)
        if op == "^":
            if major > 0:
                # ^M.m (M > 0) -> >=M.m.0 <(M+1).0.0-0
                return [
                    _comp(">=", _v(major, minor, 0), None),
                    _comp("<", _sentinel(major + 1, 0, 0), None),
                ]
            # ^0.m: minor-level bump (also covers ^0.0 -> <0.1.0-0).
            return _xrange_minor(major, minor)
        if op == ">=":
            return [_comp(">=", _v(major, minor, 0), None)]
        if op == ">":
            # >M.m -> >=M.(m+1).0
            return [_comp(">=", _v(major, minor + 1, 0), None)]
        if op == "<":
            # <M.m -> <M.m.0-0
            return [_comp("<", _sentinel(major, minor, 0), None)]
        if op == "<=":
            # <=M.m -> <M.(m+1).0-0
            return [_comp("<", _sentinel(major, minor + 1, 0), None)]
        raise SemverError(f"unsupported operator {op!r}")

    raise SemverError(f"unrecognized range spec: {spec!r}")


def _parse_spec(text):
    """Parse a version-ish operand into a normalized spec tuple."""
    if not isinstance(text, str) or not text:
        raise SemverError("empty range operand")

    # A fully strict SemVer (three numeric core segments, optional pre/build)
    # is a "full" spec.
    try:
        return ("full", parse_version(text))
    except SemverError:
        pass

    # Partial / wildcard specs must not carry prerelease or build metadata.
    if "-" in text or "+" in text:
        raise SemverError(
            f"partial/wildcard version cannot carry prerelease/build: {text!r}"
        )

    segments = text.split(".")
    if len(segments) > 3:
        raise SemverError(f"invalid range version: {text!r}")

    classified = []
    for seg in segments:
        if seg in _WILDCARD_TOKENS:
            classified.append(("wild", None))
        elif _CORE_SEGMENT_RE.match(seg):
            classified.append(("num", int(seg)))
        else:
            raise SemverError(f"invalid range version segment {seg!r} in {text!r}")

    if len(classified) == 1:
        kind, value = classified[0]
        if kind == "wild":
            return ("any",)
        return ("major", value)

    if len(classified) == 2:
        k0, v0 = classified[0]
        k1, _v1 = classified[1]
        if k0 == "wild":
            raise SemverError(
                f"wildcard segment cannot precede a concrete one: {text!r}"
            )
        if k1 == "wild":
            # M.x / M.* / M.X are equivalent to M.
            return ("major", v0)
        return ("minor", v0, _v1)

    # len == 3: only M.m.x / M.m.* / M.m.X are legal
    # (concrete, concrete, trailing wildcard).
    k0, v0 = classified[0]
    k1, v1 = classified[1]
    k2, _v2 = classified[2]
    if k0 != "num" or k1 != "num" or k2 != "wild":
        raise SemverError(
            f"invalid wildcard range {text!r}: wildcard segments may only "
            "appear at the end and cannot precede concrete segments"
        )
    return ("minor", v0, v1)


def _tokenize_branch(branch):
    tokens = []
    i = 0
    n = len(branch)
    while i < n:
        ch = branch[i]
        if ch.isspace():
            i += 1
            continue
        if branch.startswith(">=", i) or branch.startswith("<=", i):
            tokens.append(("op", branch[i:i + 2]))
            i += 2
            continue
        if ch in "^~><=":
            tokens.append(("op", ch))
            i += 1
            continue
        j = i
        while j < n and not branch[j].isspace():
            j += 1
        tokens.append(("spec", branch[i:j]))
        i = j
    return tokens


def _parse_branch(branch_text):
    tokens = _tokenize_branch(branch_text)
    if not tokens:
        raise SemverError("empty comparator set in range")

    comparators = []
    i = 0
    while i < len(tokens):
        kind, value = tokens[i]
        if kind == "op":
            op = value
            i += 1
            if i >= len(tokens) or tokens[i][0] != "spec":
                raise SemverError(f"operator {op!r} is missing its version operand")
            spec = _parse_spec(tokens[i][1])
            i += 1
            comparators.extend(_desugar(op, spec))
            continue

        # Bare spec token: possibly the left side of a hyphen range
        # ``A - B`` (the '-' arrives as its own spec token because the
        # hyphen is surrounded by whitespace).
        if (
            i + 2 < len(tokens)
            and tokens[i + 1] == ("spec", "-")
            and tokens[i + 2][0] == "spec"
        ):
            spec_a = _parse_spec(value)
            spec_b = _parse_spec(tokens[i + 2][1])
            comparators.extend(_desugar(">=", spec_a))
            comparators.extend(_desugar("<=", spec_b))
            i += 3
            continue

        if value == "-":
            raise SemverError("unexpected hyphen range separator '-'")

        # Bare version/range: exact for full versions, x-range for partials.
        comparators.extend(_desugar("=", _parse_spec(value)))
        i += 1

    if not comparators:
        raise SemverError("empty comparator set in range")
    return comparators


def parse_range(expr):
    """Compile a range expression into a :class:`CompiledRange`.

    Raises :class:`SemverError` when the expression is syntactically invalid.
    """
    if not isinstance(expr, str) or not expr.strip():
        raise SemverError("range must be a non-empty string")
    text = expr.strip()
    branches = []
    for branch_text in text.split("||"):
        if not branch_text.strip():
            raise SemverError(f"empty '||' branch in range: {expr!r}")
        branches.append(_parse_branch(branch_text))
    return CompiledRange(branches, expr)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _comparator_holds(comp, v):
    op = comp["op"]
    if op == "never":
        return False
    target = comp["target"]
    c = compare_versions(v, target)
    if op == "=":
        return c == 0
    if op == ">":
        return c > 0
    if op == ">=":
        return c >= 0
    if op == "<":
        return c < 0
    if op == "<=":
        return c <= 0
    raise SemverError(f"unknown comparator operator {op!r}")


def _branch_matches(branch, v):
    for comp in branch:
        if not _comparator_holds(comp, v):
            return False
    # Prerelease isolation: a prerelease candidate is allowed only when an
    # explicit prerelease comparator in THIS branch named the exact same
    # (major, minor, patch) core triple.  Desugared -0 sentinel bounds never
    # unlock prereleases.
    if v.get("prerelease"):
        core = (v["major"], v["minor"], v["patch"])
        if not any(comp.get("unlock") == core for comp in branch):
            return False
    return True


def range_matches(compiled, version):
    """Evaluate a compiled range against a parsed (or raw) version."""
    v = parse_version(version) if isinstance(version, str) else version
    return any(_branch_matches(branch, v) for branch in compiled.branches)


def satisfies(version, expr):
    """Return True iff ``version`` satisfies range expression ``expr``.

    ``expr`` may be a range string or a :class:`CompiledRange`.
    """
    compiled = parse_range(expr) if isinstance(expr, str) else expr
    return range_matches(compiled, version)


def select_versions(expr, versions):
    """Return the matching entries of ``versions`` sorted by precedence.

    The original strings are preserved; equal-precedence matches keep their
    input order (stable sort).  ``expr`` may be a string or compiled range.
    """
    compiled = parse_range(expr) if isinstance(expr, str) else expr
    pairs = []
    for raw in versions:
        v = parse_version(raw)
        if range_matches(compiled, v):
            pairs.append((raw, v))
    pairs.sort(key=lambda item: precedence_key(item[1]))
    return [raw for raw, _ in pairs]

