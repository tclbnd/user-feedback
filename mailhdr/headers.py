"""RFC 5322 header unfolding and RFC 2047 encoded-word decoding.

Strict, zero-dependency implementations following RFC 5322 section 2.2.3
and RFC 2047 sections 2/4/5/6 plus the additional project contract
documented in README.md.
"""
import base64
import binascii
import re

# Linear whitespace per RFC 5322.
WSP = " \t"

# Structural shape of an encoded-word, used both for tokenization (the
# captured field contents are validated afterwards) and for spotting
# encoded-word shaped atoms inside address phrases.
_EW_SHAPE_RE = re.compile(r"=\?([^?]*)\?([^?]*)\?([^?]*)\?=")

# Charset aliases supported by the project contract, mapped to Python
# codec names.
_CHARSETS = {
    "utf-8": "utf-8",
    "us-ascii": "ascii",
    "ascii": "ascii",
    "iso-8859-1": "iso-8859-1",
    "latin-1": "iso-8859-1",
    "latin1": "iso-8859-1",
    "gb18030": "gb18030",
}

_B64_ALPHABET = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
)
_B64_VALUE = dict((ch, idx) for idx, ch in enumerate(_B64_ALPHABET))
_B64_RE = re.compile(r"[A-Za-z0-9+/]+={0,2}")
_HEX_RE = re.compile(r"[0-9A-Fa-f]{2}")


class MailHeaderError(ValueError):
    """Raised on invalid input schemas or header/address syntax."""


# ---------------------------------------------------------------------------
# RFC 5322 section 2.2.3 header unfolding
# ---------------------------------------------------------------------------
def unfold_headers(raw_text):
    """Unfold a CRLF separated header block into logical header fields.

    Bare CR/LF, non-ASCII or control characters are rejected.  Folding is
    undone by removing only the CRLF that directly precedes SP/HTAB; the
    WSP itself and every other byte are preserved verbatim.  Processing
    stops at the first empty line (CRLF CRLF).
    """
    if not isinstance(raw_text, str):
        raise MailHeaderError("raw header text must be str")

    # Reject everything outside the allowed transport alphabet: HTAB,
    # printable US-ASCII (0x20..0x7E) and strict CRLF sequences.
    idx = 0
    total = len(raw_text)
    while idx < total:
        ch = raw_text[idx]
        if ch == "\r":
            if idx + 1 < total and raw_text[idx + 1] == "\n":
                idx += 2
                continue
            raise MailHeaderError("bare CR is not allowed; use strict CRLF")
        if ch == "\n":
            raise MailHeaderError("bare LF is not allowed; use strict CRLF")
        code = ord(ch)
        if ch == "\t" or 0x20 <= code <= 0x7E:
            idx += 1
            continue
        raise MailHeaderError(
            "header block contains non-ASCII or control character"
        )

    # The header section ends at the first empty line (RFC 5322 section
    # 2.1); everything after it is the body and is ignored.
    if "\r\n\r\n" in raw_text:
        block = raw_text.split("\r\n\r\n", 1)[0]
    else:
        block = raw_text

    physical = block.split("\r\n")
    if physical and physical[-1] == "":
        physical.pop()

    logical = []
    for line in physical:
        if line and line[0] in WSP:
            # Continuation line: remove only the CRLF, preserving the
            # folding WSP and all subsequent whitespace exactly.
            if not logical:
                raise MailHeaderError(
                    "continuation line appears before any header field"
                )
            logical[-1] += line
        else:
            logical.append(line)

    headers = []
    for item in logical:
        if ":" not in item:
            raise MailHeaderError("header field missing colon: " + repr(item))
        name, body = item.split(":", 1)
        if not name:
            raise MailHeaderError("header field name must not be empty")
        for ch in name:
            code = ord(ch)
            # ftext: 0x21..0x7E excluding ':'.
            if not (0x21 <= code <= 0x7E and ch != ":"):
                raise MailHeaderError(
                    "invalid header field name: " + repr(name)
                )
        headers.append({"name": name, "value": body.strip(WSP)})
    return headers


# ---------------------------------------------------------------------------
# RFC 2047 encoded-word handling
# ---------------------------------------------------------------------------
def _decode_one_word(charset, encoding, payload):
    """Validate and decode a single encoded-word body.

    Returns a ``(python_codec_name, raw_bytes)`` tuple or raises
    MailHeaderError.
    """
    codec = _CHARSETS.get(charset.lower())
    if codec is None:
        raise MailHeaderError("unsupported charset: " + repr(charset))
    enc = encoding.upper()
    if enc not in ("B", "Q"):
        raise MailHeaderError(
            "unsupported encoded-word encoding: " + repr(encoding)
        )
    if not payload:
        raise MailHeaderError("encoded-word text must not be empty")
    for ch in payload:
        code = ord(ch)
        # Printable ASCII only, no spaces and no '?' (the regex already
        # excludes '?'; this makes the rule explicit and defensive).
        if not (0x21 <= code <= 0x7E) or ch == "?":
            raise MailHeaderError(
                "encoded-word text contains an illegal character"
            )

    if enc == "B":
        raw = _decode_b64(payload)
    else:
        raw = _decode_q(payload)
    return codec, raw


