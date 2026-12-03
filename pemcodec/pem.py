"""Strict RFC 7468 PEM encapsulation parser and re-encoder.

The parser is a small state machine over logical lines split strictly on
``\\r\\n`` / ``\\n``.  Explanatory text outside encapsulation boundaries is
skipped, every boundary label is validated against the RFC 7468 §3 label
grammar from the repository specification, and block bodies are checked
line-by-line before being decoded with the strict Base64 codec.
"""
import re

from .rfc4648 import (
    ERR_INVALID_CHAR,
    ERR_INVALID_PADDING,
    ERR_NON_CANONICAL_BITS,
    PemCodecError,
    decode_bytes,
    encode_bytes,
)

# PEM operation error codes (returned as ok:false, never raised for payload
# / structure problems).
PEM_INVALID_NEWLINE = "PEM_INVALID_NEWLINE"
PEM_INVALID_LABEL = "PEM_INVALID_LABEL"
PEM_UNEXPECTED_END = "PEM_UNEXPECTED_END"
PEM_UNCLOSED_BLOCK = "PEM_UNCLOSED_BLOCK"
PEM_LABEL_MISMATCH = "PEM_LABEL_MISMATCH"
PEM_INVALID_BODY = "PEM_INVALID_BODY"
PEM_LINE_TOO_LONG = "PEM_LINE_TOO_LONG"
PEM_INVALID_PADDING = "PEM_INVALID_PADDING"
PEM_NON_CANONICAL_BITS = "PEM_NON_CANONICAL_BITS"

BEGIN_PREFIX = "-----BEGIN "
END_PREFIX = "-----END "
BOUNDARY_SUFFIX = "-----"

# RFC 7468 §3 label grammar as fixed by the project specification:
# printable ASCII 0x21-0x2C / 0x2E-0x7E runs, joined internally by at most
# one space or one hyphen.  In the separator class ``[ -]`` the hyphen is
# the final character of the class and therefore literal, so the class is
# exactly `` `` or ``-``.
LABEL_RE = re.compile(r"[\x21-\x2c\x2e-\x7e]+(?:[ -][\x21-\x2c\x2e-\x7e]+)*\Z")

# Loose intent detector used to turn boundary-shaped but malformed lines
# into PEM_INVALID_LABEL instead of silently skipping them as preamble.
_BOUNDARY_INTENT_RE = re.compile(r"^[ \t\x0b\x0c]*-{2,}[ \t\x0b\x0c]*(?:BEGIN|END)(?![A-Za-z0-9])")

# A body line may only contain Base64 alphabet characters plus '='.
_BODY_LINE_RE = re.compile(r"^[A-Za-z0-9+/=]+\Z")

_EOL_CHOICES = ("\n", "\r\n")


class _PemOperationError(Exception):
    """Internal signal carrying a deterministic PEM error code."""

    def __init__(self, error_code):
        super().__init__(error_code)
        self.error_code = error_code


def _require_nonbool_int(value, name, minimum):
    if isinstance(value, bool) or not isinstance(value, int):
        raise PemCodecError(f"{name} must be an integer >= {minimum} (non-bool)")
    if value < minimum:
        raise PemCodecError(f"{name} must be an integer >= {minimum}, got {value}")
    return value


def _require_bool(value, name):
    if not isinstance(value, bool):
        raise PemCodecError(f"{name} must be a boolean, got {type(value).__name__}")
    return value


def _split_logical_lines(text):
    """Split strictly on CRLF / LF.

    Returns the list of logical lines with the CRLF/LF terminators removed.
    A lone ``\\r`` is never used as a separator and stays inside its line so
    the state machine can report ``PEM_INVALID_NEWLINE``.  Other Unicode /
    control line separators (``\\v``, ``\\f``, ``\\x1c``, ``\\x85``,
    ``\\u2028``, ``\\u2029``) are likewise left untouched.
    """
    lines = re.split(r"\r\n|\n", text)
    if text.endswith("\n"):
        # The final terminator yields one synthetic empty tail element; it
        # marks the end of the last line rather than a real blank line.
        lines.pop()
    return lines


def _match_boundary(line):
    """Return ``(kind, label)`` for a strict, grammar-valid boundary.

    ``kind`` is ``"begin"`` or ``"end"``; return ``None`` when the line is
    not a well-formed boundary.
    """
    if line.startswith(BEGIN_PREFIX) and line.endswith(BOUNDARY_SUFFIX):
        label = line[len(BEGIN_PREFIX):len(line) - len(BOUNDARY_SUFFIX)]
        if LABEL_RE.fullmatch(label):
            return "begin", label
    if line.startswith(END_PREFIX) and line.endswith(BOUNDARY_SUFFIX):
        label = line[len(END_PREFIX):len(line) - len(BOUNDARY_SUFFIX)]
        if LABEL_RE.fullmatch(label):
            return "end", label
    return None


