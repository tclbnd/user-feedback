"""Scan tool output and log chunks for registered secrets and mask them.

Detection/redaction rules follow the repository README and, in turn:

* RFC 4648 section 3.2 (base64 padding), 4 (base64), 5 (base64url),
  8 (base16 / hex) -- encoded token forms, with and without ``=`` padding.
* RFC 3986 section 2.1 (percent-encoding, ``%HH``) -- tokens hidden inside
  callback URLs / header values.
* RFC 8259 -- JSON text is parsed before scanning so only decoded string
  values are inspected; keys, numbers and other types stay untouched.
* RFC 6901 -- JSON Pointer paths (``~`` -> ``~0``, ``/`` -> ``~1``).

Findings carry chunk index, pointer path, offsets, encoding and the split
flag so that every audit conclusion can be reconstructed afterwards.
"""
import base64
import json
import re

KINDS = ("text", "json")
_PRINTABLE_ASCII = re.compile(r"^[\x21-\x7e]+$")  # no whitespace, no controls
_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_PCT_TRIPLE = re.compile(r"%[0-9A-Fa-f]{2}")


class LeakError(ValueError):
    """Input document does not follow the case schema."""


# --------------------------------------------------------------------------
# Needle construction (RFC 4648 / RFC 3986)
# --------------------------------------------------------------------------
def _pct_pattern(byte):
    """Case-insensitive ``%HH`` triplet for one byte (RFC 3986 section 2.1)."""
    classes = []
    for nibble in "{:02X}".format(byte):
        classes.append("[" + nibble + nibble.lower() + "]" if nibble.isalpha() else nibble)
    return "%" + "".join(classes)


def _url_pattern_source(value):
    """Regex source matching ``value`` literally or percent-encoded.

    RFC 3986 section 2.1: any octet may be represented as ``%HH`` and the
    hex digits are case-insensitive, so each input character matches either
    itself (regex-escaped, case-sensitive) or its percent-encoded triplet.
    """
    parts = []
    for ch in value:
        parts.append("(?:" + re.escape(ch) + "|" + _pct_pattern(ord(ch)) + ")")
    return "".join(parts)


def _literal_needles(value):
    """Yield ``(needle, encoding)`` for every encoded form of ``value``."""
    yield _url_pattern_source(value), "url_re"
    raw = value.encode("ascii")
    variants = set()
    std = base64.b64encode(raw).decode("ascii")
    url = base64.urlsafe_b64encode(raw).decode("ascii")
    # RFC 4648 section 3.2: padding is optional for this audit, keep both.
    for token in (std, url, std.rstrip("="), url.rstrip("=")):
        if token not in variants:
            variants.add(token)
            yield token, "base64"
    hexed = raw.hex()
    if hexed not in variants:
        variants.add(hexed)
        yield hexed, "hex"  # RFC 4648 section 8, lowercase form
    upper = hexed.upper()
    if upper not in variants:
        variants.add(upper)
        yield upper, "hex"  # uppercase form


def _build_secret_needles(secrets, placeholders):
    """Map secret id to its needles; placeholder-valued secrets have none.

    Both the full value and the private part behind ``public_prefix`` are
    registered (the prefix alone is public and therefore never scanned).
    """
    placeholder_set = set(placeholders)
    needles = {}
    for sec in secrets:
        sid, value = sec["id"], sec["value"]
        if value in placeholder_set:
            needles[sid] = []
            continue
        targets = [value]
        prefix = sec.get("public_prefix")
        if prefix:
            private = value[len(prefix):]
            if private and private != value:
                targets.append(private)
        seen, items = set(), []
        for target in targets:
            for needle, enc in _literal_needles(target):
                if needle not in seen:
                    seen.add(needle)
                    items.append((needle, enc))
        needles[sid] = items
    return needles


# --------------------------------------------------------------------------
# Scanning
# --------------------------------------------------------------------------
def _iter_plain_url(text, pattern_source):
    """Find every ``(start, end, encoding)`` for the plain/percent form."""
    regex = re.compile(pattern_source)
    pos = 0
    while pos <= len(text):
        match = regex.search(text, pos)
        if match is None:
            return
        start, end = match.span()
        encoding = "url" if _PCT_TRIPLE.search(text, start, end) else "plain"
        yield start, end, encoding
        pos = start + 1  # allow overlaps with other secrets' matches


def _iter_literal(text, needle, encoding):
    pos = text.find(needle)
    while pos >= 0:
        yield pos, pos + len(needle), encoding
        pos = text.find(needle, pos + 1)


