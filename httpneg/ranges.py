"""RFC 9110 Section 14 Range arbitration and Section 13.1.5 If-Range.

Also hosts :func:`evaluate_case`, the JSON-fixture entry point used by
``neg_check.py``.
"""
import datetime as _dt
import re

from .negotiate import (
    NegotiationError,
    normalize_headers,
    negotiate_representation,
    parse_content_type,
    raw_header_value,
)


# ---------------------------------------------------------------------------
# HTTP-date (RFC 9110 §5.6.7)
# ---------------------------------------------------------------------------

_MONTHS = {name.lower(): index for index, name in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), start=1)}

# IMF-fixdate:  Sun, 06 Nov 1994 08:49:37 GMT
_IMF_DATE_RE = re.compile(
    r"^[A-Za-z]{3},\s+(\d{2})\s+([A-Za-z]{3})\s+(\d{4})\s+"
    r"(\d{2}):(\d{2}):(\d{2})\s+GMT$",
    re.IGNORECASE,
)
# RFC 850 (obs-date):  Sunday, 06-Nov-94 08:49:37 GMT
_RFC850_DATE_RE = re.compile(
    r"^[A-Za-z]+,\s+(\d{2})-([A-Za-z]{3})-(\d{2})\s+"
    r"(\d{2}):(\d{2}):(\d{2})\s+GMT$",
    re.IGNORECASE,
)
# asctime (obs-date):  Sun Nov  6 08:49:37 1994
_ASCTIME_DATE_RE = re.compile(
    r"^[A-Za-z]{3}\s+([A-Za-z]{3})\s+(\d{1,2})\s+"
    r"(\d{2}):(\d{2}):(\d{2})\s+(\d{4})$",
    re.IGNORECASE,
)


def _utc_timestamp(year, month, day, hour, minute, second):
    """Build a UTC datetime and return its epoch second; None if not a real
    calendar date / time."""
    try:
        moment = _dt.datetime(year, month, day, hour, minute, second,
                              tzinfo=_dt.timezone.utc)
    except ValueError:
        return None
    return int(moment.timestamp())


def parse_http_date(text):
    """Parse any of the three RFC 9110 HTTP-date formats.

    Returns epoch seconds (UTC) as an ``int``, or ``None`` when the text is
    not a well-formed, real calendar HTTP-date.  RFC 850 two-digit years use
    the ``00..69 -> 2000..2069`` / ``70..99 -> 1970..1999`` window.
    """
    if not isinstance(text, str):
        return None
    s = text.strip()
    if not s:
        return None

    m = _IMF_DATE_RE.match(s)
    if m:
        day, month_name, year, hour, minute, second = m.groups()
        month = _MONTHS.get(month_name.lower())
        if month is None:
            return None
        return _utc_timestamp(int(year), month, int(day),
                              int(hour), int(minute), int(second))

    m = _RFC850_DATE_RE.match(s)
    if m:
        day, month_name, yy, hour, minute, second = m.groups()
        month = _MONTHS.get(month_name.lower())
        if month is None:
            return None
        yy = int(yy)
        year = 2000 + yy if yy <= 69 else 1900 + yy
        return _utc_timestamp(year, month, int(day),
                              int(hour), int(minute), int(second))

    m = _ASCTIME_DATE_RE.match(s)
    if m:
        month_name, day, hour, minute, second, year = m.groups()
        month = _MONTHS.get(month_name.lower())
        if month is None:
            return None
        # asctime dates are expressed in GMT.
        return _utc_timestamp(int(year), month, int(day),
                              int(hour), int(minute), int(second))

    return None


# ---------------------------------------------------------------------------
# Entity-tags and If-Range (RFC 9110 §8.8.3, §13.1.5)
# ---------------------------------------------------------------------------

# Optional case-sensitive "W/" weak marker followed by an opaque-tag whose
# characters are etagc (0x21, 0x23-0x7E) plus obs-text.
_ETAG_RE = re.compile(r'^(W/)?"((?:[!#-~]|[\x80-\xff])*)"$')


def parse_etag(text):
    """Parse an entity-tag.

    Returns ``(is_weak, opaque_tag)`` or ``None`` if *text* is not a valid
    entity-tag.  The ``W/`` marker is case-sensitive.
    """
    if not isinstance(text, str):
        return None
    s = text.strip()
    m = _ETAG_RE.fullmatch(s)
    if not m:
        return None
    return (m.group(1) is not None, m.group(2))