def _boundary_like(line):
    return bool(_BOUNDARY_INTENT_RE.search(line))


def _failure(error_code):
    return {"ok": False, "blocks": [], "block_count": 0, "error_code": error_code}


def _finalize_block(label, body_lines, max_line_length, strict_canonical):
    """Validate one closed block's body and decode its Base64 payload."""
    for line in body_lines:
        if len(line) > max_line_length:
            raise _PemOperationError(PEM_LINE_TOO_LONG)
        if not _BODY_LINE_RE.fullmatch(line):
            raise _PemOperationError(PEM_INVALID_BODY)

    decoded = decode_bytes(
        "base64",
        "".join(body_lines),
        padding_mode="required",
        case_insensitive=False,
        strict_canonical=strict_canonical,
    )
    if not decoded["ok"]:
        mapped = {
            ERR_INVALID_CHAR: PEM_INVALID_BODY,
            ERR_INVALID_PADDING: PEM_INVALID_PADDING,
            ERR_NON_CANONICAL_BITS: PEM_NON_CANONICAL_BITS,
        }.get(decoded["error_code"], PEM_INVALID_BODY)
        raise _PemOperationError(mapped)

    return {
        "label": label,
        "data_hex": decoded["data_hex"],
        "byte_length": decoded["byte_length"],
        "line_count": len(body_lines),
    }


def parse_pem(text, strict_canonical=True, max_line_length=64):
    """Parse all RFC 7468 blocks from ``text`` in appearance order."""
    if not isinstance(text, str):
        raise PemCodecError("text must be a string")
    _require_bool(strict_canonical, "strict_canonical")
    _require_nonbool_int(max_line_length, "max_line_length", 4)

    blocks = []
    state = "outside"  # or "inside"
    current_label = None
    body_lines = []

    try:
        for line in _split_logical_lines(text):
            # A CR that survived the strict split is a bare CR (a CRLF CR
            # is consumed by the '\r\n' delimiter).  It is fatal inside a
            # block or on a boundary-shaped line; bare CRs inside skipped
            # explanatory text are left alone.
            if "\r" in line and (
                state == "inside"
                or _boundary_like(line.replace("\r", ""))
                or _match_boundary(line.replace("\r", "")) is not None
            ):
                raise _PemOperationError(PEM_INVALID_NEWLINE)

            boundary = _match_boundary(line)
            if boundary is not None:
                kind, label = boundary
                if kind == "begin":
                    if state == "inside":
                        # A nested BEGIN before the current END is an
                        # unclosed outer block.
                        raise _PemOperationError(PEM_UNCLOSED_BLOCK)
                    state = "inside"
                    current_label = label
                    body_lines = []
                else:
                    if state == "outside":
                        raise _PemOperationError(PEM_UNEXPECTED_END)
                    if label != current_label:
                        raise _PemOperationError(PEM_LABEL_MISMATCH)
                    blocks.append(
                        _finalize_block(
                            current_label, body_lines, max_line_length, strict_canonical
                        )
                    )
                    state = "outside"
                    current_label = None
                    body_lines = []
                continue

            if _boundary_like(line):
                # Boundary-shaped line that fails the exact grammar /
                # label charset / padding rules.
                raise _PemOperationError(PEM_INVALID_LABEL)

            if state == "inside":
                # Length gate first, then the strict body character set
                # (empty and whitespace-only lines are rejected here).
                if len(line) > max_line_length:
                    raise _PemOperationError(PEM_LINE_TOO_LONG)
                if not _BODY_LINE_RE.fullmatch(line):
                    raise _PemOperationError(PEM_INVALID_BODY)
                body_lines.append(line)
            # Outside any block: explanatory text (preamble, inter-block
            # notes, epilogue) is skipped.

        if state == "inside":
            raise _PemOperationError(PEM_UNCLOSED_BLOCK)
    except _PemOperationError as exc:
        return _failure(exc.error_code)

    return {"ok": True, "blocks": blocks, "block_count": len(blocks), "error_code": None}


def reencode_pem(text, strict_canonical=True, max_line_length=64, line_width=64, eol="\n"):
    """Parse ``text`` strictly and re-emit canonical, wrapped PEM blocks."""
    if not isinstance(text, str):
        raise PemCodecError("text must be a string")
    _require_bool(strict_canonical, "strict_canonical")
    _require_nonbool_int(max_line_length, "max_line_length", 4)
    _require_nonbool_int(line_width, "line_width", 4)
    if line_width % 4 != 0:
        raise PemCodecError("line_width must be a multiple of 4")
    if eol not in _EOL_CHOICES:
        raise PemCodecError(f"eol must be one of {_EOL_CHOICES}, got {eol!r}")

    parsed = parse_pem(
        text, strict_canonical=strict_canonical, max_line_length=max_line_length
    )
    if not parsed["ok"]:
        return parsed

    parts = []
    for block in parsed["blocks"]:
        encoded = encode_bytes("base64", block["data_hex"], padding=True)
        b64 = encoded["encoded"]
        wrapped = [b64[i:i + line_width] for i in range(0, len(b64), line_width)]
        lines = [f"{BEGIN_PREFIX}{block['label']}{BOUNDARY_SUFFIX}"]
        lines.extend(wrapped)
        lines.append(f"{END_PREFIX}{block['label']}{BOUNDARY_SUFFIX}")
        parts.append(eol.join(lines) + eol)

    return {"ok": True, "pem": "".join(parts), "block_count": len(parsed["blocks"]),
            "error_code": None}


