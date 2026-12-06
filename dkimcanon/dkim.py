"""RFC 6376 DKIM tag-value parsing, header/body canonicalization and
signing-input construction.

Implements the subset of RFC 6376 (DKIM) needed by the verification
pipeline:

* Tag-Value list parsing (RFC 6376 Sec. 3.2 / 3.5) with FWS unfolding,
  syntax checks and duplicate-tag detection.
* ``simple`` / ``relaxed`` body canonicalization (Sec. 3.4.3 / 3.4.4)
  including empty-body and trailing-empty-line handling plus ``l=``
  octet truncation and ``BODY_LENGTH_EXCEEDED`` detection.
* ``simple`` / ``relaxed`` header canonicalization (Sec. 3.4.1 / 3.4.2),
  RFC 6376 same-name header selection driven by ``h=`` (Sec. 5.4.2) and
  signing-input construction with a surgically emptied ``b=`` tag
  (Sec. 3.4.2 / 3.7).

Only the Python standard library is used.
"""

import base64
import hashlib
import re

# ---------------------------------------------------------------------------
# Error codes (see README.md output contract)
# ---------------------------------------------------------------------------

SYNTAX_ERROR = "SYNTAX_ERROR"
DUPLICATE_TAG = "DUPLICATE_TAG"
INVALID_DKIM_HEADER = "INVALID_DKIM_HEADER"
BODY_LENGTH_EXCEEDED = "BODY_LENGTH_EXCEEDED"

# ---------------------------------------------------------------------------
# RFC 6376 grammar helpers
# ---------------------------------------------------------------------------

# tag-name = ALPHA *( ALPHA / DIGIT )
_TAG_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")

# FWS = CRLF 1*WSP  (WSP = SP / HTAB).  A folded line break plus its
# indentation whitespace.
_FWS_RE = re.compile(r"\r\n[ \t]+")

# A run of inline whitespace (spaces / horizontal tabs).
_WSP_RUN_RE = re.compile(r"[ \t]+")

# l= is a plain non-negative decimal octet count.
_DIGITS_RE = re.compile(r"^[0-9]+$")

HEADER_ALGORITHMS = ("simple", "relaxed")
SUPPORTED_SIGNATURE_ALGORITHMS = ("rsa-sha256", "ed25519-sha256")

# Required DKIM-Signature tags (RFC 6376 Sec. 3.5; README contract).
REQUIRED_TAGS = ("v", "a", "b", "bh", "d", "h", "s")


def _unfold_fws(text):
    """Unfold FWS for a *header value*: ``CRLF WSP...`` -> one SP.

    This is the folding step of relaxed header/body canonicalization
    (RFC 6376 Sec. 3.4.2 / 3.4.4); the following WSP-collapse step makes
    the exact replacement width immaterial.
    """
    return _FWS_RE.sub(" ", text)


def _normalize_tag_value(raw):
    """Normalize a parsed tag value.

    Tag values are tokens / colon lists rather than free text, so folding
    whitespace is removed entirely (a folded ``b=`` base64 value must
    rejoin without an embedded space), remaining WSP runs are collapsed and
    surrounding whitespace is trimmed.
    """
    value = _FWS_RE.sub("", raw)
    value = _WSP_RUN_RE.sub(" ", value)
    return value.strip(" \t\r\n")


def _parse_error(error_code):
    return {
        "op": "parse_tag_list",
        "ok": False,
        "error_code": error_code,
        "tags": None,
    }


def _canon_body_error(error_code):
    return {
        "op": "canon_body",
        "ok": False,
        "error_code": error_code,
        "canonical_body": None,
        "body_hash_b64": None,
    }


def _build_error(error_code):
    return {
        "op": "build_signing_input",
        "ok": False,
        "error_code": error_code,
        "header_algo": None,
        "body_algo": None,
        "body_hash_b64": None,
        "body_hash_match": None,
        "signing_input": None,
        "signing_sha256_hex": None,
    }


