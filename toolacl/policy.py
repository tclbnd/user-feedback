"""RBAC policy arbitration, segmented tool-pattern matching and parameter sandbox.

Zero-dependency implementation of the toolacl security boundary:

* segmented tool wildcards (``*`` and ``<ns>.*``) with strict placement checks;
* deny > require_approval > allow > default-deny arbitration;
* enum / regex / URL domain allow-list / pure-POSIX path-prefix parameter
  guards, including traversal and sibling-prefix collision protection.
"""
import posixpath
import re
from typing import Any, Dict, List, Tuple
from urllib.parse import urlsplit


RISK_LEVELS: Tuple[str, ...] = ("low", "medium", "high", "critical")
EFFECTS: Tuple[str, ...] = ("allow", "deny", "require_approval")

# Conservative hostname grammar used by the URL domain guard.  Hostnames are
# already lower-cased by ``urlsplit.hostname``; this also rejects malformed
# hosts (empty labels, spaces, backslashes, illegal characters, over-long
# labels).  Underscores are tolerated because internal service names often
# use them even though strict DNS labels prefer hyphens.
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)"
    r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
    r"(?:\.[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?)*$"
)


class ToolAclError(ValueError):
    """Raised on malformed RBAC configuration or operation inputs."""


# ---------------------------------------------------------------------------
# Tool pattern matching
# ---------------------------------------------------------------------------

def parse_tool_pattern(pattern: Any) -> Tuple[str, Tuple[str, ...]]:
    """Compile a tool pattern into ``(kind, key)``.

    Valid forms:

    * ``"*"``            -> ``("all", ())`` matches every tool;
    * ``"exact.name"``   -> ``("exact", "exact.name")``;
    * ``"ns.*"``         -> ``("prefix", ("ns",))`` matches ``ns.x`` and
      ``ns.x.y`` (the wildcard consumes one or more trailing segments).

    Any wildcard placement that is not the standalone ``*`` or the final
    dot-separated segment of a ``<ns>.*`` pattern raises ``ToolAclError``.
    """
    if not isinstance(pattern, str) or pattern == "":
        raise ToolAclError(f"invalid tool pattern: {pattern!r}")
    if pattern == "*":
        return ("all", ())

    segments = pattern.split(".")
    if any(segment == "" for segment in segments):
        raise ToolAclError(f"invalid tool pattern {pattern!r}: empty dot-segment")

    if "*" in pattern:
        # The only legal wildcard form besides the global "*" is a terminal
        # segment exactly equal to "*", i.e. "<namespace>.*".
        if segments[-1] != "*" or any("*" in segment for segment in segments[:-1]):
            raise ToolAclError(
                f"invalid wildcard placement in tool pattern {pattern!r}; "
                "only '*' and '<ns>.*' are supported"
            )
        if len(segments) < 2:
            raise ToolAclError(f"invalid tool pattern {pattern!r}: missing namespace")
        return ("prefix", tuple(segments[:-1]))

    return ("exact", pattern)


def match_tool_pattern(pattern: str, tool_name: str) -> bool:
    """Return whether ``tool_name`` matches ``pattern``.

    ``"db.*"`` matches ``"db.query"`` and ``"db.admin.drop"`` but never
    ``"db"`` or ``"db2.query"``.  Malformed patterns raise ``ToolAclError``.
    """
    kind, key = parse_tool_pattern(pattern)
    if kind == "all":
        return True
    if kind == "exact":
        return tool_name == key
    # Prefix wildcard: the namespace segments must match verbatim and at
    # least one further segment must be present (segment-boundary safe).
    tool_segments = str(tool_name).split(".")
    return len(tool_segments) > len(key) and tuple(tool_segments[: len(key)]) == key


# ---------------------------------------------------------------------------
# Pure POSIX path normalization / prefix containment
# ---------------------------------------------------------------------------