def evaluate_if_range(if_range, etag, last_modified):
    """Evaluate an ``If-Range`` validator against the selected resource.

    ``None`` *if_range* is treated as "no validator" (``True``).  ETag
    validators use the RFC 9110 strong comparison function: both the request
    and resource tags must be strong and their opaque tags must match
    character-for-character.  HTTP-date validators must parse and equal the
    resource ``Last-Modified`` timestamp to the exact second.  Anything that
    cannot be proven current returns ``False`` (caller falls back to 200).
    """
    if if_range is None:
        return True
    if not isinstance(if_range, str):
        return False
    s = if_range.strip()
    if not s:
        return False

    request_etag = parse_etag(s)
    if request_etag is not None:
        req_weak, req_tag = request_etag
        resource_etag = parse_etag(etag) if etag is not None else None
        if resource_etag is None:
            return False
        res_weak, res_tag = resource_etag
        return (not req_weak and not res_weak and req_tag == res_tag)

    request_date = parse_http_date(s)
    if request_date is not None:
        if not isinstance(last_modified, str):
            return False
        resource_date = parse_http_date(last_modified)
        if resource_date is None:
            return False
        return request_date == resource_date

    return False


# ---------------------------------------------------------------------------
# Range header parsing and arbitration (RFC 9110 §14)
# ---------------------------------------------------------------------------

# N-M (last optional via the second group) or -N suffix.
_RANGE_SPEC_RE = re.compile(r"^(\d+)-(\d*)$|^-(\d+)$")


def _ignored_range_result():
    return {"status": 200, "multipart": False, "content_range": None,
            "ranges": []}


def parse_range_header(header, total_length, max_ranges=16):
    """Parse and arbitrate a ``Range`` header against ``total_length``.

    Returns the result envelope (without ``if_range_matched``):

    * ``status 200`` with empty ranges when the unit is unsupported, the
      syntax is invalid, the number of specs exceeds ``max_ranges`` or the
      summed raw lengths trip the overlap Range-Bomb guard (full representation
      is served);
    * ``status 416`` with ``content_range "bytes */<total>"`` when no spec is
      satisfiable;
    * ``status 206`` with merged, sorted ranges otherwise.
    """
    ignored = _ignored_range_result()
    if not isinstance(header, str):
        return ignored
    h = header.strip()
    if not h or "=" not in h:
        return ignored

    unit, range_set = h.split("=", 1)
    if unit.strip().lower() != "bytes":
        return ignored  # only the bytes unit is supported

    raw_specs = [p.strip() for p in range_set.split(",")]
    # Empty set or any empty list element makes the whole header malformed.
    if not raw_specs or any(spec == "" for spec in raw_specs):
        return ignored

    parsed_specs = []
    for spec in raw_specs:
        m = _RANGE_SPEC_RE.match(spec)
        if m is None:
            return ignored  # syntactically invalid -> ignore the header
        if m.group(3) is not None:
            parsed_specs.append(("suffix", None, int(m.group(3))))
        elif m.group(2) == "":
            parsed_specs.append(("open", int(m.group(1)), None))
        else:
            parsed_specs.append(("span", int(m.group(1)), int(m.group(2))))

    if isinstance(max_ranges, bool) or not isinstance(max_ranges, int) or max_ranges < 1:
        raise NegotiationError("max_ranges must be an integer >= 1")
    if len(parsed_specs) > max_ranges:
        return ignored  # Range Bomb: too many ranges

    total = total_length if isinstance(total_length, int) and not isinstance(total_length, bool) else None
    if total is None or total < 0:
        raise NegotiationError("resource length must be a non-negative integer")

    intervals = []
    for kind, a, b in parsed_specs:
        if kind == "span":
            first, last = a, b
            if first > last or first >= total:
                continue  # unsatifable (incl. reversed 500-400 / OOB)
            end = min(last, total - 1)  # clamp LAST
            intervals.append([first, end])
        elif kind == "open":
            first = a
            if first >= total:
                continue
            intervals.append([first, total - 1])
        else:  # suffix -SUFFIX
            suffix = b
            if total <= 0 or suffix <= 0:
                continue  # empty resource or -0
            start = max(0, total - suffix)  # clamp suffix into the resource
            intervals.append([start, total - 1])

    if not intervals:
        return {"status": 416, "multipart": False,
                "content_range": f"bytes */{total}", "ranges": []}

    # Overlap Range-Bomb guard: sum of the raw (per-spec, evaluated) lengths
    # must not exceed twice the representation length.
    if sum(end - start + 1 for start, end in intervals) > 2 * total:
        return ignored

    intervals.sort(key=lambda iv: iv[0])
    merged = []
    for start, end in intervals:
        if merged and start <= merged[-1][1] + 1:
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append([start, end])

    ranges = [
        {"start": start, "end": end, "length": end - start + 1,
         "content_range": f"bytes {start}-{end}/{total}"}
        for start, end in merged
    ]
    return {
        "status": 206,
        "multipart": len(ranges) > 1,
        "content_range": ranges[0]["content_range"] if len(ranges) == 1 else None,
        "ranges": ranges,
    }


