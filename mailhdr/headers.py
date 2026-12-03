"""Basic email header unfolding and RFC 2047 decoding prototype."""
import base64
import re


class MailHeaderError(ValueError):
    """Raised on invalid input schemas or header syntax."""


_EW_RE = re.compile(r"=\?([^?]+)\?([BQ])\?([^?]+)\?=")


def unfold_headers(raw_text):
    if not isinstance(raw_text, str):
        raise MailHeaderError("raw header text must be str")
    if "\r\n\r\n" in raw_text:
        raw_text = raw_text.split("\r\n\r\n", 1)[0]
    lines = raw_text.splitlines()
    logical = []
    for line in lines:
        if not line:
            break
        if line[0] in (" ", "\t") and logical:
            logical[-1] = logical[-1] + " " + line.strip()
        else:
            logical.append(line)
    headers = []
    for item in logical:
        if ":" not in item:
            raise MailHeaderError(f"missing colon in header: {item}")
        name, val = item.split(":", 1)
        headers.append({"name": name.strip(), "value": val.strip()})
    return headers


def decode_encoded_words(text, strict_words=False):
    if not isinstance(text, str):
        raise MailHeaderError("text must be str")

    def _repl(match):
        charset, enc, payload = match.group(1), match.group(2), match.group(3)
        try:
            if enc == "B":
                raw = base64.b64decode(payload)
            else:
                raw = re.sub(
                    r"=([0-9A-Fa-f]{2})",
                    lambda m: bytes([int(m.group(1), 16)]).decode("latin-1"),
                    payload,
                ).encode("latin-1")
            return raw.decode(charset)
        except Exception:
            return match.group(0)

    return {"text": _EW_RE.sub(_repl, text), "invalid_words": []}
