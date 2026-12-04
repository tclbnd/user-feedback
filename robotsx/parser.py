"""RFC 9309 robots.txt lexical parser and rule-group builder.

The parser is a pure lexical/structural layer: it turns a robots.txt
document into ordered groups of user-agent tokens and raw allow/disallow
rules plus globally collected sitemap URLs.  Percent normalization and
wildcard evaluation live in :mod:`robotsx.matcher`.
"""


class RobotsError(ValueError):
    """Raised when an input case, robots_txt, user_agent, or target is invalid."""


# Fields recognized by this implementation.  Unknown fields (e.g.
# crawl-delay) are ignored but never terminate a run of User-agent lines.
USER_AGENT = "user-agent"
ALLOW = "allow"
DISALLOW = "disallow"
SITEMAP = "sitemap"

_RULE_FIELDS = (ALLOW, DISALLOW)
_BOM = chr(0xFEFF)


def _split_lines(text):
    """Split on CR-LF, CR or LF only (RFC 9309 line breaks)."""
    lines = [text]
    for sep in ("\r\n", "\r", "\n"):
        pieces = []
        for chunk in lines:
            pieces.extend(chunk.split(sep))
        lines = pieces
    return lines


def _strip_comment(line):
    """Drop a '#' comment and everything after it.

    Per RFC 9309 '#' starts a comment anywhere on the line.
    """
    hash_pos = line.find("#")
    if hash_pos != -1:
        return line[:hash_pos]
    return line


def parse_robots(text):
    """Parse robots_txt into ``{"groups": [...], "sitemaps": [...]}``.

    Grouping rules (see README "Rule Grouping"):

    * Consecutive User-agent lines merge into one group while the group has
      not yet seen an Allow/Disallow line.  Blank lines, comments, Sitemap
      lines and unknown directives do not split the run.
    * Any Allow/Disallow line (even an empty one) closes the current group;
      the next User-agent line then starts a new group.
    * Allow/Disallow lines before the first User-agent are orphaned and
      ignored.
    * Empty Allow:/Disallow: values and non-slash-prefixed non-empty
      patterns are not added as effective rules (the directive line still
      closes the group).
    """
    if not isinstance(text, str):
        raise RobotsError("robots_txt must be a string")

    # Strip a single leading UTF-8 BOM (U+FEFF) if present.
    if text.startswith(_BOM):
        text = text[1:]

    groups = []
    sitemaps = []
    seen_sitemaps = set()

    current = None
    # True once the current group has contained any Allow/Disallow line.
    group_has_rule = False

    for raw_line in _split_lines(text):
        line = _strip_comment(raw_line).strip(" \t")
        if not line or ":" not in line:
            continue

        field, value = line.split(":", 1)
        key = field.strip(" \t").lower()
        val = value.strip(" \t")

        if key == USER_AGENT:
            if not val:
                # Empty User-agent line carries no token and is skipped.
                continue
            token = val.lower()
            if current is None or group_has_rule:
                current = {"user_agents": [], "rules": []}
                groups.append(current)
                group_has_rule = False
            if token not in current["user_agents"]:
                current["user_agents"].append(token)

        elif key in _RULE_FIELDS:
            if current is None:
                # Orphan rule before any User-agent: not associated with a
                # group and therefore ignored.
                continue
            # The presence of a rule line closes the UA run, regardless of
            # whether the pattern is empty or otherwise ineligible.
            group_has_rule = True
            if not val:
                # Empty Disallow: permits everything; empty Allow: is a no-op.
                continue
            if not val.startswith("/"):
                # Effective robots patterns are path patterns rooted at '/'.
                continue
            current["rules"].append(
                {"directive": key, "pattern": val, "raw": val}
            )

        elif key == SITEMAP:
            if val and val not in seen_sitemaps:
                seen_sitemaps.add(val)
                sitemaps.append(val)

        # Unknown fields are ignored and do not affect grouping state.

    return {"groups": groups, "sitemaps": sitemaps}