# ---------------------------------------------------------------------------
# Tag-Value list parsing (RFC 6376 Sec. 3.2 & 3.5)
# ---------------------------------------------------------------------------

def parse_tag_list(value):
    """Parse a DKIM-Signature tag-value list.

    Returns the contract dict.  On a malformed list ``ok`` is False with
    ``error_code`` ``SYNTAX_ERROR``; a repeated tag yields
    ``DUPLICATE_TAG``.  Tag names are lower-cased; values have FWS and
    surrounding whitespace removed.
    """
    if not isinstance(value, str):
        return _parse_error(SYNTAX_ERROR)

    tags = {}
    # ';' is the tag-list separator and is not legal inside a tag-value.
    for segment in value.split(";"):
        if not segment.strip():
            # Empty segments are tolerated (leading/trailing ';', and the
            # whitespace-only fragment left by a fold after ';').
            continue
        if "=" not in segment:
            return _parse_error(SYNTAX_ERROR)

        name_raw, value_raw = segment.split("=", 1)
        name = name_raw.strip().lower()
        if not _TAG_NAME_RE.match(name):
            return _parse_error(SYNTAX_ERROR)
        if name in tags:
            return _parse_error(DUPLICATE_TAG)

        tags[name] = _normalize_tag_value(value_raw)

    return {
        "op": "parse_tag_list",
        "ok": True,
        "error_code": None,
        "tags": tags,
    }


# ---------------------------------------------------------------------------
# Header canonicalization (RFC 6376 Sec. 3.4.1 simple / 3.4.2 relaxed)
# ---------------------------------------------------------------------------

def canonicalize_header_value(value, algo):
    """Return the canonical form of a header *value* (without name/colon)."""
    if algo == "simple":
        # Simple header canonicalization leaves name and value untouched;
        # folding and inline whitespace are preserved verbatim.
        return value
    if algo != "relaxed":
        raise ValueError("unsupported header canonicalization algorithm: %r" % (algo,))

    # Relaxed: unfold folds, collapse WSP runs to one SP, drop trailing WSP.
    canonical = _unfold_fws(value)
    canonical = _WSP_RUN_RE.sub(" ", canonical)
    return canonical.rstrip(" \t")


def canonicalize_header_field(name, value, algo, terminator=True):
    """Canonicalize one header field to ``name:value`` [+ CRLF].

    ``terminator=False`` is used for the final DKIM-Signature header of the
    signing input, which is appended without a trailing CRLF (the bytes that
    are hashed end at the emptied ``b=`` value).
    """
    if algo == "relaxed":
        canonical_name = name.lower()
    else:
        canonical_name = name
    line = "%s:%s" % (canonical_name, canonicalize_header_value(value, algo))
    if terminator:
        line += "\r\n"
    return line


# ---------------------------------------------------------------------------
# Body canonicalization (RFC 6376 Sec. 3.4.3 simple / 3.4.4 relaxed)
# ---------------------------------------------------------------------------

def _split_body_lines(body):
    """Split a body into ``(content, terminated)`` lines.

    Bodies in this pipeline use CRLF line endings.  If the body ends with
    CRLF every returned line is terminated; a possible final unterminated
    line is reported with ``terminated=False``.
    """
    if body == "":
        return []
    parts = body.split("\r\n")
    if body.endswith("\r\n"):
        # The trailing empty element is the artifact of the final CRLF.
        return [(part, True) for part in parts[:-1]]
    return [(part, False) for part in parts]


