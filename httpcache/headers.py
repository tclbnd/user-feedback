"""RFC 9110/9111 header parsing helpers (HTTP-date, Cache-Control, ETag, Vary)."""
import re
from datetime import datetime, timezone


class CacheError(ValueError):
    """Raised on cache evaluation errors."""


_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_DELTA_RE = re.compile(r"^[0-9]+$")
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_WEEKDAYS_ABBR = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
_WEEKDAYS_FULL = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}


# ---------------------------------------------------------------------------
# HTTP-date (RFC 9110 §5.6.7): IMF-fixdate, RFC 850, asctime
# ---------------------------------------------------------------------------

def _to_timestamp(year, month, day, hh, mm, ss, raw):
    try:
        dt = datetime(year, month, day, hh, mm, ss, tzinfo=timezone.utc)
    except ValueError as exc:
        raise CacheError(f"invalid HTTP-date: {raw!r}") from exc
    return int(dt.timestamp())


def parse_http_date(raw):
    if not isinstance(raw, str):
        raise CacheError("HTTP-date must be a string")
    s = raw.strip()
    m = re.match(r"^([A-Za-z]{3}), (\d{2}) ([A-Za-z]{3}) (\d{4}) (\d{2}):(\d{2}):(\d{2}) GMT$", s)
    if m and m.group(1).lower() in _WEEKDAYS_ABBR and m.group(3).lower() in _MONTHS:
        return _to_timestamp(int(m.group(4)), _MONTHS[m.group(3).lower()], int(m.group(2)),
                             int(m.group(5)), int(m.group(6)), int(m.group(7)), raw)
    m = re.match(r"^([A-Za-z]+), (\d{2})-([A-Za-z]{3})-(\d{2}) (\d{2}):(\d{2}):(\d{2}) GMT$", s)
    if m and m.group(1).lower() in _WEEKDAYS_FULL and m.group(3).lower() in _MONTHS:
        yy = int(m.group(4))
        year = 2000 + yy if yy <= 69 else 1900 + yy
        return _to_timestamp(year, _MONTHS[m.group(3).lower()], int(m.group(2)),
                             int(m.group(5)), int(m.group(6)), int(m.group(7)), raw)
    m = re.match(r"^([A-Za-z]{3}) ([A-Za-z]{3}) {1,2}(\d{1,2}) (\d{2}):(\d{2}):(\d{2}) (\d{4})$", s)
    if m and m.group(1).lower() in _WEEKDAYS_ABBR and m.group(2).lower() in _MONTHS:
        return _to_timestamp(int(m.group(7)), _MONTHS[m.group(2).lower()], int(m.group(3)),
                             int(m.group(4)), int(m.group(5)), int(m.group(6)), raw)
    raise CacheError(f"unsupported HTTP-date: {raw!r}")


# ---------------------------------------------------------------------------
# Quote-aware list splitting / quoted-string handling
# ---------------------------------------------------------------------------

def _split_list(text):
    """Split a comma list, honoring quoted strings and backslash escapes."""
    items, buf = [], []
    in_quotes = False
    i = 0
    while i < len(text):
        ch = text[i]
        if in_quotes:
            if ch == "\\":
                if i + 1 >= len(text):
                    raise CacheError("unterminated escape in quoted-string")
                buf.append(ch)
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_quotes = False
            buf.append(ch)
            i += 1
        else:
            if ch == '"':
                in_quotes = True
                buf.append(ch)
            elif ch == ",":
                items.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
            i += 1
    if in_quotes:
        raise CacheError("unclosed quoted-string")
    items.append("".join(buf))
    return items


def _unquote(value):
    if len(value) < 2 or not value.endswith('"'):
        raise CacheError("unclosed quoted-string")
    inner = value[1:-1]
    out = []
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch == "\\":
            nxt = inner[i + 1] if i + 1 < len(inner) else None
            if nxt not in ('"', "\\"):
                raise CacheError("invalid quoted-pair escape")
            out.append(nxt)
            i += 2
        elif ch == '"':
            raise CacheError("unexpected quote inside quoted-string")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


# ---------------------------------------------------------------------------
# Cache-Control (RFC 9111 §5.2)
# ---------------------------------------------------------------------------

_MIN_NUMERIC = {"max-age", "s-maxage", "stale-while-revalidate"}


def _iter_directive_items(value):
    if isinstance(value, list):
        texts = value
    elif isinstance(value, str):
        texts = [value]
    else:
        raise CacheError("Cache-Control value must be a string or list of strings")
    items = []
    for text in texts:
        if not isinstance(text, str):
            raise CacheError("Cache-Control value must be a string or list of strings")
        items.extend(_split_list(text))
    return items


