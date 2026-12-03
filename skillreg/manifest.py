"""Manifest parsing and registry audit prototype."""


class RegistrySchemaError(ValueError):
    """Raised when a case or manifest container has invalid schema."""


def parse_semver(version):
    """Parse X.Y.Z version strings into a 3-int tuple."""
    if not isinstance(version, str):
        return None
    parts = version.split(".")
    if len(parts) != 3:
        return None
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return None


def satisfies_constraint(version, constraint):
    """Check whether version satisfies a simple constraint string."""
    v = parse_semver(version)
    if v is None or not isinstance(constraint, str):
        return False
    c = constraint.strip()
    if c == "*":
        return True
    if c.startswith(">="):
        t = parse_semver(c[2:].strip())
        return t is not None and v >= t
    t = parse_semver(c.lstrip("=").strip())
    return t is not None and v == t


def audit_manifests(manifests, allowed_capabilities=None):
    """Return a basic sequential load order for the provided manifests."""
    if not isinstance(manifests, list):
        raise RegistrySchemaError("manifests must be a list")
    order = []
    states = {}
    for entry in manifests:
        if not isinstance(entry, dict):
            raise RegistrySchemaError("manifest entry must be a dict")
        sid = entry.get("skill_id")
        if isinstance(sid, str) and sid:
            order.append(sid)
            states[sid] = "active"
    return {
        "op": "audit",
        "ok": True,
        "errors": [],
        "cycles": [],
        "load_order": order,
        "active_skills": sorted(order),
        "blocked_by_capability": [],
        "cascade_blocked_by_capability": [],
        "blocked_by_dependency": [],
        "capability_blocks": [],
        "skill_states": {k: states[k] for k in sorted(states)},
    }