def evaluate_range(headers, resource, max_ranges=16):
    """Evaluate ``If-Range`` then ``Range`` for one resource representation."""
    if not isinstance(headers, dict):
        raise NegotiationError("headers must be a JSON object")
    if not isinstance(resource, dict):
        raise NegotiationError("resource must be a JSON object")
    normalized = normalize_headers(headers)

    length = resource.get("length")
    if isinstance(length, bool) or not isinstance(length, int) or length < 0:
        raise NegotiationError("resource.length must be a non-negative integer")
    etag = resource.get("etag")
    last_modified = resource.get("last_modified")
    if etag is not None and not isinstance(etag, str):
        raise NegotiationError("resource.etag must be a string")
    if last_modified is not None and not isinstance(last_modified, str):
        raise NegotiationError("resource.last_modified must be a string")
    if isinstance(max_ranges, bool) or not isinstance(max_ranges, int) or max_ranges < 1:
        raise NegotiationError("max_ranges must be an integer >= 1")

    range_header = normalized.get("range")
    range_present = isinstance(range_header, str) and range_header.strip() != ""
    if not range_present:
        return {"status": 200, "if_range_matched": None, "multipart": False,
                "content_range": None, "ranges": []}

    # If-Range is evaluated only for a non-empty Range header.  A multi-valued
    # If-Range (list form) cannot be a single validator and therefore fails.
    raw_if_range = raw_header_value(headers, "If-Range")
    if raw_if_range is None:
        if_range_matched = None
    elif isinstance(raw_if_range, list):
        if_range_matched = False
    else:
        if_range_matched = evaluate_if_range(raw_if_range, etag, last_modified)

    if if_range_matched is False:
        return {"status": 200, "if_range_matched": False, "multipart": False,
                "content_range": None, "ranges": []}

    result = parse_range_header(range_header, length, max_ranges=max_ranges)
    return {"status": result["status"], "if_range_matched": if_range_matched,
            "multipart": result["multipart"],
            "content_range": result["content_range"],
            "ranges": result["ranges"]}


def evaluate_request(request, resource):
    """Dispatch: negotiate a variant, then arbitrate Range/If-Range against
    the selected variant's own validators and length."""
    headers = request.get("headers", {}) if isinstance(request, dict) else {}
    max_ranges = request.get("max_ranges", 16) if isinstance(request, dict) else 16
    variants = resource.get("variants") if isinstance(resource, dict) else None

    neg = negotiate_representation(headers, variants)
    if neg["status"] != 200:
        return {"status": 406, "selected": None, "content_type": None,
                "encoding": None, "language": None, "quality": None,
                "vary": neg["vary"], "etag": None, "if_range_matched": None,
                "multipart": False, "content_range": None, "ranges": []}

    chosen = next(v for v in variants if isinstance(v, dict) and v.get("id") == neg["selected"])
    range_result = evaluate_range(headers, chosen, max_ranges=max_ranges)
    return {
        "status": range_result["status"],
        "selected": neg["selected"],
        "content_type": neg["content_type"],
        "encoding": neg["encoding"],
        "language": neg["language"],
        "quality": neg["quality"],
        "vary": neg["vary"],
        "etag": chosen.get("etag"),
        "if_range_matched": range_result["if_range_matched"],
        "multipart": range_result["multipart"],
        "content_range": range_result["content_range"],
        "ranges": range_result["ranges"],
    }


