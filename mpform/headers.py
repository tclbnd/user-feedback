"""Header parsing, RFC 2046 boundary validation and RFC 8187 value decoding.

The helpers in this module are intentionally zero-dependency and operate on
``str`` headers (decoded as latin-1 at the byte boundary) and plain ``str``
parameter values.
"""
import re


class MultipartError(ValueError):
    """Error raised during multipart parsing.

    ``code`` is one of the stable error codes documented in ``README.md`` and
    is surfaced verbatim in the operation result envelope.
    """

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


# RFC 2046 section 5.1.1 boundary character set:
#   bcharsnospace := DIGIT / ALPHA / "'" / "(" / ")" / "+" / "_" /
#                    "," / "-" / "." / "/" / ":" / "=" / "?"
#   bchars        := bcharsnospace / " "
_BOUNDARY_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    "'()+_,-./:=? "
)

# RFC 7230 section 3.2.6 token characters (tchar).
_TOKEN_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    "!#$%&'*+-.^_`|~"
)

# RFC 8187 section 3.2.1 ``attr-char`` (note: '%' is only used by pct-encoded).
_RFC8187_ATTR_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    "!#$&+-.^_`|~"
)
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_LANGUAGE_TAG_RE = re.compile(r"[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*")

# Charsets explicitly supported by RFC 8187 ext-value (the spec allows
# others via mime-charset, but the gateway only accepts the two mandated ones).
_RFC8187_CHARSETS = ("utf-8", "iso-8859-1")