def normalize_posix_path(path: Any) -> str:
    """Normalize a pure-POSIX absolute path.

    Rejects non-strings, empty paths, NUL bytes, backslashes and relative
    paths.  Uses :func:`posixpath.normpath` (lexical ``..`` resolution) and
    additionally collapses repeated leading slashes (``//data`` ->
    ``/data``), which :func:`posixpath.normpath` intentionally preserves for
    the POSIX double-slash convention.
    """
    if not isinstance(path, str) or path == "":
        raise ToolAclError("posix path must be a non-empty string")
    if "\x00" in path:
        raise ToolAclError("posix path must not contain NUL bytes")
    if "\\" in path:
        raise ToolAclError("posix path must be pure POSIX (backslashes are forbidden)")
    if not path.startswith("/"):
        raise ToolAclError(f"posix path must be an absolute path starting with '/': {path!r}")

    normalized = posixpath.normpath(path)
    if normalized.startswith("//"):
        normalized = "/" + normalized.lstrip("/")
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    return normalized


def path_is_under_prefix(normalized_path: str, normalized_base: str) -> bool:
    """Segment-safe prefix containment.

    ``norm`` is inside allowed base ``P`` iff ``norm == P``, ``P == "/"``
    (root permits every absolute path), or ``norm`` starts with ``P + "/"``.
    The trailing slash boundary prevents ``/data/app2`` matching base
    ``/data/app``.
    """
    if normalized_base == "/" or normalized_path == normalized_base:
        return True
    return normalized_path.startswith(normalized_base + "/")


# ---------------------------------------------------------------------------
# URL domain allow-list
# ---------------------------------------------------------------------------

def _domain_matches(host: str, allowed: str) -> bool:
    """Match a lower-cased URL host against an exact or ``*.domain`` entry."""
    if not isinstance(allowed, str) or allowed == "":
        return False
    allowed = allowed.lower()
    if allowed.startswith("*."):
        base = allowed[2:]
        if not base or host == base:
            # A wildcard never matches the bare registrable base.
            return False
        return host.endswith("." + base)
    return host == allowed


def url_domain_allowed(value: Any, allowed_domains: List[str]) -> bool:
    """Validate an http(s) URL against the domain allow-list.

    Anti-spoofing rules: scheme must be ``http``/``https``; no userinfo
    (``user:pass@``); a syntactically valid lower-case hostname; exact domain
    match or strict sub-domain wildcard (``*.example.com`` matches
    ``api.example.com`` and ``a.b.example.com``, never ``example.com`` or
    ``badexample.com``).
    """
    if not isinstance(value, str) or value == "":
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    # Credentials in the authority are a classic host-spoofing vector
    # (e.g. https://api.example.com@evil.com/).
    if parts.username is not None or parts.password is not None:
        return False
    host = parts.hostname
    if not isinstance(host, str) or not _HOSTNAME_RE.fullmatch(host):
        return False
    return any(_domain_matches(host, domain) for domain in allowed_domains or [])


# ---------------------------------------------------------------------------
# Parameter sandbox
# ---------------------------------------------------------------------------

def _strict_enum_match(value: Any, choices: List[Any]) -> bool:
    """Strict type-and-value enum membership.

    ``bool`` is a subclass of ``int`` in Python, so ``True`` must not match
    an integer choice such as ``1``; exact type equality is required.
    """
    for choice in choices:
        if type(value) is type(choice) and value == choice:
            return True
    return False


def _path_value_allowed(value: Any, prefixes: List[str]) -> bool:
    """Check a candidate path against normalized allowed prefixes."""
    try:
        normalized = normalize_posix_path(value)
    except ToolAclError:
        return False
    for raw_base in prefixes:
        try:
            base = normalize_posix_path(raw_base)
        except ToolAclError as exc:
            # A misconfigured allow-list is a configuration error, not a
            # parameter violation.
            raise ToolAclError(f"invalid posix_path_prefixes entry {raw_base!r}: {exc}") from exc
        if path_is_under_prefix(normalized, base):
            return True
    return False


