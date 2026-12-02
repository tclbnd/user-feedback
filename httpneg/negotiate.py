"""RFC 9110 Section 12 content negotiation engine.

Implements strict parsing and arbitration for ``Accept`` (12.5.1),
``Accept-Encoding`` (12.5.3) and ``Accept-Language`` (12.5.4), including
strict qvalue grammar (12.4.2), media-parameter specificity and the
implicit ``identity`` coding fallback.
"""
import re


class NegotiationError(ValueError):
    """Raised on invalid input cases, headers, variants, or resources."""


# ---------------------------------------------------------------------------
# Grammar constants (RFC 9110 / RFC 4647 simplified language tags)
# ---------------------------------------------------------------------------

# qvalue = ("0" [ "." 0*3DIGIT ]) / ("1" [ "." 0*3("0") ])
_QVALUE_RE = re.compile(r"^(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)$")

# BCP 47-ish sequence accepted by this engine: 1-8 alpha leading subtag,
# then 1-8 alphanumeric subtags.  A bare "*" is handled separately.
_TAG_RE = re.compile(r"^[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*$")

# RFC 9110 token = 1*tchar
_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


# ---------------------------------------------------------------------------
# Header handling
# ---------------------------------------------------------------------------

def normalize_headers(headers):
    """Validate a headers mapping and return a lowercase-keyed string map.

    Values may be ``str`` or ``list[str]`` (joined with ``", "``).  Two keys
    that differ only by case are a schema error (NegotiationError).
    """
    if not isinstance(headers, dict):
        raise NegotiationError("headers must be a JSON object")
    normalized = {}
    for key, value in headers.items():
        if not isinstance(key, str):
            raise NegotiationError("header names must be strings")
        lk = key.lower()
        if lk in normalized:
            raise NegotiationError(
                f"duplicate header name differing only by case: {key!r}")
        if isinstance(value, str):
            normalized[lk] = value
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            normalized[lk] = ", ".join(value)
        else:
            raise NegotiationError(
                f"header {key!r} must be a string or a list of strings")
    return normalized


def raw_header_value(headers, name):
    """Return the raw value (str/list/None) of a case-insensitive header."""
    if not isinstance(headers, dict):
        return None
    target = name.lower()
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == target:
            return value
    return None


def _get_header(headers, name):
    """Case-insensitive header lookup with list joining (legacy helper)."""
    target = name.lower()
    if isinstance(headers, dict):
        if target in headers and isinstance(headers[target], str):
            return headers[target]
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == target:
                if isinstance(value, list):
                    return ", ".join(v for v in value if isinstance(v, str))
                return value if isinstance(value, str) else None
    return None


# ---------------------------------------------------------------------------
# Low-level parsing helpers
# ---------------------------------------------------------------------------

def parse_qvalue(text):
    """Parse a strict RFC 9110 qvalue; return float or ``None`` when invalid."""
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not _QVALUE_RE.match(stripped):
        return None
    try:
        return float(stripped)
    except ValueError:  # pragma: no cover - regex guarantees parseability
        return None


def _split_top_level(text, delimiter):
    """Split on *delimiter* outside double-quoted strings.

    Quoted-pair escapes (``\\x``) are honored so quoted parameter values may
    contain the delimiter (e.g. ``profile="v1,v2"``).
    """
    parts = []
    buf = []
    in_quotes = False
    escaped = False
    for ch in text:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\":
            buf.append(ch)
            escaped = True
            continue
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
            continue
        if ch == delimiter and not in_quotes:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    parts.append("".join(buf))
    return parts


def _split_param(part):
    """Split a ``name=value`` parameter fragment into ``(name_lower, value)``.

    A bare token yields ``(name_lower, None)``.
    """
    if "=" in part:
        name, value = part.split("=", 1)
        return name.strip().lower(), value.strip()
    return part.strip().lower(), None


def _decode_parameter_value(value):
    """Decode a parameter value: strip a surrounding quoted-string and
    process quoted-pair escapes.  Returns the decoded string."""
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        inner = value[1:-1]
        out = []
        escaped = False
        for ch in inner:
            if escaped:
                out.append(ch)
                escaped = False
            elif ch == "\\":
                escaped = True
            else:
                out.append(ch)
        return "".join(out)
    return value


def _parse_media_range(token):
    """Parse a media range / media type token.

    Returns ``(type, subtype)`` lower-cased, or ``None`` when the syntax is
    invalid.  ``*/subtype`` (wildcard type with concrete subtype) is invalid.
    """
    if not isinstance(token, str) or "/" not in token:
        return None
    mtype, msubtype = token.split("/", 1)
    mtype = mtype.strip().lower()
    msubtype = msubtype.strip().lower()
    if not mtype or not msubtype:
        return None
    if not _TOKEN_RE.match(mtype) or not _TOKEN_RE.match(msubtype):
        return None
    if mtype == "*" and msubtype != "*":
        return None
    return mtype, msubtype


