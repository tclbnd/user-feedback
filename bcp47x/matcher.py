"""RFC 4647 language range matching: basic filtering, extended filtering
and lookup, plus the JSON case evaluator used by the CLI.
"""
from .tags import Bcp47Error, parse_tag


# ---------------------------------------------------------------------------
# Range grammar (RFC 4647 section 2.1 / 2.2)
# ---------------------------------------------------------------------------
def _is_range_token(token):
    """1*8 alphanumeric characters (the grammar of a regular range subtag)."""
    if not token or len(token) > 8:
        return False
    return all(
        ("a" <= ch <= "z") or ("0" <= ch <= "9") for ch in token
    )


def _validate_string_list(value, field):
    if not isinstance(value, list):
        raise Bcp47Error("%s must be a list" % field)
    for item in value:
        if not isinstance(item, str):
            raise Bcp47Error("%s entries must be strings" % field)
    return value


def validate_basic_range(rng):
    """Validate a basic language range: '*' or subtags joined by '-'."""
    if not isinstance(rng, str) or not rng:
        raise Bcp47Error("language range must be a non-empty string")
    if rng == "*":
        return
    tokens = rng.lower().split("-")
    if any(not _is_range_token(token) for token in tokens):
        raise Bcp47Error("invalid basic language range %r" % rng)


def validate_extended_range(rng):
    """Validate an extended language range (wildcard subtags allowed).

    RFC 4647 section 2.2: every subtag is either '*' or 1*8alphanum.
    """
    if not isinstance(rng, str) or not rng:
        raise Bcp47Error("language range must be a non-empty string")
    tokens = rng.lower().split("-")
    for token in tokens:
        if token == "*":
            continue
        if not _is_range_token(token):
            raise Bcp47Error("invalid extended language range %r" % rng)


def _validate_tag_list(tags):
    _validate_string_list(tags, "tags")
    for tag in tags:
        result = parse_tag(tag)
        if not result["valid_tag"]:
            raise Bcp47Error("invalid BCP 47 tag %r: %s"
                             % (tag, result["error"]))


# ---------------------------------------------------------------------------
# RFC 4647 section 3.3.1 - basic filtering
# ---------------------------------------------------------------------------
def basic_filter(ranges, tags):
    _validate_string_list(ranges, "ranges")
    for rng in ranges:
        validate_basic_range(rng)
    _validate_tag_list(tags)

    matches = []
    seen = set()
    for rng in ranges:
        rng_lower = rng.lower()
        for tag in tags:
            tag_lower = tag.lower()
            if rng_lower == "*":
                hit = True
            elif tag_lower == rng_lower:
                hit = True
            elif tag_lower.startswith(rng_lower + "-"):
                hit = True
            else:
                hit = False
            if hit and tag_lower not in seen:
                seen.add(tag_lower)
                matches.append(tag)
    return matches


# ---------------------------------------------------------------------------
# RFC 4647 section 3.3.2 - extended filtering
# ---------------------------------------------------------------------------
def _extended_match(range_tokens, tag_tokens):
    """Return True when one extended range matches one parsed tag.

    Implements the RFC 4647 section 3.3.2 algorithm, including wildcard
    skipping and the rule that a one-character (singleton) subtag and all
    following subtags are dropped before matching.
    """
    # RFC 4647 step 2: a singleton subtag in the tag terminates the match
    # region; everything from the singleton onwards is ignored.
    truncated = []
    for token in tag_tokens:
        if len(token) == 1:
            break
        truncated.append(token)

    tag_index = 0
    range_index = 0
    if range_tokens and range_tokens[0] == "*":
        range_index = 1

    while range_index < len(range_tokens):
        range_subtag = range_tokens[range_index]
        if range_subtag == "*":
            range_index += 1
            continue
        # locate the range subtag in the remaining tag subtags
        found = False
        while tag_index < len(truncated):
            if truncated[tag_index] == range_subtag:
                found = True
                tag_index += 1
                break
            tag_index += 1
        if not found:
            return False
        range_index += 1
    return True


