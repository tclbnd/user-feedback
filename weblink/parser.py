"""Basic Link header parser prototype."""


class LinkParseError(ValueError):
    """Raised on invalid Link header input."""


def normalize_rel(token):
    return token.lower()


def decode_ext_value(raw):
    return None


def encode_ext_value(text, lang=None):
    return f"UTF-8'{lang or ''}'{text}"


def parse_raw_links(headers):
    if isinstance(headers, str):
        text = headers
    elif isinstance(headers, list) and all(isinstance(x, str) for x in headers):
        text = ", ".join(headers)
    else:
        raise LinkParseError("headers must be a string or list of strings")
    items = []
    for entry in text.split(","):
        entry = entry.strip()
        if not entry:
            continue
        parts = [p.strip() for p in entry.split(";")]
        raw_t = parts[0]
        if raw_t.startswith("<") and raw_t.endswith(">"):
            raw_target = raw_t[1:-1]
        else:
            raw_target = raw_t
        singles = {}
        for p in parts[1:]:
            if "=" in p:
                k, v = p.split("=", 1)
                singles[k.strip().lower()] = v.strip().strip('"')
        items.append({"raw_target": raw_target, "singles": singles, "hreflang": [], "extensions": {}})
    return items