def parse_content_type(content_type):
    """Parse a variant ``Content-Type`` value into structured form.

    Raises :class:`NegotiationError` for malformed or wildcard content types.
    """
    if not isinstance(content_type, str) or not content_type.strip():
        raise NegotiationError("content_type must be a non-empty string")
    parts = [p.strip() for p in _split_top_level(content_type, ";") if p.strip()]
    if not parts:
        raise NegotiationError(f"invalid content_type: {content_type!r}")
    media = _parse_media_range(parts[0])
    if media is None:
        raise NegotiationError(f"invalid content_type: {content_type!r}")
    mtype, msubtype = media
    if mtype == "*" or msubtype == "*":
        raise NegotiationError(
            f"variant content_type must be concrete, got {content_type!r}")
    params = {}
    for part in parts[1:]:
        name, value = _split_param(part)
        if value is None or not name:
            raise NegotiationError(f"malformed content_type parameter: {part!r}")
        if name in params:
            raise NegotiationError(
                f"duplicate content_type parameter {name!r} in {content_type!r}")
        params[name] = _decode_parameter_value(value)
    return {"type": mtype, "subtype": msubtype, "params": params}


def _parse_weighted_entries(header, first_label, validate_first):
    """Shared parser for comma-separated weighted header entries.

    *first_label* is the key used for the leading token (``media``/``coding``
    /``tag``).  *validate_first* maps the leading token to a normalized value
    or returns ``None`` to reject the entry.

    Returns a list of dicts with the leading value under ``first_label`` and
    ``q``.  Entries with an invalid qvalue, duplicate ``q`` or malformed
    syntax are skipped.
    """
    if header is None:
        return None  # signal: header absent
    if not header.strip():
        return []  # present but OWS-only
    entries = []
    for raw_entry in _split_top_level(header, ","):
        entry = raw_entry.strip()
        if not entry:
            continue
        fragments = [p.strip() for p in _split_top_level(entry, ";") if p.strip()]
        if not fragments:
            continue
        first = validate_first(fragments[0])
        if first is None:
            continue
        q = 1.0
        q_seen = False
        valid = True
        for fragment in fragments[1:]:
            name, value = _split_param(fragment)
            if name == "q":
                if q_seen:
                    valid = False  # duplicate q
                    break
                qv = parse_qvalue(value)
                if qv is None:
                    valid = False  # invalid qvalue (including missing value)
                    break
                q = qv
                q_seen = True
            # Other parameters are handled by the specialized parsers; the
            # generic parser only enforces q grammar/duplicates.
        if valid:
            entries.append({first_label: first, "q": q})
    return entries


# ---------------------------------------------------------------------------
# Accept (RFC 9110 12.5.1)
# ---------------------------------------------------------------------------

def parse_accept(header):
    """Parse an ``Accept`` header into media-range descriptors.

    Each descriptor has ``type``, ``subtype``, ``params`` (media parameters
    appearing before ``q``), ``q``, ``type_rank`` (2 exact, 1 ``type/*``,
    0 ``*/*``) and ``param_count``.  Missing/OWS-only header yields ``*/*``
    at q=1.0.
    """
    if header is None or not header.strip():
        return [{"type": "*", "subtype": "*", "params": {}, "q": 1.0,
                 "type_rank": 0, "param_count": 0}]
    ranges = []
    for raw_entry in _split_top_level(header, ","):
        entry = raw_entry.strip()
        if not entry:
            continue
        fragments = [p.strip() for p in _split_top_level(entry, ";") if p.strip()]
        if not fragments:
            continue
        media = _parse_media_range(fragments[0])
        if media is None:
            continue  # e.g. */subtype or malformed media range
        mtype, msubtype = media
        params = {}
        q = 1.0
        q_seen = False
        valid = True
        for fragment in fragments[1:]:
            name, value = _split_param(fragment)
            if name == "q":
                if q_seen:
                    valid = False
                    break
                qv = parse_qvalue(value)
                if qv is None:
                    valid = False
                    break
                q = qv
                q_seen = True
                continue
            if not q_seen:
                # Parameters before q are media-type parameters.
                if value is None or not name or name in params:
                    valid = False  # malformed or duplicate media parameter
                    break
                params[name] = _decode_parameter_value(value)
            # Parameters after q are accept-extensions and ignored.
        if not valid:
            continue
        if mtype != "*" and msubtype != "*":
            type_rank = 2
        elif mtype != "*" and msubtype == "*":
            type_rank = 1
        else:
            type_rank = 0
        ranges.append({
            "type": mtype,
            "subtype": msubtype,
            "params": params,
            "q": q,
            "type_rank": type_rank,
            "param_count": len(params),
        })
    return ranges