def extended_filter(ranges, tags):
    _validate_string_list(ranges, "ranges")
    for rng in ranges:
        validate_extended_range(rng)
    _validate_tag_list(tags)

    matches = []
    seen = set()
    for rng in ranges:
        range_tokens = rng.lower().split("-")
        for tag in tags:
            tag_tokens = tag.lower().split("-")
            if _extended_match(range_tokens, tag_tokens):
                tag_lower = tag.lower()
                if tag_lower not in seen:
                    seen.add(tag_lower)
                    matches.append(tag)
    return matches


# ---------------------------------------------------------------------------
# RFC 4647 section 3.4 - lookup
# ---------------------------------------------------------------------------
def _lookup_candidates(rng_lower):
    """Yield the distinct truncation candidates of a basic range in order.

    Each step removes the last subtag.  A candidate is skipped only when it
    collapses to a lone one-character token (a bare extension/private-use
    marker with no hyphen, e.g. "u" or "x"): RFC 4647 section 3.4 step 2B
    removes such a marker together with the subtag dropped in the same step.
    A marker still attached to earlier subtags (e.g. "zh-cn-x") is a normal
    candidate.
    """
    current = rng_lower
    seen = set()
    while current:
        bare_singleton = ("-" not in current) and len(current) == 1
        if not bare_singleton and current not in seen:
            seen.add(current)
            yield current
        if "-" not in current:
            break
        current = current.rsplit("-", 1)[0]


def lookup_tag(ranges, tags, default=None):
    _validate_string_list(ranges, "ranges")
    for rng in ranges:
        validate_basic_range(rng)
    _validate_tag_list(tags)
    if default is not None:
        default_result = parse_tag(default)
        if not default_result["valid_tag"]:
            raise Bcp47Error("invalid default tag %r: %s"
                             % (default, default_result["error"]))

    tag_map = {}
    for tag in tags:
        # later spellings overwrite earlier ones for the same lowercase key
        tag_map[tag.lower()] = tag

    tried = []
    tried_seen = set()
    for rng in ranges:
        rng_lower = rng.lower()
        if rng_lower == "*":
            # RFC 4647: the wildcard range is skipped during lookup
            if rng_lower not in tried_seen:
                tried_seen.add(rng_lower)
                tried.append(rng_lower)
            continue
        for candidate in _lookup_candidates(rng_lower):
            if candidate not in tried_seen:
                tried_seen.add(candidate)
                tried.append(candidate)
            if candidate in tag_map:
                return {
                    "matched": tag_map[candidate],
                    "used_default": False,
                    "tried": tried,
                }
    return {
        "matched": default,
        "used_default": True,
        "tried": tried,
    }


# ---------------------------------------------------------------------------
# JSON case evaluation
# ---------------------------------------------------------------------------
def evaluate_case(case, default_name="case"):
    name = default_name
    try:
        if not isinstance(case, dict):
            raise Bcp47Error("case must be an object")
        raw_name = case.get("name")
        if isinstance(raw_name, str) and raw_name:
            name = raw_name
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise Bcp47Error("case must contain an operations list")

        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise Bcp47Error("operation must be an object")
            kind = op.get("op")
            if kind == "parse":
                results.append({"op": "parse", **parse_tag(op.get("tag"))})
            elif kind == "basic_filter":
                results.append({
                    "op": "basic_filter",
                    "matches": basic_filter(op["ranges"], op["tags"]),
                })
            elif kind == "extended_filter":
                results.append({
                    "op": "extended_filter",
                    "matches": extended_filter(op["ranges"], op["tags"]),
                })
            elif kind == "lookup":
                results.append({
                    "op": "lookup",
                    **lookup_tag(
                        op["ranges"], op["tags"], op.get("default")
                    ),
                })
            else:
                raise Bcp47Error("unsupported op: %r" % (kind,))
        return {"name": name, "valid": True, "error": None, "results": results}
    except Exception as exc:
        return {
            "name": name,
            "valid": False,
            "error": str(exc),
            "results": [],
        }