# ---------------------------------------------------------------------------
# Fixture case evaluation / schema validation
# ---------------------------------------------------------------------------

def _validate_max_ranges(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise NegotiationError("max_ranges must be an integer >= 1")
    return value


def _validate_non_negative_int(value, where):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise NegotiationError(f"{where} must be a non-negative integer")


def _validate_variants(variants, require_length):
    if not isinstance(variants, list) or not variants:
        raise NegotiationError("'variants' must be a non-empty list")
    seen_ids = set()
    for index, variant in enumerate(variants):
        if not isinstance(variant, dict):
            raise NegotiationError(f"variants[{index}] must be an object")
        vid = variant.get("id")
        if not isinstance(vid, str) or not vid.strip():
            raise NegotiationError(f"variants[{index}].id must be a non-empty string")
        if vid in seen_ids:
            raise NegotiationError(f"duplicate variant id: {vid!r}")
        seen_ids.add(vid)

        content_type = variant.get("content_type")
        if not isinstance(content_type, str) or not content_type.strip():
            raise NegotiationError(f"variant {vid!r} requires a concrete content_type string")
        # Strict parse also rejects wildcard media types.
        parse_content_type(content_type)

        encoding = variant.get("encoding", "identity")
        if encoding is None:
            encoding = "identity"
        if not isinstance(encoding, str) or not encoding.strip() \
                or encoding == "*" or not re.match(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$", encoding.strip()):
            raise NegotiationError(
                f"variant {vid!r} encoding must be a token and not '*'")

        language = variant.get("language")
        if language is not None:
            if not isinstance(language, str) or not re.match(
                    r"^[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*$", language.strip()):
                raise NegotiationError(
                    f"variant {vid!r} language must be a BCP 47 tag or null")

        if "length" in variant or require_length:
            if "length" not in variant:
                raise NegotiationError(f"dispatch variant {vid!r} requires an integer length")
            _validate_non_negative_int(variant.get("length"),
                                       f"variant {vid!r} length")
        for field in ("etag", "last_modified"):
            if field in variant and variant.get(field) is not None \
                    and not isinstance(variant.get(field), str):
                raise NegotiationError(f"variant {vid!r}.{field} must be a string")


def _validate_resource(resource):
    if not isinstance(resource, dict):
        raise NegotiationError("range operation requires a 'resource' object")
    _validate_non_negative_int(resource.get("length"), "resource.length")
    for field in ("etag", "last_modified"):
        if field in resource and resource.get(field) is not None \
                and not isinstance(resource.get(field), str):
            raise NegotiationError(f"resource.{field} must be a string")


def evaluate_case(case, default_name="case"):
    """Validate and execute a JSON fixture case; always return a report dict."""
    name = default_name
    try:
        if not isinstance(case, dict):
            raise NegotiationError("case must be a JSON object")
        if isinstance(case.get("name"), str) and case["name"].strip():
            name = case["name"]
        operations = case.get("operations")
        if not isinstance(operations, list) or not operations:
            raise NegotiationError("case must contain a non-empty 'operations' list")

        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise NegotiationError("each operation must be an object")
            kind = op.get("op")
            if kind == "negotiate":
                headers = op.get("headers")
                variants = op.get("variants")
                normalize_headers(headers)
                _validate_variants(variants, require_length=False)
                output = negotiate_representation(headers, variants)
            elif kind == "range":
                headers = op.get("headers")
                resource = op.get("resource")
                max_ranges = _validate_max_ranges(op.get("max_ranges", 16))
                normalize_headers(headers)
                _validate_resource(resource)
                output = evaluate_range(headers, resource, max_ranges=max_ranges)
            elif kind == "dispatch":
                headers = op.get("headers")
                variants = op.get("variants")
                max_ranges = _validate_max_ranges(op.get("max_ranges", 16))
                normalize_headers(headers)
                _validate_variants(variants, require_length=True)
                output = evaluate_request(
                    {"headers": headers, "max_ranges": max_ranges},
                    {"variants": variants},
                )
            else:
                raise NegotiationError(f"unsupported op: {kind!r}")
            results.append({"op": kind, **output})

        return {"name": name, "valid": True, "error": None, "results": results}
    except NegotiationError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
    except Exception as exc:  # safety net: CLI must always emit a JSON report
        return {"name": name, "valid": False,
                "error": f"{type(exc).__name__}: {exc}", "results": []}