def _decode_b64(payload):
    """Strict Base64: canonical alphabet, length and zero padding bits."""
    if _B64_RE.fullmatch(payload) is None:
        raise MailHeaderError(
            "illegal Base64 encoded-word: " + repr(payload)
        )
    if len(payload) % 4 != 0:
        raise MailHeaderError(
            "Base64 encoded-word length not divisible by 4: " + repr(payload)
        )
    pads = payload.count("=")
    if pads:
        last_significant = _B64_VALUE[payload[-(pads + 1)]]
        if pads == 1 and (last_significant & 0b000011):
            raise MailHeaderError(
                "non-canonical Base64 padding bits in: " + repr(payload)
            )
        if pads == 2 and (last_significant & 0b00001111):
            raise MailHeaderError(
                "non-canonical Base64 padding bits in: " + repr(payload)
            )
    try:
        return base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MailHeaderError(
            "invalid Base64 encoded-word: " + repr(payload)
        ) from exc


def _decode_q(payload):
    """Decode RFC 2047 Q encoding: '_' -> SP, '=XX' -> byte 0xXX."""
    out = bytearray()
    idx = 0
    while idx < len(payload):
        ch = payload[idx]
        if ch == "_":
            out.append(0x20)
            idx += 1
        elif ch == "=":
            tail = payload[idx + 1:idx + 3]
            if len(tail) != 2 or _HEX_RE.fullmatch(tail) is None:
                raise MailHeaderError(
                    "malformed Q encoding escape near: "
                    + repr(payload[idx:])
                )
            out.append(int(tail, 16))
            idx += 3
        else:
            out.append(ord(ch))
            idx += 1
    return bytes(out)


def _tokenize_encoded(text):
    """Split text into plain-string and candidate encoded-word tokens."""
    tokens = []
    cursor = 0
    for match in _EW_SHAPE_RE.finditer(text):
        if match.start() > cursor:
            tokens.append(("plain", text[cursor:match.start()]))
        before_ok = (
            match.start() == 0 or text[match.start() - 1] in WSP
        )
        after_ok = match.end() == len(text) or text[match.end()] in WSP
        word = {
            "raw": match.group(0),
            "charset": match.group(1),
            "encoding": match.group(2),
            "payload": match.group(3),
            "boundary": before_ok and after_ok,
        }
        tokens.append(("word", word))
        cursor = match.end()
    if cursor < len(text):
        tokens.append(("plain", text[cursor:]))
    return tokens


def _is_pure_wsp(value):
    return bool(value) and all(ch in WSP for ch in value)


def decode_encoded_words(text, strict_words=False):
    """Decode RFC 2047 encoded-words following the project contract.

    In lenient mode (``strict_words=False``) invalid encoded-words are
    kept verbatim and collected in ``invalid_words``.  In strict mode the
    first invalid encoded-word raises :class:`MailHeaderError`.
    """
    if not isinstance(text, str):
        raise MailHeaderError("text must be str")
    if not isinstance(strict_words, bool):
        raise MailHeaderError("strict_words must be bool")

    prepared = []
    for kind, data in _tokenize_encoded(text):
        if kind == "plain":
            prepared.append(("plain", data))
            continue
        word = data
        if not word["boundary"]:
            word.update(ok=False, codec=None, raw_bytes=None)
        else:
            try:
                codec, raw_bytes = _decode_one_word(
                    word["charset"], word["encoding"], word["payload"]
                )
                word.update(ok=True, codec=codec, raw_bytes=raw_bytes)
            except MailHeaderError:
                word.update(ok=False, codec=None, raw_bytes=None)
        prepared.append(("word", word))

    pieces = []
    invalid_words = []

    def _fail(bad):
        if strict_words:
            raise MailHeaderError(
                "invalid encoded-word in strict mode: " + bad["raw"]
            )
        invalid_words.append(bad["raw"])
        pieces.append(bad["raw"])

    pos = 0
    while pos < len(prepared):
        kind, data = prepared[pos]
        if kind == "plain":
            pieces.append(data)
            pos += 1
            continue
        if not data["ok"]:
            _fail(data)
            pos += 1
            continue

        # Extend a run of adjacent valid encoded-words that share the
        # same normalized charset and are separated solely by pure LWS.
        run = [data]
        gaps = []
        look = pos
        while (
            look + 2 < len(prepared)
            and prepared[look + 1][0] == "plain"
            and _is_pure_wsp(prepared[look + 1][1])
            and prepared[look + 2][0] == "word"
            and prepared[look + 2][1]["ok"]
            and prepared[look + 2][1]["codec"] == run[0]["codec"]
        ):
            gaps.append(prepared[look + 1][1])
            run.append(prepared[look + 2][1])
            look += 2

        codec = run[0]["codec"]
        combined = b"".join(item["raw_bytes"] for item in run)
        try:
            # Concatenate the raw byte streams before charset decoding so
            # multi-byte characters split across word boundaries decode
            # losslessly.  LWS inside the run is discarded (RFC 2047
            # section 6.2).
            pieces.append(combined.decode(codec))
        except UnicodeDecodeError:
            # Fall back word by word; anything that still cannot be
            # decoded is reported as an invalid encoded-word.
            for offset, item in enumerate(run):
                if offset:
                    pieces.append(gaps[offset - 1])
                try:
                    pieces.append(item["raw_bytes"].decode(item["codec"]))
                except UnicodeDecodeError:
                    _fail(item)
        pos = look + 1

    return {"text": "".join(pieces), "invalid_words": invalid_words}


def decode_word_atom(atom):
    """Decode an atom that is exactly one encoded-word shape.

    Helper for the address parser.  Returns the decoded string, or
    ``None`` when the atom is not an encoded-word or cannot be decoded
    (lenient semantics, matching the display of unknown tokens).
    """
    match = _EW_SHAPE_RE.fullmatch(atom)
    if match is None:
        return None
    try:
        codec, raw_bytes = _decode_one_word(
            match.group(1), match.group(2), match.group(3)
        )
        return raw_bytes.decode(codec)
    except (MailHeaderError, UnicodeDecodeError):
        return None