def canonicalize_body_text(body, algo):
    """Canonicalize ``body`` and return the canonical text (str)."""
    if algo not in HEADER_ALGORITHMS:
        raise ValueError("unsupported body canonicalization algorithm: %r" % (algo,))

    lines = _split_body_lines(body)

    if algo == "relaxed":
        processed = []
        for content, terminated in lines:
            # Reduce every WSP run to a single SP ...
            content = _WSP_RUN_RE.sub(" ", content)
            # ... and ignore whitespace at the end of each line.
            content = content.rstrip(" \t")
            processed.append((content, terminated))
        lines = processed

    # Both algorithms remove all empty lines at the END of the body.  A line
    # is empty when its content is "" (for relaxed, WSP-only lines have been
    # reduced and trimmed to "" above).  Interior blank lines are preserved.
    while lines and lines[-1][0] == "":
        lines.pop()

    return "".join(content + ("\r\n" if terminated else "") for content, terminated in lines)


def canon_body(body, algo="simple", body_len=None):
    """Canonicalize a message body and hash the result with SHA-256.

    ``body_len`` is the DKIM ``l=`` octet count: the canonicalized body is
    truncated to that many UTF-8/octet bytes before hashing.  If
    ``body_len`` exceeds the canonicalized body byte length the operation
    fails with ``BODY_LENGTH_EXCEEDED``.
    """
    if algo not in HEADER_ALGORITHMS:
        return _canon_body_error(INVALID_DKIM_HEADER)

    canonical_text = canonicalize_body_text(body, algo)
    canonical_bytes = canonical_text.encode("utf-8")

    if body_len is not None:
        if isinstance(body_len, bool) or not isinstance(body_len, int) or body_len < 0:
            return _canon_body_error(SYNTAX_ERROR)
        if body_len > len(canonical_bytes):
            return _canon_body_error(BODY_LENGTH_EXCEEDED)
        canonical_bytes = canonical_bytes[:body_len]

    body_hash_b64 = base64.b64encode(
        hashlib.sha256(canonical_bytes).digest()
    ).decode("ascii")

    return {
        "op": "canon_body",
        "ok": True,
        "error_code": None,
        "canonical_body": canonical_bytes.decode("utf-8", errors="replace"),
        "body_hash_b64": body_hash_b64,
    }


# ---------------------------------------------------------------------------
# Header selection and signing-input construction (RFC 6376 Sec. 5.4.2 / 3.4.2)
# ---------------------------------------------------------------------------

def select_signed_headers(headers, h_spec):
    """Select message headers in ``h=`` order.

    For each header name token in ``h_spec`` (colon separated) the next
    top-to-bottom occurrence of that same-named header in ``headers`` is
    chosen: repeated names in ``h=`` map to successive occurrences in the
    message (RFC 6376 Sec. 5.4.2).  Names with no remaining matching
    header are skipped.  Header-name matching is case-insensitive.
    """
    names = [token.strip().lower() for token in h_spec.split(":") if token.strip()]

    occurrences = {}
    for index, header in enumerate(headers):
        occurrences.setdefault(header["name"].lower(), []).append(index)

    cursors = {}
    selected = []
    for name in names:
        indices = occurrences.get(name)
        if not indices:
            continue
        position = cursors.get(name, 0)
        if position < len(indices):
            selected.append(headers[indices[position]])
            cursors[name] = position + 1
    return selected


def empty_b_tag_value(dkim_header_value):
    """Remove only the ``b=`` tag's value from a raw tag-list string.

    The tag list is split on tag boundaries (``;``) and the segment whose
    tag name is ``b`` is truncated immediately after its ``=``.  This never
    touches other tags even if their value contains the same byte sequence
    as the signature (unlike ``str.replace``), and preserves every other
    byte of the original header (folds, spacing and tag order).
    """
    segments = dkim_header_value.split(";")
    for index, segment in enumerate(segments):
        if "=" not in segment:
            continue
        name_part = segment.split("=", 1)[0]
        if name_part.strip().lower() == "b":
            equals = segment.index("=")
            segments[index] = segment[:equals + 1]
            break
    return ";".join(segments)