def _validate_op(op):
    """Validate an operation object's schema; raise PemCodecError on abuse."""
    if not isinstance(op, dict):
        raise PemCodecError("each operation must be an object")
    kind = op.get("op")
    if kind == "encode":
        encoding = op.get("encoding")
        if encoding not in ("base16", "base32", "base32hex", "base64", "base64url"):
            raise PemCodecError(f"invalid encoding: {encoding!r}")
        if not isinstance(op.get("data_hex"), str):
            raise PemCodecError("encode op requires string data_hex")
        if "padding" in op and not isinstance(op["padding"], bool):
            raise PemCodecError("padding must be a boolean")
        if "lowercase" in op and not isinstance(op["lowercase"], bool):
            raise PemCodecError("lowercase must be a boolean")
    elif kind == "decode":
        encoding = op.get("encoding")
        if encoding not in ("base16", "base32", "base32hex", "base64", "base64url"):
            raise PemCodecError(f"invalid encoding: {encoding!r}")
        if not isinstance(op.get("text"), str):
            raise PemCodecError("decode op requires string text")
        if "padding_mode" in op and op["padding_mode"] not in ("required", "forbidden", "optional"):
            raise PemCodecError(
                f"invalid padding_mode: {op['padding_mode']!r}"
            )
        for flag in ("case_insensitive", "strict_canonical"):
            if flag in op and not isinstance(op[flag], bool):
                raise PemCodecError(f"{flag} must be a boolean")
    elif kind == "parse_pem":
        if not isinstance(op.get("text"), str):
            raise PemCodecError("parse_pem op requires string text")
        if "strict_canonical" in op and not isinstance(op["strict_canonical"], bool):
            raise PemCodecError("strict_canonical must be a boolean")
        if "max_line_length" in op:
            value = op["max_line_length"]
            if isinstance(value, bool) or not isinstance(value, int) or value < 4:
                raise PemCodecError("max_line_length must be an integer >= 4 (non-bool)")
    elif kind == "reencode_pem":
        if not isinstance(op.get("text"), str):
            raise PemCodecError("reencode_pem op requires string text")
        if "strict_canonical" in op and not isinstance(op["strict_canonical"], bool):
            raise PemCodecError("strict_canonical must be a boolean")
        if "max_line_length" in op:
            value = op["max_line_length"]
            if isinstance(value, bool) or not isinstance(value, int) or value < 4:
                raise PemCodecError("max_line_length must be an integer >= 4 (non-bool)")
        if "line_width" in op:
            value = op["line_width"]
            if isinstance(value, bool) or not isinstance(value, int) or value < 4 or value % 4 != 0:
                raise PemCodecError("line_width must be an integer >= 4 and a multiple of 4 (non-bool)")
        if "eol" in op and op["eol"] not in ("\n", "\r\n"):
            raise PemCodecError(f"invalid eol: {op['eol']!r}")
    else:
        raise PemCodecError(f"unsupported op: {kind!r}")


def evaluate_case(case, default_name="case"):
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise PemCodecError("case must be an object with an operations list")
        results = []
        for op in case["operations"]:
            _validate_op(op)
            k = op.get("op")
            if k == "encode":
                out = encode_bytes(
                    op["encoding"], op["data_hex"],
                    padding=op.get("padding", True),
                    lowercase=op.get("lowercase", False),
                )
            elif k == "decode":
                out = decode_bytes(
                    op["encoding"], op["text"],
                    padding_mode=op.get("padding_mode", "required"),
                    case_insensitive=op.get("case_insensitive", False),
                    strict_canonical=op.get("strict_canonical", True),
                )
            elif k == "parse_pem":
                out = parse_pem(
                    op["text"],
                    strict_canonical=op.get("strict_canonical", True),
                    max_line_length=op.get("max_line_length", 64),
                )
            else:  # reencode_pem (validated above)
                out = reencode_pem(
                    op["text"],
                    strict_canonical=op.get("strict_canonical", True),
                    max_line_length=op.get("max_line_length", 64),
                    line_width=op.get("line_width", 64),
                    eol=op.get("eol", "\n"),
                )
            results.append({"op": k, **out})
        return {"name": name, "valid": True, "error": None, "results": results}
    except PemCodecError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}