def parse_cache_control(value):
    if value is None:
        raise CacheError("Cache-Control value is required")
    out = {}
    for item in _iter_directive_items(value):
        item = item.strip()
        if not item:
            continue
        if "=" in item:
            name, _, raw_val = item.partition("=")
            name = name.strip().lower()
            raw_val = raw_val.strip()
            if not name or not _TOKEN_RE.match(name):
                raise CacheError(f"invalid directive name: {name!r}")
            if not raw_val:
                raise CacheError(f"missing value for directive: {name}")
            if raw_val.startswith('"'):
                val = _unquote(raw_val)
            else:
                if not _TOKEN_RE.match(raw_val):
                    raise CacheError(f"invalid token value for directive: {name}")
                val = raw_val
        else:
            name = item.lower()
            if not _TOKEN_RE.match(name):
                raise CacheError(f"invalid directive name: {name!r}")
            val = True

        if name in _MIN_NUMERIC or name in ("min-fresh", "max-stale"):
            if name == "max-stale" and val is True:
                num = "any"
            else:
                if val is True or not _DELTA_RE.match(val):
                    raise CacheError(f"invalid delta-seconds for {name}: {val!r}")
                num = int(val)
            if name == "min-fresh":
                out[name] = num if name not in out else max(out[name], num)
            elif name == "max-stale":
                if name not in out:
                    out[name] = num
                else:
                    cur = out[name]
                    if cur == "any":
                        out[name] = num
                    elif num != "any":
                        out[name] = min(cur, num)
            else:
                out[name] = num if name not in out else min(out[name], num)
        elif name in ("no-cache", "private"):
            if val is True:
                out[name] = True
            else:
                fields = []
                for f in val.split(","):
                    f = f.strip().lower()
                    if not f:
                        continue
                    if not _TOKEN_RE.match(f):
                        raise CacheError(f"invalid field name in {name}: {f!r}")
                    fields.append(f)
                if out.get(name) is True:
                    continue
                merged = set(out.get(name) or []) | set(fields)
                out[name] = sorted(merged)
        else:
            out[name] = val  # extension / boolean directives: last wins
    return {k: out[k] for k in sorted(out)}


# ---------------------------------------------------------------------------
# ETag (RFC 9110 §8.8.3)
# ---------------------------------------------------------------------------

def parse_etag(raw):
    if not isinstance(raw, str):
        raise CacheError("ETag must be a string")
    s = raw.strip()
    weak = False
    if s.startswith("W/"):
        weak = True
        s = s[2:]
    if len(s) < 2 or not s.startswith('"') or not s.endswith('"'):
        raise CacheError(f"invalid ETag: {raw!r}")
    tag = s[1:-1]
    for ch in tag:
        o = ord(ch)
        if not (o == 0x21 or 0x23 <= o <= 0x7E or 0x80 <= o <= 0xFF):
            raise CacheError(f"invalid character in ETag: {raw!r}")
    return (weak, tag)


def compare_etag(etag_a, etag_b, strong=True):
    a = parse_etag(etag_a) if isinstance(etag_a, str) else etag_a
    b = parse_etag(etag_b) if isinstance(etag_b, str) else etag_b
    if strong and (a[0] or b[0]):
        return False
    return a[1] == b[1]


def parse_etag_list(value):
    """Parse If-Match / If-None-Match into ['*'] or a list of (weak, tag) tuples."""
    if isinstance(value, list):
        texts = value
    elif isinstance(value, str):
        texts = [value]
    else:
        raise CacheError("ETag list must be a string or list of strings")
    items = []
    for text in texts:
        if not isinstance(text, str):
            raise CacheError("ETag list must contain strings")
        items.extend(_split_list(text))
    tags = [p.strip() for p in items]
    tags = [t for t in tags if t]
    if not tags:
        raise CacheError("empty ETag list")
    if "*" in tags:
        if len(tags) > 1:
            raise CacheError("cannot mix '*' with entity-tags")
        return ["*"]
    return [parse_etag(t) for t in tags]


# ---------------------------------------------------------------------------
# Vary (RFC 9111 §4.1)
# ---------------------------------------------------------------------------

def _get_header(headers, name):
    if not isinstance(headers, dict):
        return None
    lname = name.lower()
    for k, v in headers.items():
        if isinstance(k, str) and k.lower() == lname:
            return v
    return None


def _normalize_field_value(value):
    if isinstance(value, list):
        value = ", ".join(value)
    value = re.sub(r"[ \t]+", " ", value.strip())  # OWS collapse
    value = re.sub(r" ?, ?", ", ", value)          # comma-spacing normalization
    return value.strip()


def match_vary(stored_request_headers, request_headers, response_headers):
    vary_raw = _get_header(response_headers, "vary")
    seen = set()
    fields = []
    if vary_raw is not None:
        values = vary_raw if isinstance(vary_raw, list) else [vary_raw]
        for v in values:
            if not isinstance(v, str):
                raise CacheError("Vary value must be a string or list of strings")
            for part in v.split(","):
                f = part.strip().lower()
                if f and f not in seen:
                    seen.add(f)
                    fields.append(f)
    fields.sort()
    if "*" in fields:
        return {"vary_fields": fields, "vary_match": False, "vary_mismatched_fields": ["*"]}
    mismatched = []
    for f in fields:
        sv = _get_header(stored_request_headers, f)
        rv = _get_header(request_headers, f)
        sn = _normalize_field_value(sv) if sv is not None else None
        rn = _normalize_field_value(rv) if rv is not None else None
        if sn != rn:
            mismatched.append(f)
    return {"vary_fields": fields, "vary_match": not mismatched, "vary_mismatched_fields": mismatched}
