"""RFC 5646 language tag parsing, validation and canonicalization.

Implements the full ``langtag`` / ``privateuse`` / ``grandfathered`` ABNF of
RFC 5646 section 2.1, the case conventions of section 2.1.1, the
grandfathered registry of section 2.2.8 and the canonicalization rules of
section 4.5 (extension singleton ordering and grandfathered Preferred-Value
mapping).
"""

# ---------------------------------------------------------------------------
# Grandfathered tags (RFC 5646 section 2.2.8)
#
# Lower-cased tag -> (display form, Preferred-Value).  Preferred-Value is
# None for grandfathered tags that the registry keeps without a replacement.
# ---------------------------------------------------------------------------
_GRANDFATHERED = {
    # irregular
    "en-gb-oed": ("en-GB-oed", "en-GB-oxendict"),
    "i-ami": ("i-ami", "ami"),
    "i-bnn": ("i-bnn", "bnn"),
    "i-default": ("i-default", None),
    "i-enochian": ("i-enochian", None),
    "i-hak": ("i-hak", "hak"),
    "i-klingon": ("i-klingon", "tlh"),
    "i-lux": ("i-lux", "lb"),
    "i-mingo": ("i-mingo", None),
    "i-navajo": ("i-navajo", "nv"),
    "i-pwn": ("i-pwn", "pwn"),
    "i-tao": ("i-tao", "tao"),
    "i-tay": ("i-tay", "tay"),
    "i-tsu": ("i-tsu", "tsu"),
    "sgn-be-fr": ("sgn-BE-FR", "sfb"),
    "sgn-be-nl": ("sgn-BE-NL", "vgt"),
    "sgn-ch-de": ("sgn-CH-DE", "sgg"),
    # regular
    "art-lojban": ("art-lojban", "jbo"),
    "cel-gaulish": ("cel-gaulish", None),
    "no-bok": ("no-bok", "nb"),
    "no-nyn": ("no-nyn", "nn"),
    "zh-guoyu": ("zh-guoyu", "cmn"),
    "zh-hakka": ("zh-hakka", "hak"),
    "zh-min": ("zh-min", None),
    "zh-min-nan": ("zh-min-nan", "nan"),
    "zh-xiang": ("zh-xiang", "hsn"),
}


class Bcp47Error(ValueError):
    """Raised on schema errors or invalid range/tag arguments."""


def _is_alpha(text):
    return bool(text) and all("a" <= ch <= "z" for ch in text)


def _is_digit(text):
    return bool(text) and all("0" <= ch <= "9" for ch in text)


def _is_alphanum(text):
    return bool(text) and all(
        ("a" <= ch <= "z") or ("0" <= ch <= "9") for ch in text
    )


def _is_language_subtag(text):
    # 2*3ALPHA / 4ALPHA / 5*8ALPHA
    return _is_alpha(text) and 2 <= len(text) <= 8


def _is_extlang(text):
    return _is_alpha(text) and len(text) == 3


def _is_script(text):
    return _is_alpha(text) and len(text) == 4


def _is_region(text):
    # 2ALPHA / 3DIGIT
    return (_is_alpha(text) and len(text) == 2) or (
        _is_digit(text) and len(text) == 3
    )


def _is_variant(text):
    # 5*8alphanum / (DIGIT 3alphanum)
    return (_is_alphanum(text) and 5 <= len(text) <= 8) or (
        len(text) == 4 and _is_digit(text[0]) and _is_alphanum(text[1:])
    )


def _is_singleton(text):
    # single alphanumeric, but not 'x'
    return len(text) == 1 and _is_alphanum(text) and text != "x"


def _is_extension_char(text):
    # 2*8alphanum
    return _is_alphanum(text) and 2 <= len(text) <= 8


def _is_private_char(text):
    # 1*8alphanum
    return _is_alphanum(text) and 1 <= len(text) <= 8


def _invalid(tag, message):
    return {
        "valid_tag": False,
        "kind": None,
        "formatted": None,
        "canonical": None,
        "parts": None,
        "error": message,
    }