def _accept_range_matches(rng, variant_type, variant_subtype, variant_params):
    if not (rng["type"] == "*" or rng["type"] == variant_type):
        return False
    if not (rng["subtype"] == "*" or rng["subtype"] == variant_subtype):
        return False
    # Every media parameter carried by the range is a constraint that the
    # variant must satisfy; extra variant parameters are allowed.
    for name, range_value in rng["params"].items():
        if name not in variant_params:
            return False
        variant_value = variant_params[name]
        if name == "charset":
            if range_value.lower() != variant_value.lower():
                return False
        elif range_value != variant_value:
            return False
    return True


def _accept_quality(accept_ranges, variant):
    """Return ``(q, specificity_tuple)`` for one variant."""
    matches = [r for r in accept_ranges
               if _accept_range_matches(r, variant["type"],
                                        variant["subtype"], variant["params"])]
    if not matches:
        return 0.0, (0, 0)
    top_spec = max((r["type_rank"], r["param_count"]) for r in matches)
    top = [r for r in matches if (r["type_rank"], r["param_count"]) == top_spec]
    return max(r["q"] for r in top), top_spec


# ---------------------------------------------------------------------------
# Accept-Encoding (RFC 9110 12.5.3)
# ---------------------------------------------------------------------------

def _validate_coding(token):
    if token == "*":
        return "*"
    if _TOKEN_RE.match(token):
        return token.lower()
    return None


def parse_accept_encoding(header):
    """Parse ``Accept-Encoding`` into ``[{"coding", "q"}]``.

    Missing header yields the implicit ``*`` at q=1.0 (all codings accepted).
    A present OWS-only header yields an empty list; callers apply the
    ``identity``-only rule (q=1.0 for identity).  Invalid entries are skipped.
    """
    if header is None:
        return [{"coding": "*", "q": 1.0}]
    if not header.strip():
        return []
    return _parse_weighted_entries(header, "coding", _validate_coding) or []


def _encoding_quality(enc_entries, empty_header, coding):
    """Return ``(q, spec_rank)`` for a variant content coding.

    spec_rank: 2 = exact coding match, 1 = ``*`` range, 0 = implicit identity
    fallback (q=0.001).
    """
    coding = coding.lower()
    if empty_header:
        return (1.0, 2) if coding == "identity" else (0.0, 0)
    exact = [e for e in enc_entries if e["coding"] == coding]
    if exact:
        return max(e["q"] for e in exact), 2
    wildcard = [e for e in enc_entries if e["coding"] == "*"]
    if wildcard:
        return max(e["q"] for e in wildcard), 1
    # No exact coding and no "*": identity stays implicitly acceptable at the
    # RFC-defined fallback quality; other codings are rejected.
    if coding == "identity":
        return 0.001, 0
    return 0.0, 0


# ---------------------------------------------------------------------------
# Accept-Language (RFC 9110 12.5.4 + RFC 4647 filtering)
# ---------------------------------------------------------------------------

def _validate_language_range(token):
    if token == "*":
        return "*"
    if _TAG_RE.match(token):
        return token.lower()
    return None


def parse_accept_language(header):
    """Parse ``Accept-Language`` into ``[{"tag", "q", "subtags"}]``.

    Missing/OWS-only header yields ``*`` at q=1.0 (every variant accepted).
    Range tags are lower-cased; ``subtags`` is the number of hyphen-separated
    subtags (0 for ``*``).  Invalid entries are skipped.
    """
    if header is None or not header.strip():
        return [{"tag": "*", "q": 1.0, "subtags": 0}]
    entries = _parse_weighted_entries(header, "tag", _validate_language_range) or []
    for entry in entries:
        entry["subtags"] = 0 if entry["tag"] == "*" else len(entry["tag"].split("-"))
    return entries


def _language_range_matches(range_tag, variant_tag_lower):
    """RFC 4647 subtag-boundary prefix matching.

    ``R`` matches ``L`` iff ``R == "*"``, ``L == R`` or ``L`` starts with
    ``R + "-"``.  This never matches a partial subtag (``zh-Ha`` vs
    ``zh-Hans``) nor a longer range against a shorter tag.
    """
    if range_tag == "*":
        return True
    if variant_tag_lower is None:
        return False
    if variant_tag_lower == range_tag:
        return True
    return variant_tag_lower.startswith(range_tag + "-")