def _placeholder_spans(text, placeholders):
    spans = []
    for token in placeholders:
        pos = text.find(token)
        while pos >= 0:
            spans.append((pos, pos + len(token)))
            pos = text.find(token, pos + len(token))
    return spans


def _inside_placeholder(start, end, spans):
    return any(p_start <= start and end <= p_end for p_start, p_end in spans)


def _dedupe_hits(raw_hits):
    """Drop exact duplicates and hits contained in another hit of same id."""
    unique = sorted(set(raw_hits), key=lambda h: (h[0], h[1], h[2], h[3]))
    kept = []
    for hit in unique:
        start, end, sid, _enc = hit
        contained = False
        for other in unique:
            o_start, o_end, o_sid, _ = other
            if o_sid != sid or other == hit:
                continue
            if o_start <= start and end <= o_end and (o_start, o_end) != (start, end):
                contained = True
                break
        if not contained:
            kept.append(hit)
    return kept


def _scan_with_needles(text, needles, placeholders):
    blocked = _placeholder_spans(text, placeholders)
    raw_hits = []
    for sid, items in needles.items():
        for needle, enc in items:
            if enc == "url_re":
                iterator = _iter_plain_url(text, needle)
            else:
                iterator = _iter_literal(text, needle, enc)
            for start, end, real_enc in iterator:
                if not _inside_placeholder(start, end, blocked):
                    raw_hits.append((start, end, sid, real_enc))
    return _dedupe_hits(raw_hits)


def scan(text, secrets, placeholders=None):
    """Return sorted ``(start, end, secret_id, encoding)`` occurrences.

    Covers plain, percent-encoded (RFC 3986), base64/base64url with or
    without ``=`` padding (RFC 4648) and base16 forms of every registered
    value and of its private part. Hits fully inside a placeholder interval
    and hits contained by another hit of the same secret are suppressed.
    """
    placeholders = placeholders or []
    needles = _build_secret_needles(secrets, placeholders)
    return sorted(_scan_with_needles(text, needles, placeholders),
                  key=lambda h: (h[0], h[1], h[2], h[3]))


# --------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------
def _merge_spans(spans):
    """Merge overlapping spans; marker id = earliest start, then longest."""
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: (s[0], -(s[1] - s[0]), s[2]))
    merged = []
    cur_start, cur_end, cur_sid = ordered[0]
    for start, end, sid in ordered[1:]:
        if start <= cur_end:
            if end > cur_end:
                cur_end = end
        else:
            merged.append((cur_start, cur_end, cur_sid))
            cur_start, cur_end, cur_sid = start, end, sid
    merged.append((cur_start, cur_end, cur_sid))
    return merged


def redact(text, spans):
    """Replace (possibly overlapping) spans with ``[REDACTED:<id>]`` markers."""
    out, pos = [], 0
    for start, end, sid in _merge_spans(list(spans)):
        out.append(text[pos:start])
        out.append("[REDACTED:{}]".format(sid))
        pos = end
    out.append(text[pos:])
    return "".join(out)


# --------------------------------------------------------------------------
# JSON traversal (RFC 8259 text, RFC 6901 pointers)
# --------------------------------------------------------------------------
def _escape_pointer(token):
    return token.replace("~", "~0").replace("/", "~1")


def walk_json(node, path, placeholders, needles, findings, index):
    if isinstance(node, str):
        hits = _scan_with_needles(node, needles, placeholders)
        for start, end, sid, enc in hits:
            findings.append({
                "chunk_index": index, "path": path, "start": start, "end": end,
                "secret_id": sid, "encoding": enc, "split": False,
            })
        return redact(node, [(s, e, sid) for s, e, sid, _ in hits])
    if isinstance(node, list):
        return [walk_json(v, f"{path}/{i}", placeholders, needles, findings, index)
                for i, v in enumerate(node)]
    if isinstance(node, dict):
        return {k: walk_json(v, f"{path}/{_escape_pointer(k)}", placeholders,
                             needles, findings, index) for k, v in node.items()}
    return node


