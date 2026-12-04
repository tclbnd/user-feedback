"""RFC 9309 group selection, percent normalization and rule evaluation.

Public functions kept stable for the CLI and the test suite:

* extract_ua_token  -- product token with version suffix stripped.
* normalize_path    -- target URL/path -> normalized path plus query.
* normalize_pattern -- RFC 9309 percent-normalization of a pattern.
* pattern_matches   -- '*' / trailing '$' wildcard matching.
* select_groups     -- longest-prefix group selection and merge.
* evaluate_url, evaluate_case -- case evaluation entry points.
"""
import re
from urllib.parse import urlsplit

from .parser import RobotsError, parse_robots


# RFC 3986 unreserved characters: A-Z a-z 0-9 '-' '.' '_' '~'.
# A bytes literal iterates to integer byte values.
_UNRESERVED_BYTES = set(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def extract_ua_token(user_agent):
    """Return the lowercased product token of a User-Agent string.

    Leading/trailing spaces and tabs are stripped; the token ends at the
    first '/' (version separator) or whitespace (space/tab), so
    'Googlebot-News/2.1 (+x)' becomes 'googlebot-news'.
    """
    if not isinstance(user_agent, str):
        raise RobotsError("user_agent must be a non-empty string")
    candidate = user_agent.strip(" \t")
    if not candidate:
        raise RobotsError("user_agent must be a non-empty string")

    cut = len(candidate)
    for sep in ("/", " ", "\t"):
        pos = candidate.find(sep)
        if pos != -1 and pos < cut:
            cut = pos
    token = candidate[:cut].lower()
    if not token:
        raise RobotsError("user_agent product token must be non-empty")
    return token


def percent_normalize(value):
    """Apply RFC 9309 / RFC 3986 percent-normalization to ``value``.

    1. Non-ASCII characters are encoded as uppercase UTF-8 %XX bytes.
    2. Every valid %HH escape is inspected: if the decoded byte is an RFC
       3986 unreserved ASCII character it is decoded to that literal
       character (%7e -> '~'); every other escape (including %2F, %3F,
       %2A, %24 and bytes >= 0x80) is preserved with uppercase hex digits
       (%2f -> %2F).
    3. Malformed % sequences are left untouched.
    """
    if not isinstance(value, str):
        raise RobotsError("normalization input must be a string")

    # Step 1: encode raw non-ASCII characters as uppercase UTF-8 escapes.
    encoded_chars = []
    for ch in value:
        if ord(ch) > 127:
            for byte in ch.encode("utf-8"):
                encoded_chars.append("%%%02X" % byte)
        else:
            encoded_chars.append(ch)
    staged = "".join(encoded_chars)

    # Step 2: normalize every well-formed %HH escape.
    result = []
    i = 0
    size = len(staged)
    while i < size:
        ch = staged[i]
        if (
            ch == "%"
            and i + 2 < size
            and staged[i + 1] in _HEX_DIGITS
            and staged[i + 2] in _HEX_DIGITS
        ):
            byte = int(staged[i + 1:i + 3], 16)
            if byte in _UNRESERVED_BYTES:
                result.append(chr(byte))
            else:
                result.append("%%%02X" % byte)
            i += 3
        else:
            result.append(ch)
            i += 1
    return "".join(result)


def normalize_pattern(pattern):
    """Normalize a robots rule pattern (same rules as target paths)."""
    return percent_normalize(pattern)


def _path_plus_query(target):
    """Extract path (+ '?' + query) from an http(s) URL or root path.

    Strips scheme/authority/fragment for absolute URLs and fragment for
    '/...' targets.  Raises RobotsError for invalid target shapes.
    """
    if not isinstance(target, str) or not target:
        raise RobotsError("target must be a non-empty string")

    if target.lower().startswith(("http://", "https://")):
        parts = urlsplit(target)
        if not parts.scheme or not parts.netloc:
            raise RobotsError("absolute URL target must include a host/authority")
        path = parts.path or "/"
        if parts.query:
            path = path + "?" + parts.query
        return path

    if target.startswith("/"):
        parts = urlsplit(target)
        path = parts.path or "/"
        if parts.query:
            path = path + "?" + parts.query
        return path

    raise RobotsError(
        "target must be an absolute http(s) URL or a path starting with '/'"
    )


def normalize_path(target):
    """Normalize a request target to its matching form.

    Returns the percent-normalized path including the query string and with
    any fragment stripped.
    """
    return percent_normalize(_path_plus_query(target))


def pattern_matches(pattern, path):
    """Return True if normalized ``pattern`` matches normalized ``path``.

    '*' matches any sequence of characters (including '/' and '?').  A
    trailing '$' anchors the match at the very end of ``path``; a '$'
    anywhere else in the pattern is a literal dollar sign.  Patterns without
    a trailing '$' are prefix patterns (implicit trailing '*').
    """
    if not isinstance(pattern, str) or not isinstance(path, str):
        raise RobotsError("pattern and path must be strings")

    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern

    regex = ["^"]
    for ch in body:
        if ch == "*":
            regex.append(".*")
        else:
            regex.append(re.escape(ch))
    if anchored:
        # \Z anchors at the absolute end (no trailing-newline wiggle).
        regex.append(r"\Z")

    return re.match("".join(regex), path, re.DOTALL) is not None


def select_groups(parsed, user_agent):
    """Select and merge the rule groups applicable to ``user_agent``.

    Each group's best non-wildcard token is the longest group token that is
    a case-insensitive prefix of the extracted product token.  All groups
    sharing the global maximum positive length are selected and their rules
    merged in document order.  When no product token matches, every group
    containing '*' is merged instead.
    """
    ua = extract_ua_token(user_agent)
    groups = parsed.get("groups", []) if isinstance(parsed, dict) else []

    scored = []
    global_best = 0
    for group in groups:
        best_len = 0
        best_token = None
        for token in group.get("user_agents", []):
            if token == "*":
                continue
            if ua.startswith(token) and len(token) > best_len:
                best_len = len(token)
                best_token = token
        scored.append((best_len, best_token, group))
        if best_len > global_best:
            global_best = best_len

    if global_best > 0:
        selected = [item for item in scored if item[0] == global_best]
        matched_agents = []
        rules = []
        for _best_len, best_token, group in selected:
            if best_token is not None and best_token not in matched_agents:
                matched_agents.append(best_token)
            rules.extend(group.get("rules", []))
        return {
            "ua_token": ua,
            "matched_agents": matched_agents,
            "group_count": len(selected),
            "rules": rules,
        }

    star_groups = [g for g in groups if "*" in g.get("user_agents", [])]
    if star_groups:
        rules = []
        for group in star_groups:
            rules.extend(group.get("rules", []))
        return {
            "ua_token": ua,
            "matched_agents": ["*"],
            "group_count": len(star_groups),
            "rules": rules,
        }

    return {
        "ua_token": ua,
        "matched_agents": [],
        "group_count": 0,
        "rules": [],
    }


def evaluate_url(robots_txt, user_agent, targets):
    """Evaluate ``targets`` against ``robots_txt`` for ``user_agent``."""
    if not isinstance(targets, list) or not targets:
        raise RobotsError("targets must be a non-empty list")

    parsed = parse_robots(robots_txt)
    selection = select_groups(parsed, user_agent)

    # Normalize every candidate pattern once.  The reported matched_rule
    # uses the normalized pattern so len(pattern) equals the conflict length.
    candidates = []
    for rule in selection["rules"]:
        normalized_pattern = normalize_pattern(rule["pattern"])
        candidates.append(
            {
                "directive": rule["directive"],
                "pattern": normalized_pattern,
                "length": len(normalized_pattern),
            }
        )

    decisions = []
    for target in targets:
        normalized_path = normalize_path(target)

        winner_key = None  # (normalized pattern length, allow priority)
        winner = None
        for candidate in candidates:
            if not pattern_matches(candidate["pattern"], normalized_path):
                continue
            # Length dominates; on equal length Allow (priority 1) beats
            # Disallow (priority 0).  An identical key never replaces the
            # current winner, so the first rule wins same-length/same-directive.
            key = (
                candidate["length"],
                1 if candidate["directive"] == "allow" else 0,
            )
            if winner_key is None or key > winner_key:
                winner_key = key
                winner = candidate

        if winner is None:
            decisions.append(
                {
                    "target": target,
                    "normalized_path": normalized_path,
                    "allowed": True,
                    "matched_rule": None,
                }
            )
        else:
            decisions.append(
                {
                    "target": target,
                    "normalized_path": normalized_path,
                    "allowed": winner["directive"] == "allow",
                    "matched_rule": {
                        "directive": winner["directive"],
                        "pattern": winner["pattern"],
                        "length": winner["length"],
                    },
                }
            )

    return {
        "ua_token": selection["ua_token"],
        "matched_agents": selection["matched_agents"],
        "group_count": selection["group_count"],
        "decisions": decisions,
    }


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise RobotsError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise RobotsError("each operation must be an object")
            kind = op.get("op")
            if kind == "parse":
                out = parse_robots(op.get("robots_txt"))
            elif kind == "check":
                out = evaluate_url(
                    op.get("robots_txt"),
                    op.get("user_agent"),
                    op.get("targets"),
                )
            else:
                raise RobotsError("unsupported op: %r" % (kind,))
            results.append({"op": kind, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except RobotsError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