def validate_params(tool_cfg: Dict[str, Any], params: Dict[str, Any]) -> List[str]:
    """Validate ``params`` against ``tool_cfg["param_rules"]``.

    Returns a sorted list of violation codes of the form
    ``"<param>:<rule>"`` (and ``"<key>:unknown_param"`` when
    ``deny_unknown_params`` is enabled).  An empty list means all constraints
    pass.  ``required`` only applies to missing keys; an omitted optional
    parameter skips all remaining rules for that parameter.
    """
    if not isinstance(tool_cfg, dict):
        raise ToolAclError("tool configuration must be an object")
    if not isinstance(params, dict):
        raise ToolAclError("tool params must be an object")

    rules = tool_cfg.get("param_rules") or {}
    if not isinstance(rules, dict):
        raise ToolAclError("tool param_rules must be an object")

    violations: List[str] = []

    for name in sorted(rules):
        rule = rules[name] or {}
        if not isinstance(rule, dict):
            raise ToolAclError(f"param rule for {name!r} must be an object")

        if name not in params:
            if rule.get("required"):
                violations.append(f"{name}:required")
            continue

        value = params[name]

        if "enum" in rule:
            choices = rule["enum"]
            if not isinstance(choices, list) or not _strict_enum_match(value, choices):
                violations.append(f"{name}:enum")

        if "regex" in rule:
            pattern = rule["regex"]
            try:
                matched = isinstance(value, str) and re.fullmatch(pattern, value) is not None
            except re.error as exc:
                raise ToolAclError(f"invalid regex for param {name!r}: {exc}") from exc
            if not matched:
                violations.append(f"{name}:regex")

        if "allowed_domains" in rule:
            domains = rule["allowed_domains"]
            if not isinstance(domains, list) or not url_domain_allowed(value, domains):
                violations.append(f"{name}:domain")

        if "posix_path_prefixes" in rule:
            prefixes = rule["posix_path_prefixes"]
            if not isinstance(prefixes, list) or not _path_value_allowed(value, prefixes):
                violations.append(f"{name}:path_prefix")

    if tool_cfg.get("deny_unknown_params"):
        declared = set(rules.keys())
        for key in params:
            if key not in declared:
                violations.append(f"{key}:unknown_param")

    return sorted(violations)


# ---------------------------------------------------------------------------
# Policy arbitration
# ---------------------------------------------------------------------------

def evaluate_policy(
    agent_roles: List[str],
    tool_name: str,
    tool_cfg: Dict[str, Any],
    action: str,
    policies: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Arbitrate one (agent, tool, action) request against ordered policies.

    Matching requires all four dimensions: agent role intersection (a policy
    role ``"*"`` matches every agent), tool pattern, action (``"*"``
    default), and tool risk level (``"*"`` default).

    Decision precedence is **deny > require_approval > allow > default_deny**,
    independent of policy list ordering.  ``matched_rules`` records every
    matching policy id in configuration order; ``deciding_rule`` records the
    id of the first matching rule in the winning effect class.
    """
    role_set = set(agent_roles or [])
    risk = (tool_cfg or {}).get("risk")

    matched: List[Dict[str, Any]] = []
    for policy in policies or []:
        policy_roles = policy.get("roles") or []
        if "*" not in policy_roles and not (role_set & set(policy_roles)):
            continue

        tool_patterns = policy.get("tools") or []
        if not any(match_tool_pattern(pattern, tool_name) for pattern in tool_patterns):
            continue

        actions = policy.get("actions", ["*"]) or ["*"]
        if "*" not in actions and action not in actions:
            continue

        risks = policy.get("risks", ["*"]) or ["*"]
        if "*" not in risks and risk not in risks:
            continue

        matched.append(policy)

    matched_ids = [policy["id"] for policy in matched]

    deny_rule = next((p for p in matched if p.get("effect") == "deny"), None)
    if deny_rule is not None:
        return {
            "effect": "deny",
            "reason": "explicit_deny",
            "deciding_rule": deny_rule["id"],
            "matched_rules": matched_ids,
            "approval_rule": None,
        }

    approval_rule = next((p for p in matched if p.get("effect") == "require_approval"), None)
    if approval_rule is not None:
        return {
            "effect": "require_approval",
            "reason": "require_approval",
            "deciding_rule": approval_rule["id"],
            "matched_rules": matched_ids,
            "approval_rule": approval_rule,
        }

    allow_rule = next((p for p in matched if p.get("effect") == "allow"), None)
    if allow_rule is not None:
        return {
            "effect": "allow",
            "reason": "explicit_allow",
            "deciding_rule": allow_rule["id"],
            "matched_rules": matched_ids,
            "approval_rule": None,
        }

    return {
        "effect": "deny",
        "reason": "default_deny",
        "deciding_rule": None,
        "matched_rules": [],
        "approval_rule": None,
    }