# --------------------------------------------------------------------------
# Input validation
# --------------------------------------------------------------------------
def _validate_case(case):
    if not isinstance(case, dict):
        raise LeakError("case must be a JSON object")
    name = case.get("name")
    if not isinstance(name, str) or not name:
        raise LeakError("case needs a non-empty name")

    secrets = case.get("secrets")
    if not isinstance(secrets, list) or not secrets:
        raise LeakError("secrets must be a non-empty list")
    seen_ids, seen_values = set(), set()
    for sec in secrets:
        if not isinstance(sec, dict):
            raise LeakError("each secret must be an object")
        sid = sec.get("id")
        if not isinstance(sid, str) or not _ID_RE.fullmatch(sid):
            raise LeakError("invalid secret id {!r}".format(sid))
        if sid in seen_ids:
            raise LeakError("duplicate secret id {!r}".format(sid))
        seen_ids.add(sid)
        value = sec.get("value")
        if (not isinstance(value, str) or len(value) < 8
                or not _PRINTABLE_ASCII.fullmatch(value)):
            raise LeakError(
                "secret {!r} value must be >=8 printable ASCII chars without whitespace".format(sid))
        if value in seen_values:
            raise LeakError("duplicate secret value for {!r}".format(sid))
        seen_values.add(value)
        prefix = sec.get("public_prefix")
        if prefix is not None:
            if not isinstance(prefix, str) or not prefix or not value.startswith(prefix):
                raise LeakError("public_prefix of {!r} must be a prefix of value".format(sid))
            if len(value) - len(prefix) < 6:
                raise LeakError(
                    "public_prefix of {!r} must leave at least 6 private chars".format(sid))

    placeholders = case.get("placeholders", [])
    if not isinstance(placeholders, list) or any(
            not isinstance(p, str) or not p for p in placeholders):
        raise LeakError("placeholders must be a list of non-empty strings")

    chunks = case.get("chunks")
    if not isinstance(chunks, list) or not chunks:
        raise LeakError("chunks must be a non-empty list")
    seen_index = set()
    for chunk in chunks:
        if not isinstance(chunk, dict):
            raise LeakError("each chunk must be an object")
        idx = chunk.get("index")
        if type(idx) is not int or idx < 0 or idx in seen_index:
            raise LeakError("invalid or duplicate chunk index {!r}".format(idx))
        seen_index.add(idx)
        kind = chunk.get("kind", "text")
        if kind not in KINDS:
            raise LeakError("unknown chunk kind {!r}".format(kind))
        if not isinstance(chunk.get("content"), str):
            raise LeakError("chunk {} content must be a string".format(idx))
    return secrets, placeholders, chunks


def _parse_json_chunk(content, index):
    try:
        node = json.loads(content)  # RFC 8259 parser; rejects BOM/trailing data
    except ValueError as exc:
        raise LeakError("chunk {} is not valid RFC 8259 JSON: {}".format(index, exc)) from exc
    try:  # RFC 8259 only permits escaped unicode, never lone surrogates.
        json.dumps(node, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise LeakError("chunk {} contains unrepresentable unicode: {}".format(index, exc)) from exc
    return node


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def evaluate_case(case):
    secrets, placeholders, chunks = _validate_case(case)
    needles = _build_secret_needles(secrets, placeholders)
    chunks = sorted(chunks, key=lambda c: c["index"])

    findings, out = [], []
    run = []  # consecutive-index text chunks: [(index, content), ...]

    def flush_run():
        if not run:
            return
        offsets, pieces, by_index = [], [], {}
        for idx, content in run:
            offsets.append((idx, len("".join(pieces)), len(content)))
            pieces.append(content)
            by_index[idx] = content
        stream = "".join(pieces)
        hits = _scan_with_needles(stream, needles, placeholders)
        for idx, base, length in offsets:
            spans = []
            for start, end, sid, enc in hits:
                local_start, local_end = max(0, start - base), min(length, end - base)
                if local_start >= local_end:
                    continue
                split = not (start >= base and end <= base + length)
                findings.append({
                    "chunk_index": idx, "path": None, "start": local_start,
                    "end": local_end, "secret_id": sid, "encoding": enc,
                    "split": split,
                })
                spans.append((local_start, local_end, sid))
            out.append({"index": idx, "kind": "text",
                        "content": redact(by_index[idx], spans)})
        run.clear()

    for chunk in chunks:
        idx, kind, content = chunk["index"], chunk.get("kind", "text"), chunk["content"]
        if kind == "text":
            if run and idx != run[-1][0] + 1:
                flush_run()
            run.append((idx, content))
            continue
        flush_run()
        node = _parse_json_chunk(content, idx)
        node = walk_json(node, "", placeholders, needles, findings, idx)
        out.append({"index": idx, "kind": "json",
                    "content": json.dumps(node, ensure_ascii=False, separators=(",", ":"))})
    flush_run()
    out.sort(key=lambda c: c["index"])

    findings.sort(key=lambda f: (f["chunk_index"], f["start"], f["end"],
                                 f["secret_id"], f["path"] or ""))
    leaked = sorted({f["secret_id"] for f in findings})
    return {"name": case["name"], "valid": True, "error": None,
            "leaked": leaked, "findings": findings, "chunks": out}