def _parse_langtag(tokens):
    """Parse tokens of a non-grandfathered, non-private tag.

    Returns (parts, formatted, canonical) or raises Bcp47Error.
    """
    language = tokens[0]
    if not _is_language_subtag(language):
        raise Bcp47Error(
            "invalid language subtag %r: expected 2-8 letters" % tokens[0]
        )

    index = 1
    extlangs = []
    # extlang: at most three 3-letter subtags, only after 2-3 letter language
    if len(language) in (2, 3):
        while (
            index < len(tokens)
            and _is_extlang(tokens[index])
            and len(extlangs) < 3
        ):
            extlangs.append(tokens[index])
            index += 1
        if index < len(tokens) and _is_extlang(tokens[index]):
            raise Bcp47Error("too many extlang subtags (maximum 3)")

    script = None
    if index < len(tokens) and _is_script(tokens[index]):
        script = tokens[index]
        index += 1

    region = None
    if index < len(tokens) and _is_region(tokens[index]):
        region = tokens[index]
        index += 1

    variants = []
    while index < len(tokens) and _is_variant(tokens[index]):
        variant = tokens[index]
        if variant in variants:
            raise Bcp47Error("duplicate variant subtag %r" % variant)
        variants.append(variant)
        index += 1

    extensions = {}
    extension_order = []
    privateuse = None

    while index < len(tokens):
        token = tokens[index]
        if token == "x":
            # private use: at least one 1*8alphanum subtag must follow
            private_tokens = tokens[index + 1:]
            if not private_tokens or not all(
                _is_private_char(part) for part in private_tokens
            ):
                raise Bcp47Error(
                    "private use subtag 'x-' requires 1-8 alphanumeric parts"
                )
            privateuse = ["x"] + private_tokens
            index = len(tokens)
            break
        if _is_singleton(token):
            singleton = token
            if singleton in extensions:
                raise Bcp47Error(
                    "duplicate extension singleton %r" % singleton
                )
            index += 1
            contents = []
            while index < len(tokens) and _is_extension_char(tokens[index]):
                contents.append(tokens[index])
                index += 1
            if not contents:
                raise Bcp47Error(
                    "extension singleton %r requires at least one "
                    "2-8 alphanumeric subtag" % singleton
                )
            extensions[singleton] = contents
            extension_order.append(singleton)
            continue
        raise Bcp47Error("unexpected subtag %r" % token)

    # ---- formatting (RFC 5646 section 2.1.1) -----------------------------
    language_out = language.lower()
    extlangs_out = [part.lower() for part in extlangs]
    script_out = script.title() if script is not None else None
    region_out = region.upper() if region is not None else None
    variants_out = [part.lower() for part in variants]
    private_out = None
    if privateuse is not None:
        private_out = "-".join(
            ["x"] + [part.lower() for part in privateuse[1:]]
        )

    formatted_parts = [language_out]
    formatted_parts.extend(extlangs_out)
    if script_out is not None:
        formatted_parts.append(script_out)
    if region_out is not None:
        formatted_parts.append(region_out)
    formatted_parts.extend(variants_out)
    for singleton in extension_order:
        formatted_parts.append(singleton)
        formatted_parts.extend(extensions[singleton])
    if private_out is not None:
        formatted_parts.append(private_out)
    formatted = "-".join(formatted_parts)

    # ---- canonical form (RFC 5646 section 4.5) ---------------------------
    canonical_parts = [language_out]
    canonical_parts.extend(extlangs_out)
    if script_out is not None:
        canonical_parts.append(script_out)
    if region_out is not None:
        canonical_parts.append(region_out)
    canonical_parts.extend(variants_out)
    for singleton in sorted(extensions):
        canonical_parts.append(singleton)
        canonical_parts.extend(extensions[singleton])
    if private_out is not None:
        canonical_parts.append(private_out)
    canonical = "-".join(canonical_parts)

    parts = {
        "language": language_out,
        "extlangs": extlangs_out,
        "script": script_out,
        "region": region_out,
        "variants": variants_out,
        "extensions": {
            singleton: list(extensions[singleton])
            for singleton in extension_order
        },
        "privateuse": private_out,
    }
    return parts, formatted, canonical


def parse_tag(tag):
    """Parse and validate a BCP 47 language tag.

    Always returns the result dictionary described in the project README;
    invalid tags are reported via valid_tag/error rather than raised.
    """
    if not isinstance(tag, str):
        raise Bcp47Error("tag must be a string")
    if not tag:
        return _invalid(tag, "empty tag")

    lowered = tag.lower()
    tokens = lowered.split("-")
    if any(not token or not _is_alphanum(token) for token in tokens):
        return _invalid(
            tag, "subtags must be 1-8 ASCII alphanumeric characters"
        )

    # grandfathered tags are matched before generic grammar parsing
    if lowered in _GRANDFATHERED:
        display, preferred = _GRANDFATHERED[lowered]
        if preferred is not None:
            preferred_result = parse_tag(preferred)
            canonical = preferred_result["canonical"]
        else:
            canonical = display
        return {
            "valid_tag": True,
            "kind": "grandfathered",
            "formatted": display,
            "canonical": canonical,
            "parts": {
                "language": None,
                "extlangs": [],
                "script": None,
                "region": None,
                "variants": [],
                "extensions": {},
                "privateuse": None,
            },
            "error": None,
        }

    # pure private use tag: x-1*("-" 1*8alphanum)
    if tokens[0] == "x":
        if len(tokens) < 2 or not all(
            _is_private_char(token) for token in tokens[1:]
        ):
            return _invalid(
                tag,
                "private use tag 'x-' requires at least one "
                "1-8 alphanumeric subtag",
            )
        formatted = "-".join(token.lower() for token in tokens)
        return {
            "valid_tag": True,
            "kind": "privateuse",
            "formatted": formatted,
            "canonical": formatted,
            "parts": {
                "language": None,
                "extlangs": [],
                "script": None,
                "region": None,
                "variants": [],
                "extensions": {},
                "privateuse": formatted,
            },
            "error": None,
        }

    try:
        parts, formatted, canonical = _parse_langtag(tokens)
    except Bcp47Error as exc:
        return _invalid(tag, str(exc))

    return {
        "valid_tag": True,
        "kind": "langtag",
        "formatted": formatted,
        "canonical": canonical,
        "parts": parts,
        "error": None,
    }


def canonicalize_tag(tag):
    """Return the canonical (RFC 5646 section 4.5) form of a valid tag."""
    result = parse_tag(tag)
    if not result["valid_tag"]:
        raise Bcp47Error(result["error"] or "invalid tag")
    return result["canonical"]
