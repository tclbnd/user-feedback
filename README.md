# robotsx

Zero-dependency Python 3.9 RFC 9309 Robots Exclusion Protocol (`robots.txt`) parser, longest-prefix group selector/merger, RFC 9309 percent-encoding normalizer, and `*`/`$` wildcard rule evaluator.

## Layout

- `robotsx/__init__.py`, `robotsx/parser.py`, `robotsx/matcher.py`: Exports `RobotsError`, `parse_robots`, `extract_ua_token`, `normalize_path`, `normalize_pattern`, `percent_normalize`, `pattern_matches`, `select_groups`, `evaluate_url`, `evaluate_case`.
- `robots_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_robots.json`, `strict_robots.json`).
- `tests/`: `unittest` suite — `test_robotsx.py` (original basic smoke tests), `test_parser_rules.py` (BOM/comments/lexing/grouping), `test_matcher_rules.py` (token extraction, percent normalization, wildcards, group merge and conflict resolution), `test_strict_fixture.py` (exact `strict_robots.json` decisions plus CLI entry point). Run with `python3 -B -m unittest discover -s tests` (or `python3 -B -m unittest discover` from the repository root).

## CLI & Input JSON

```bash
python3 -B robots_check.py fixtures/basic_robots.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list`):
  - `parse`: `{"op": "parse", "robots_txt": str}`.
  - `check`: `{"op": "check", "robots_txt": str, "user_agent": str, "targets": list[str]}`.

Schema validation (violations raise `RobotsError` -> `valid: false`, exit `1`):
- `case` must be a `dict` with `operations` as a `list` of `dict` objects.
- `robots_txt` must be a `str`.
- `check.user_agent` must be a non-empty `str` whose extracted product token is non-empty.
- `check.targets` must be a non-empty `list` of strings; each target must either be an absolute `http://` or `https://` URL (with non-empty host/authority) or a path starting with `/`. Relative paths without leading `/` or non-HTTP(S) schemes (e.g. `ftp://`) raise `RobotsError`.

## RFC 9309 Rules Summary

- **Line Parsing & BOM (§2.2)**:
  - Strip a single leading UTF-8 BOM (`\ufeff`) if present.
  - Split lines on `\r\n`, `\n`, or `\r`.
  - On each line, strip `#` and all trailing comment characters, then strip leading/trailing spaces and tabs (`" \t"`). Skip blank lines and lines without `:`.
  - Split on the first `:`, stripping `" \t"` from both field name and value; lowercase the field name.
  - Recognized fields: `user-agent`, `allow`, `disallow`, `sitemap`. Unknown fields (e.g. `crawl-delay`) are ignored and do not end a `User-agent` header run.
  - `sitemap` collects non-empty URL strings globally in first-seen order (deduplicated), without splitting rule groups.
- **Rule Grouping (§2.2.1)**:
  - Consecutive `User-agent` lines (even separated by blank lines, comments, `Sitemap`, or unknown directives) merge into a single group (deduplicating lowercased agent tokens in first-seen order; empty `User-agent:` lines are skipped).
  - Once a group has seen at least one `Allow` or `Disallow` rule line (including an empty `Disallow:` or `Allow:` line), any subsequent `User-agent` line starts a new group.
  - Orphan `Allow`/`Disallow` lines appearing before the first `User-agent` are ignored.
  - Empty `Disallow:` and empty `Allow:` are ignored (not added to effective rules; empty `Disallow:` permits everything). Non-empty patterns that do not start with `/` are ignored.
- **Product Token & Group Selection (§2.2.1)**:
  - `extract_ua_token(user_agent)` strips `" \t"`, takes the substring before the first `/` or whitespace (`" "` / `"\t"`), and lowercases it (stripping version numbers such as `Googlebot-News/2.1` -> `googlebot-news`).
  - A group's non-wildcard token `t` (`t != "*"`) matches iff `ua_token.startswith(t)` (case-insensitive prefix match).
  - Compute each group's best matching token length (`0` if none match). Select **all** groups achieving the global maximum positive length and merge their effective rules in document order. `matched_agents` lists the maximal matching tokens from the selected groups (deduplicated, first-seen order).
  - If no non-wildcard token matches any group, fall back to merging all groups containing `"*"` (`matched_agents: ["*"]`); if no `*` group exists either, effective rules are empty (`matched_agents: []`, `group_count: 0`).
- **Percent-Encoding & Target Normalization (§2.2.2 & RFC 3986)**:
  - For full `http://` or `https://` URLs, strip scheme, authority, and `#fragment`, keeping `path` (defaulting empty path to `"/"`) plus `?query` if present. For `/...` targets, strip `#fragment` and keep `?query`.
  - Apply RFC 9309 percent-normalization to both target paths and rule patterns:
    1. Encode any non-ASCII character (`ord(ch) > 127`) as uppercase UTF-8 `%XX` bytes.
    2. For every valid `%HH` hex escape, compute byte `b = int(HH, 16)`:
       - If `b` is an RFC 3986 **unreserved** ASCII character (`A-Z`, `a-z`, `0-9`, `-`, `.`, `_`, `~`), decode it to that literal ASCII character (e.g. `%7e` -> `~`, `%41` -> `A`).
       - Otherwise (including `%2F` `/`, `%3F` `?`, `%3D` `=`, `%26` `&`, `%25` `%`, `%2A` `*`, `%24` `$`, `%20`, control chars, and bytes `>= 0x80`), **never decode it**; normalize the hex digits to **uppercase** (e.g. `%2f` -> `%2F`, `%e4%b8%ad` -> `%E4%B8%AD`).
    3. Leave malformed `%` sequences unchanged.
  - Because `%2F` is never decoded to `/`, `/admin%2Fsecret` stays distinct from `/admin/secret`, and `%2A`/`%24` in patterns are never turned into wildcards.
- **Wildcards & Conflict Resolution (§2.2.2)**:
  - `*` matches any sequence of 0 or more characters (including `/` and `?`).
  - `$` anchors to the end of the normalized path **only when located at the very end** of the normalized pattern; any `$` earlier in the pattern matches a literal `$`.
  - Patterns without a trailing `$` match as prefixes (equivalent to an implicit trailing `*`).
  - Among all matching effective rules, select the one with the largest character length of its **normalized pattern** (`len(pattern)`, counting `*` and trailing `$`). On length ties, `allow` wins over `disallow`; on identical length and directive, keep the first matching rule. If no rule matches, the URL is allowed (`allowed: true`, `matched_rule: null`).

## Output Contract

```json
[{
  "name": "basic_robots",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "parse",
      "groups": [
        {
          "user_agents": ["*"],
          "rules": [
            {"directive": "disallow", "pattern": "/admin/", "raw": "/admin/"},
            {"directive": "allow", "pattern": "/admin/help", "raw": "/admin/help"}
          ]
        }
      ],
      "sitemaps": ["https://example.com/sitemap.xml"]
    },
    {
      "op": "check",
      "ua_token": "mybot",
      "matched_agents": ["*"],
      "group_count": 1,
      "decisions": [
        {
          "target": "/admin/help",
          "normalized_path": "/admin/help",
          "allowed": true,
          "matched_rule": {"directive": "allow", "pattern": "/admin/help", "length": 11}
        }
      ]
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