def _parse_c_algorithms(c_value):
    """Parse the ``c=`` tag into ``(header_algo, body_algo)``."""
    parts = [part.strip() for part in c_value.split("/")]
    if len(parts) == 1:
        # "c=relaxed" selects relaxed for headers; the body algorithm
        # defaults to "simple" (README contract; RFC default is simple/simple).
        header_algo = parts[0]
        body_algo = "simple"
    elif len(parts) == 2:
        header_algo, body_algo = parts
    else:
        return None, None
    if header_algo not in HEADER_ALGORITHMS or body_algo not in HEADER_ALGORITHMS:
        return None, None
    return header_algo, body_algo


def build_signing_input(headers, dkim_header_value, body,
                        dkim_header_name="DKIM-Signature"):
    """Build the DKIM signing base string and its SHA-256 digest.

    Validates the DKIM-Signature tag list, canonicalizes the selected
    headers in ``h=`` order, canonicalizes the DKIM-Signature header with
    an empty ``b=`` value and concatenates everything into the signing
    input.  Also verifies the body hash against ``bh=`` (honouring ``l=``).
    """
    parsed = parse_tag_list(dkim_header_value)
    if not parsed["ok"]:
        return _build_error(parsed["error_code"])

    tags = parsed["tags"]

    # Required tags and semantic validation (RFC 6376 Sec. 3.5).
    if any(not tags.get(tag) for tag in REQUIRED_TAGS):
        return _build_error(INVALID_DKIM_HEADER)
    if tags.get("v") != "1":
        return _build_error(INVALID_DKIM_HEADER)
    if tags.get("a") not in SUPPORTED_SIGNATURE_ALGORITHMS:
        return _build_error(INVALID_DKIM_HEADER)

    header_algo, body_algo = _parse_c_algorithms(tags.get("c", "simple/simple"))
    if header_algo is None:
        return _build_error(INVALID_DKIM_HEADER)

    # l= body length count (RFC 6376 Sec. 3.5.3).
    body_len = None
    if "l" in tags:
        l_value = tags["l"]
        if not _DIGITS_RE.match(l_value):
            return _build_error(INVALID_DKIM_HEADER)
        body_len = int(l_value)

    body_result = canon_body(body, body_algo, body_len)
    if not body_result["ok"]:
        return _build_error(body_result["error_code"])

    # Selected message headers in h= order, each canonicalized and CRLF
    # terminated.
    selected_headers = select_signed_headers(headers, tags["h"])
    lines = [
        canonicalize_header_field(hdr["name"], hdr["value"], header_algo,
                                  terminator=True)
        for hdr in selected_headers
    ]

    # The DKIM-Signature header itself, with ONLY the b= value emptied, is
    # canonicalized with the header algorithm and appended without a final
    # CRLF.
    dkim_value_without_b = empty_b_tag_value(dkim_header_value)
    lines.append(
        canonicalize_header_field(dkim_header_name, dkim_value_without_b,
                                  header_algo, terminator=False)
    )

    signing_input = "".join(lines)

    return {
        "op": "build_signing_input",
        "ok": True,
        "error_code": None,
        "header_algo": header_algo,
        "body_algo": body_algo,
        "body_hash_b64": body_result["body_hash_b64"],
        "body_hash_match": body_result["body_hash_b64"] == tags.get("bh", ""),
        "signing_input": signing_input,
        "signing_sha256_hex": hashlib.sha256(
            signing_input.encode("utf-8")
        ).hexdigest(),
    }


def run_scenario(operations):
    """Execute a list of scenario operations and return result dicts."""
    out = []
    for item in operations:
        op = item["op"]
        if op == "parse_tag_list":
            out.append(parse_tag_list(item["value"]))
        elif op == "canon_body":
            out.append(canon_body(
                item["body"], item["algo"], item.get("body_len")
            ))
        elif op == "build_signing_input":
            out.append(build_signing_input(
                item["headers"],
                item["dkim_header_value"],
                item["body"],
                item.get("dkim_header_name", "DKIM-Signature"),
            ))
        else:
            out.append({
                "op": op,
                "ok": False,
                "error_code": "UNKNOWN_OPERATION",
            })
    return out