def parse_mime_header_value(value):
    """Tokenize a MIME header value.

    Returns ``(main_type, params)`` where ``params`` is an ordered list of
    ``(lowercase_name, unquoted_value)`` tuples.  Quoted-string values honour
    backslash escapes and may contain ``;``; parameter names are
    case-insensitive.  A parameter without ``=`` is returned with value
    ``None`` so callers can decide how to reject it.  An unterminated quoted
    string raises ``ValueError``.
    """
    if not isinstance(value, str):
        raise ValueError("header value must be a str")
    n = len(value)
    i = 0

    def skip_ows(pos):
        while pos < n and value[pos] in " \t":
            pos += 1
        return pos

    i = skip_ows(i)
    start = i
    while i < n and value[i] not in "; \t":
        i += 1
    main_type = value[start:i]

    params = []
    while True:
        i = skip_ows(i)
        if i >= n:
            break
        if value[i] == ";":
            i += 1
            continue

        name_start = i
        while i < n and value[i] not in "=; \t":
            i += 1
        name = value[name_start:i].strip(" \t").lower()
        i = skip_ows(i)

        if i >= n or value[i] != "=":
            params.append((name, None))
            while i < n and value[i] != ";":
                i += 1
            continue

        i += 1  # consume '='
        i = skip_ows(i)

        if i < n and value[i] == '"':
            i += 1  # consume opening quote
            buf = []
            closed = False
            while i < n:
                ch = value[i]
                if ch == "\\" and i + 1 < n:
                    # quoted-pair: the escaped character is taken literally.
                    buf.append(value[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    closed = True
                    i += 1
                    break
                buf.append(ch)
                i += 1
            if not closed:
                raise ValueError("unterminated quoted string in MIME header")
            param_value = "".join(buf)
        else:
            value_start = i
            while i < n and value[i] != ";":
                i += 1
            param_value = value[value_start:i].strip(" \t")

        params.append((name, param_value))

    return main_type, params


def _validate_boundary_value(boundary):
    if not isinstance(boundary, str) or len(boundary) == 0:
        raise MultipartError(
            "INVALID_BOUNDARY", "boundary must be a non-empty string after unquoting"
        )
    if len(boundary) > 70:
        raise MultipartError(
            "INVALID_BOUNDARY",
            f"boundary length {len(boundary)} exceeds RFC 2046 maximum of 70",
        )
    for ch in boundary:
        if ch not in _BOUNDARY_CHARS:
            raise MultipartError(
                "INVALID_BOUNDARY",
                f"boundary contains character {ch!r} outside RFC 2046 bchars",
            )
    if boundary[-1] == " ":
        raise MultipartError(
            "INVALID_BOUNDARY", "boundary must not end with a space (bcharsnospace)"
        )


def extract_boundary(content_type):
    """Validate a ``Content-Type`` header and return its unquoted boundary.

    Enforces the ``multipart/form-data`` media type (``INVALID_CONTENT_TYPE``),
    exactly one ``boundary`` parameter (``INVALID_BOUNDARY``), and the RFC 2046
    length / character rules.  The returned value has surrounding quotes and
    quoted-pair escapes removed.
    """
    if not isinstance(content_type, str) or not content_type.strip():
        raise MultipartError(
            "INVALID_CONTENT_TYPE", "Content-Type header is missing or empty"
        )
    try:
        main_type, params = parse_mime_header_value(content_type)
    except ValueError as exc:
        raise MultipartError("INVALID_CONTENT_TYPE", f"malformed Content-Type: {exc}")

    if main_type.strip().lower() != "multipart/form-data":
        raise MultipartError(
            "INVALID_CONTENT_TYPE",
            f"expected media type multipart/form-data, got {main_type!r}",
        )

    boundaries = [value for name, value in params if name == "boundary"]
    if not boundaries:
        raise MultipartError("INVALID_BOUNDARY", "Content-Type lacks a boundary parameter")
    if len(boundaries) > 1:
        raise MultipartError("INVALID_BOUNDARY", "duplicate boundary parameter in Content-Type")
    boundary = boundaries[0]
    if boundary is None:
        raise MultipartError("INVALID_BOUNDARY", "boundary parameter has no value")
    _validate_boundary_value(boundary)
    return boundary


def parse_part_headers(header_bytes):
    """Parse raw part header bytes into ``{lowercase_name: [raw_value, ...]}``.

    Header values have outer SP/HTAB stripped but otherwise preserve their
    original content and case.  Duplicate header names are preserved in arrival
    order.  Malformed lines or invalid token names raise ``MALFORMED_HEADERS``.
    """
    if isinstance(header_bytes, str):
        text = header_bytes
    else:
        text = bytes(header_bytes).decode("latin-1")

    headers = {}
    for line in re.split(r"\r\n|\n", text):
        if line == "":
            continue
        if ":" not in line:
            raise MultipartError(
                "MALFORMED_HEADERS", f"header line without colon: {line!r}"
            )
        name_raw, value_raw = line.split(":", 1)
        name = name_raw.strip(" \t").lower()
        if not name or any(ch not in _TOKEN_CHARS for ch in name):
            raise MultipartError(
                "MALFORMED_HEADERS", f"invalid header name: {name_raw!r}"
            )
        value = value_raw.strip(" \t")
        headers.setdefault(name, []).append(value)
    return headers


def decode_ext_value(raw_ext):
    """Decode an RFC 8187 ``ext-value`` (``charset'language'value-chars``).

    Returns the decoded Python ``str``.  Raises ``MultipartError`` with code
    ``INVALID_FILENAME_STAR`` on any syntax, charset, percent-escape or strict
    byte-decoding failure.
    """
    if not isinstance(raw_ext, str):
        raise MultipartError("INVALID_FILENAME_STAR", "filename* value must be a string")
    value = raw_ext.strip()
    # The ext-value grammar never quotes the value, but tolerate a quoted form.
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1]

    parts = value.split("'")
    if len(parts) != 3:
        raise MultipartError(
            "INVALID_FILENAME_STAR",
            "filename* must use the form charset'language'value-chars",
        )
    charset, language, value_chars = parts
    if not charset:
        raise MultipartError("INVALID_FILENAME_STAR", "filename* missing charset")
    if charset.lower() not in _RFC8187_CHARSETS:
        raise MultipartError(
            "INVALID_FILENAME_STAR",
            f"filename* charset {charset!r} is not supported "
            "(expected UTF-8 or ISO-8859-1)",
        )
    if language and not _LANGUAGE_TAG_RE.fullmatch(language):
        raise MultipartError(
            "INVALID_FILENAME_STAR", f"filename* has invalid language tag {language!r}"
        )

    raw_bytes = bytearray()
    i = 0
    while i < len(value_chars):
        ch = value_chars[i]
        if ch == "%":
            if (
                i + 2 >= len(value_chars)
                or value_chars[i + 1] not in _HEX_DIGITS
                or value_chars[i + 2] not in _HEX_DIGITS
            ):
                raise MultipartError(
                    "INVALID_FILENAME_STAR",
                    f"malformed percent-escape at position {i} in filename*",
                )
            raw_bytes.append(int(value_chars[i + 1:i + 3], 16))
            i += 3
            continue
        if ord(ch) < 128 and ch in _RFC8187_ATTR_CHARS:
            raw_bytes.append(ord(ch))
            i += 1
            continue
        raise MultipartError(
            "INVALID_FILENAME_STAR",
            f"illegal character {ch!r} in RFC 8187 value-chars",
        )

    try:
        return bytes(raw_bytes).decode(charset.lower(), errors="strict")
    except UnicodeDecodeError as exc:
        raise MultipartError(
            "INVALID_FILENAME_STAR",
            f"filename* bytes are not valid {charset}: {exc}",
        )


def validate_filename(filename, policy="reject"):
    """Validate (and optionally sanitize) a resolved filename.

    ASCII control characters (including NUL and DEL) are always rejected with
    ``UNSAFE_FILENAME``.  Under ``"reject"`` (the default) any ``/`` separator,
    empty string, ``.`` or ``..`` is rejected.  Under ``"sanitize"`` any
    ``..`` path segment is rejected and plain directory paths are reduced to
    their final non-empty basename; an empty / ``.`` / ``..`` result is
    rejected.
    """
    if not isinstance(filename, str) or filename == "":
        raise MultipartError("UNSAFE_FILENAME", "filename must be a non-empty string")

    for ch in filename:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            raise MultipartError(
                "UNSAFE_FILENAME",
                f"filename {filename!r} contains a control character (U+{code:04X})",
            )

    if policy == "reject":
        if "/" in filename or filename in (".", ".."):
            raise MultipartError(
                "UNSAFE_FILENAME",
                f"filename {filename!r} is not allowed under reject policy",
            )
        return filename

    if policy == "sanitize":
        segments = filename.split("/")
        if any(segment == ".." for segment in segments):
            raise MultipartError(
                "UNSAFE_FILENAME",
                f"filename {filename!r} contains a '..' path segment",
            )
        basename = filename.rstrip("/").split("/")[-1]
        if basename == "" or basename in (".", ".."):
            raise MultipartError(
                "UNSAFE_FILENAME",
                f"filename {filename!r} cannot be reduced to a safe basename",
            )
        return basename

    raise MultipartError("UNSAFE_FILENAME", f"unknown filename policy {policy!r}")


def parse_content_disposition(raw_cd, filename_policy="reject"):
    """Parse a single ``Content-Disposition`` header value.

    Returns ``{"name": str, "filename": str|None, "filename_source":
    "filename*"|"filename"|None}``.  ``filename*`` (RFC 8187) takes precedence
    over a plain ``filename`` regardless of parameter order.  The resolved
    filename is passed through :func:`validate_filename` with ``policy``.

    Raises ``INVALID_DISPOSITION`` for a missing/wrong/malformed disposition or
    a duplicate parameter, and propagates ``INVALID_FILENAME_STAR`` /
    ``UNSAFE_FILENAME`` from the helpers.
    """
    if raw_cd is None:
        raise MultipartError("INVALID_DISPOSITION", "part is missing Content-Disposition")
    if isinstance(raw_cd, bytes):
        raw_cd = raw_cd.decode("latin-1")
    if not isinstance(raw_cd, str):
        raise MultipartError("INVALID_DISPOSITION", "Content-Disposition must be a string")

    try:
        main_type, params = parse_mime_header_value(raw_cd)
    except ValueError as exc:
        raise MultipartError("INVALID_DISPOSITION", f"malformed Content-Disposition: {exc}")

    if main_type.strip().lower() != "form-data":
        raise MultipartError(
            "INVALID_DISPOSITION",
            f"expected disposition type form-data, got {main_type!r}",
        )

    values = {}
    seen = set()
    for name, value in params:
        if value is None:
            raise MultipartError(
                "INVALID_DISPOSITION", f"parameter {name!r} is missing a value"
            )
        if name in seen:
            raise MultipartError(
                "INVALID_DISPOSITION",
                f"duplicate Content-Disposition parameter {name!r}",
            )
        seen.add(name)
        values[name] = value

    name = values.get("name", "")
    if name is None:
        name = ""

    filename = None
    filename_source = None
    if "filename*" in values:
        filename = decode_ext_value(values["filename*"])
        filename_source = "filename*"
    elif "filename" in values:
        filename = values["filename"]
        filename_source = "filename"

    if filename is not None:
        filename = validate_filename(filename, filename_policy)

    return {
        "name": name,
        "filename": filename,
        "filename_source": filename_source,
    }