def _language_quality(lang_ranges, variant_language):
    """Return ``(q, matched_subtag_count)`` for one variant language."""
    matches = [r for r in lang_ranges
               if _language_range_matches(r["tag"], variant_language)]
    if not matches:
        return 0.0, 0
    top_subtags = max(r["subtags"] for r in matches)
    top = [r for r in matches if r["subtags"] == top_subtags]
    return max(r["q"] for r in top), top_subtags


# ---------------------------------------------------------------------------
# Variant selection
# ---------------------------------------------------------------------------

def _variant_dimension_keys(variants, parsed):
    accept_keys = []
    enc_keys = []
    lang_keys = []
    for var, pv in zip(variants, parsed):
        accept_keys.append((pv["type"], pv["subtype"],
                            tuple(sorted(pv["params"].items()))))
        enc = var.get("encoding", "identity")
        enc_keys.append((enc if isinstance(enc, str) and enc.strip() else "identity").strip().lower())
        lang = var.get("language")
        lang_keys.append(lang.strip().lower() if isinstance(lang, str) and lang.strip() else None)
    return accept_keys, enc_keys, lang_keys


def _compute_vary(normalized_headers, variants, parsed):
    """Canonical Vary list: a dimension is listed when the request carried the
    corresponding header OR the variants differ along that dimension."""
    accept_keys, enc_keys, lang_keys = _variant_dimension_keys(variants, parsed)
    vary = []
    if "accept" in normalized_headers or len(set(accept_keys)) > 1:
        vary.append("Accept")
    if "accept-encoding" in normalized_headers or len(set(enc_keys)) > 1:
        vary.append("Accept-Encoding")
    if "accept-language" in normalized_headers or len(set(lang_keys)) > 1:
        vary.append("Accept-Language")
    return vary


def negotiate_representation(headers, variants):
    """Run content negotiation and return the selection result dict."""
    normalized = normalize_headers(headers)
    if not isinstance(variants, list) or not variants:
        raise NegotiationError("headers dict and non-empty variants list are required")

    accept_h = normalized.get("accept")
    encoding_h = normalized.get("accept-encoding")
    language_h = normalized.get("accept-language")

    accept_ranges = parse_accept(accept_h)
    encoding_empty = encoding_h is not None and not encoding_h.strip()
    encoding_ranges = [] if encoding_empty else parse_accept_encoding(encoding_h)
    language_ranges = parse_accept_language(language_h)

    parsed_variants = []
    for var in variants:
        if not isinstance(var, dict):
            raise NegotiationError("each variant must be an object")
        parsed_variants.append(parse_content_type(var.get("content_type")))

    vary = _compute_vary(normalized, variants, parsed_variants)

    records = []
    for idx, (var, media) in enumerate(zip(variants, parsed_variants)):
        vid = var.get("id")
        encoding_value = var.get("encoding", "identity")
        if not isinstance(encoding_value, str) or not encoding_value.strip():
            encoding = "identity"
        else:
            encoding = encoding_value.strip().lower()
        language_value = var.get("language")
        if isinstance(language_value, str) and language_value.strip():
            language_norm = language_value.strip().lower()
            language_out = language_value.strip()
        else:
            language_norm = None
            language_out = None

        qa, accept_spec = _accept_quality(accept_ranges, media)
        qe, encoding_spec = _encoding_quality(
            encoding_ranges, encoding_empty, encoding)
        ql, language_spec = _language_quality(language_ranges, language_norm)

        explicit_encoding = 1 if (
            isinstance(var.get("encoding"), str) and var["encoding"].strip()) else 0

        if qa > 0.0 and qe > 0.0 and ql > 0.0:
            combined = round(qa * qe * ql, 9)
            records.append({
                "idx": idx,
                "id": vid,
                "content_type": str(var.get("content_type")).strip(),
                "encoding": encoding,
                "language": language_out,
                "qa": qa,
                "qe": qe,
                "ql": ql,
                "combined": combined,
                "explicit_encoding": explicit_encoding,
                "accept_spec": accept_spec,
                "encoding_spec": encoding_spec,
                "language_spec": language_spec,
            })

    if not records:
        return {"status": 406, "selected": None, "content_type": None,
                "encoding": None, "language": None, "quality": None,
                "vary": vary}

    # Descending lexicographic ranking, ascending input index as final tie-break.
    best = max(
        records,
        key=lambda r: (r["combined"], r["qa"], r["qe"], r["explicit_encoding"],
                       r["ql"], r["accept_spec"], r["encoding_spec"],
                       r["language_spec"], -r["idx"]),
    )
    return {
        "status": 200,
        "selected": best["id"],
        "content_type": best["content_type"],
        "encoding": best["encoding"],
        "language": best["language"],
        "quality": {
            "accept": round(best["qa"], 3),
            "encoding": round(best["qe"], 3),
            "language": round(best["ql"], 3),
            "combined": best["combined"],
        },
        "vary": vary,
    }
