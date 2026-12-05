"""PII detection, global overlap arbitration and reversible vault engine.

The implementation follows the contract in ``README.md``:

* strict entity validation -- GB 11643-1999 (province code, real Gregorian
  birth date with leap-year rules, ISO 7064 MOD 11-2 checksum) and
  ISO/IEC 7812 Luhn for bank cards, plus strict EMAIL / IPV4 rules;
* external boundary isolation so substrings of longer identifiers are never
  truncated into entities;
* global span arbitration by ``(length desc, start asc, type priority)``;
* collision-safe token allocation that skips placeholder indices already
  literally present in the input, and a single-pass restore that never
  re-expands substituted values (no chain expansion);
* a type-aware one-way ``mask`` mode.

Pure Python 3.9+ standard library only.
"""

import re

ALL_TYPES = ("CN_ID", "BANK_CARD", "EMAIL", "CN_PHONE", "IPV4")

# Arbitration type priority: CN_ID > BANK_CARD > EMAIL > CN_PHONE > IPV4.
TYPE_PRIORITY = {etype: index for index, etype in enumerate(ALL_TYPES)}

_DIGITS = frozenset("0123456789")
_ASCII_LETTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
)

# Valid GB/T 2260 provincial first-two-digit codes referenced by GB 11643.
PROVINCE_CODES = frozenset(
    {
        "11", "12", "13", "14", "15",          # 北京 天津 河北 山西 内蒙古
        "21", "22", "23",                      # 辽宁 吉林 黑龙江
        "31", "32", "33", "34", "35", "36", "37",  # 上海 江苏 浙江 安徽 福建 江西 山东
        "41", "42", "43", "44", "45", "46",    # 河南 湖北 湖南 广东 广西 海南
        "50", "51", "52", "53", "54",          # 重庆 四川 贵州 云南 西藏
        "61", "62", "63", "64", "65",          # 陕西 甘肃 青海 宁夏 新疆
        "71", "81", "82",                      # 台湾 香港 澳门
    }
)

# ISO 7064 MOD 11-2 weights for the first 17 digits of a CN_ID.
_CN_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CN_CHECK_CODES = "10X98765432"


# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------

def _is_leap_year(year):
    """Gregorian leap-year rule: divisible by 4, except centuries unless /400."""
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def _valid_calendar_date(year, month, day):
    if not 1 <= month <= 12:
        return False
    days_in_month = (
        31,
        29 if _is_leap_year(year) else 28,
        31, 30, 31, 30, 31, 31, 30, 31, 30, 31,
    )
    return 1 <= day <= days_in_month[month - 1]


def _cn_id_valid(value):
    """Full GB 11643-1999 validation for an 18-character resident ID number."""
    if len(value) != 18:
        return False
    if any(ch not in _DIGITS for ch in value[:17]):
        return False
    if value[17] not in _DIGITS and value[17].upper() != "X":
        return False
    if value[:2] not in PROVINCE_CODES:
        return False
    year = int(value[6:10])
    month = int(value[10:12])
    day = int(value[12:14])
    # The engine scope is 1900..2099 per the project contract.
    if not 1900 <= year <= 2099:
        return False
    if not _valid_calendar_date(year, month, day):
        return False
    checksum = sum(int(ch) * weight for ch, weight in zip(value[:17], _CN_WEIGHTS))
    expected = _CN_CHECK_CODES[checksum % 11]
    return value[17].upper() == expected


def _luhn_valid(digits):
    """ISO/IEC 7812 Luhn check over an ASCII digit string."""
    if not digits or any(ch not in _DIGITS for ch in digits):
        return False
    total = 0
    for offset, ch in enumerate(reversed(digits)):
        digit = ord(ch) - 48
        if offset % 2 == 1:  # every second digit from the right is doubled
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _email_valid(value):
    """Strict mailbox validation beyond the extraction regex."""
    local, separator, domain = value.rpartition("@")
    if not separator or not local or not domain:
        return False
    if len(local) > 64:
        return False
    if local[0] == "." or local[-1] == "." or ".." in local:
        return False
    allowed_local = _DIGITS | _ASCII_LETTERS | frozenset("._%+-")
    if any(ch not in allowed_local for ch in local):
        return False
    labels = domain.split(".")
    if len(labels) < 2 or any(not label for label in labels):
        return False
    for label in labels:
        if not 1 <= len(label) <= 63:
            return False
        if label[0] == "-" or label[-1] == "-":
            return False
        if any(ch not in _DIGITS | _ASCII_LETTERS | frozenset("-") for ch in label):
            return False
    tld = labels[-1]
    if len(tld) < 2 or any(ch not in _ASCII_LETTERS for ch in tld):
        return False
    return True


def _ipv4_valid(value):
    """Four dotted octets, each 0..255, no leading zero on multi-digit octets."""
    parts = value.split(".")
    if len(parts) != 4:
        return False
    for part in parts:
        if not 1 <= len(part) <= 3 or any(ch not in _DIGITS for ch in part):
            return False
        if len(part) > 1 and part[0] == "0":
            return False
        if int(part) > 255:
            return False
    return True


# ---------------------------------------------------------------------------
# Candidate extraction patterns (all digit classes are ASCII-only on purpose)
# ---------------------------------------------------------------------------

# 17 digits followed by a digit or X/x, with alphanumeric boundary lookarounds.
_CN_ID_RE = re.compile(r"(?<![0-9A-Za-z])[0-9]{17}[0-9Xx](?![0-9A-Za-z])")

# Pure 13..19 digit card, OR digit groups joined by a single space / '-'.
# Group widths are bounded so the grouped form cannot swallow an adjacent
# long digit run (e.g. a bare 11-digit phone) across a mere space; such
# cross-token merges would otherwise fabricate a card candidate.
_BANK_CARD_RE = re.compile(
    r"[0-9]{13,19}|[0-9]{1,6}(?:[ -][0-9]{1,6}){1,6}"
)

# Mainland mobile body: 1[3-9] + 9 digits; a single space/'-' may precede any
# of the last nine digits (covers 139-8765-4321 and 139 8765 4321).
_PHONE_BODY = r"1[3-9](?:[ -]?[0-9]){9}"
_CN_PHONE_RE = re.compile(
    r"(?P<prefix>\+?86[ -]?)?(?P<body>" + _PHONE_BODY + r")"
)

_EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+\-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)*"
    r"\.[A-Za-z]{2,}"
)

_IPV4_RE = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,3}){3}")

# Placeholder grammar used for collision scanning and single-pass restore.
_PLACEHOLDER_RE = re.compile(r"<<PII:([A-Za-z_][A-Za-z0-9_]*):([0-9]+)>>")
_PLACEHOLDER_TOKEN_PATTERN = r"<<PII:[A-Za-z_][A-Za-z0-9_]*:[0-9]+>>"


def _edge_isolated(text, start, end, extra_forbidden=""):
    """True when the span is not glued to an identifier-like neighbour.

    Entities must never be truncated out of a longer digit/letter identifier
    (e.g. a substring of a 20-digit code or of ``v1.2.3.4``).
    """
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    forbidden = _DIGITS | _ASCII_LETTERS | frozenset(extra_forbidden)
    return not (before in forbidden or after in forbidden)


def _grouped_continuation(text, start, end):
    """Reject a span that is one group of a longer hyphen-grouped run.

    Hyphen is a token-internal grouping character, so ``139-8765-4321``
    inside ``123-139-8765-4321`` is a truncated substring. A plain space is
    the universal token separator in natural text (two neighbouring numbers
    are usually independent entities), so space adjacency is not treated as a
    continuation here.
    """
    if start >= 2 and text[start - 1] == "-" and text[start - 2] in _DIGITS:
        return True
    if end + 1 < len(text) and text[end] == "-" and text[end + 1] in _DIGITS:
        return True
    return False


def _make_entity(etype, value, start, end):
    return {"type": etype, "value": value, "start": start, "end": end}


def _collect_candidates(text, enabled):
    candidates = []

    if "CN_ID" in enabled:
        for match in _CN_ID_RE.finditer(text):
            value = match.group(0)
            if _cn_id_valid(value):
                candidates.append(
                    _make_entity("CN_ID", value, match.start(), match.end())
                )

    if "BANK_CARD" in enabled:
        for match in _BANK_CARD_RE.finditer(text):
            value = match.group(0)
            digits = "".join(ch for ch in value if ch in _DIGITS)
            if not 13 <= len(digits) <= 19:
                continue
            if not _luhn_valid(digits):
                continue
            if not _edge_isolated(text, match.start(), match.end()):
                continue
            if _grouped_continuation(text, match.start(), match.end()):
                continue
            candidates.append(
                _make_entity("BANK_CARD", value, match.start(), match.end())
            )

    if "EMAIL" in enabled:
        for match in _EMAIL_RE.finditer(text):
            value = match.group(0)
            if not _email_valid(value):
                continue
            if not _edge_isolated(text, match.start(), match.end()):
                continue
            candidates.append(
                _make_entity("EMAIL", value, match.start(), match.end())
            )

    if "CN_PHONE" in enabled:
        for match in _CN_PHONE_RE.finditer(text):
            body = match.group("body")
            body_digits = "".join(ch for ch in body if ch in _DIGITS)
            # The body is exactly 11 digits starting with 1[3-9]; the regex
            # already guarantees the shape, this keeps the intent explicit.
            if len(body_digits) != 11 or not (
                body_digits[0] == "1" and body_digits[1] in "3456789"
            ):
                continue
            if not _edge_isolated(text, match.start(), match.end()):
                continue
            if _grouped_continuation(text, match.start(), match.end()):
                continue
            candidates.append(
                _make_entity("CN_PHONE", match.group(0),
                             match.start(), match.end())
            )

    if "IPV4" in enabled:
        for match in _IPV4_RE.finditer(text):
            value = match.group(0)
            if not _ipv4_valid(value):
                continue
            # IP addresses additionally must not touch a neighbouring '.',
            # which rejects the ``1.2.3.4`` prefix of ``1.2.3.4.5``.
            if not _edge_isolated(text, match.start(), match.end(),
                                 extra_forbidden="."):
                continue
            candidates.append(
                _make_entity("IPV4", value, match.start(), match.end())
            )

    return candidates


def _arbitrate(candidates):
    """Pick a non-overlapping subset under the global priority order.

    Sorting by ``(length desc, start asc, type priority asc)`` and greedily
    accepting every span that does not overlap an already accepted one yields
    the priority winner for every conflict.
    """
    ranked = sorted(
        candidates,
        key=lambda ent: (
            -(ent["end"] - ent["start"]),
            ent["start"],
            TYPE_PRIORITY[ent["type"]],
        ),
    )
    accepted = []
    occupied = []
    for ent in ranked:
        start, end = ent["start"], ent["end"]
        if all(end <= used_start or start >= used_end
               for used_start, used_end in occupied):
            accepted.append(ent)
            occupied.append((start, end))
    accepted.sort(key=lambda ent: ent["start"])
    return accepted


def detect_pii(text, types=None):
    """Detect and arbitrate PII entities in ``text``.

    Returns ``{"op": "detect", "count": int, "entities": [...]}`` with
    entities sorted by ``start``.
    """
    if types is None:
        enabled = set(ALL_TYPES)
    else:
        enabled = {t for t in types if t in TYPE_PRIORITY}
    entities = _arbitrate(_collect_candidates(text, enabled))
    return {"op": "detect", "count": len(entities), "entities": entities}


# ---------------------------------------------------------------------------
# Mask mode (one-way, vault is always empty)
# ---------------------------------------------------------------------------

def _mask_entity(etype, value):
    if etype == "CN_ID":
        # Keep first 3 and last 4 characters; fill the middle with '*'.
        return value[:3] + "*" * (len(value) - 7) + value[-4:]

    if etype == "BANK_CARD":
        # Mask only digits: keep the first/last four digits, preserve every
        # original separator (space / '-').
        digit_positions = [i for i, ch in enumerate(value) if ch in _DIGITS]
        keep = set(digit_positions[:4]) | set(digit_positions[-4:])
        return "".join(
            ch if (ch not in _DIGITS or i in keep) else "*"
            for i, ch in enumerate(value)
        )

    if etype == "CN_PHONE":
        # Mask the middle four digits of the 11-digit mobile body only; the
        # optional +86/86 prefix and all separators are preserved.
        match = _CN_PHONE_RE.match(value)
        if match is not None:
            prefix = match.group("prefix") or ""
            body = match.group("body")
        else:  # pragma: no cover - defensive, value always comes from the regex
            prefix, body = "", value
        digit_positions = [i for i, ch in enumerate(body) if ch in _DIGITS]
        keep = set(digit_positions[:3]) | set(digit_positions[-4:])
        masked_body = "".join(
            ch if (ch not in _DIGITS or i in keep) else "*"
            for i, ch in enumerate(body)
        )
        return prefix + masked_body

    if etype == "EMAIL":
        local, _, domain = value.partition("@")
        return local[0] + "***@" + domain

    if etype == "IPV4":
        parts = value.split(".")
        return parts[0] + "." + parts[1] + ".*.*"

    return value


def _apply_mask(text, entities):
    pieces = []
    last = 0
    for ent in entities:
        pieces.append(text[last:ent["start"]])
        pieces.append(_mask_entity(ent["type"], text[ent["start"]:ent["end"]]))
        last = ent["end"]
    pieces.append(text[last:])
    return "".join(pieces)


# ---------------------------------------------------------------------------
# Token redaction and safe restore
# ---------------------------------------------------------------------------

def _literal_placeholder_indices(text):
    """Collect per-type indices of placeholder tokens literally in ``text``.

    Newly allocated indices must skip these so a generated token can never
    collide with a placeholder the caller already embedded (the root cause of
    the restore cross-wiring incident).
    """
    used = {etype: set() for etype in ALL_TYPES}
    for match in _PLACEHOLDER_RE.finditer(text):
        etype = match.group(1)
        if etype in used:
            used[etype].add(int(match.group(2)))
    return used


def redact_pii(text, mode="token", types=None):
    """Redact PII entities.

    ``mode="token"`` emits ``<<PII:{TYPE}:{INDEX}>>`` placeholders, reuses one
    token per ``(type, value)`` pair, numbers each type from 1 while skipping
    indices already present literally, and returns the reversible vault.

    ``mode="mask"`` returns type-aware masked text and an empty vault.
    """
    entities = detect_pii(text, types=types)["entities"]

    if mode == "mask":
        return {
            "op": "redact",
            "text": _apply_mask(text, entities),
            "vault": {},
            "entities": entities,
        }

    used_indices = _literal_placeholder_indices(text)
    next_index = {etype: 1 for etype in ALL_TYPES}

    def allocate_index(etype):
        used = used_indices[etype]
        index = next_index[etype]
        while index in used:
            index += 1
        used.add(index)
        next_index[etype] = index + 1
        return index

    vault = {}
    token_for_value = {}
    pieces = []
    last = 0

    for ent in entities:
        key = (ent["type"], ent["value"])
        token = token_for_value.get(key)
        if token is None:
            index = allocate_index(ent["type"])
            token = f"<<PII:{ent['type']}:{index}>>"
            token_for_value[key] = token
            vault[token] = ent["value"]
        pieces.append(text[last:ent["start"]])
        pieces.append(token)
        last = ent["end"]

    pieces.append(text[last:])
    return {
        "op": "redact",
        "text": "".join(pieces),
        "vault": vault,
        "entities": entities,
    }


def restore_pii(text, vault):
    """Single-pass restore of vaulted placeholders.

    The text is scanned once with a single combined matcher (longest vault key
    first, then the placeholder grammar). Every matched registered key is
    replaced by its vault value via a replacement function; replacement output
    is never rescanned, so chained placeholders in vault values cannot trigger
    secondary expansion. Placeholder-shaped tokens absent from the vault are
    left untouched.
    """
    if not isinstance(vault, dict) or not vault:
        return {"op": "restore", "text": text, "restored_count": 0}

    # Longest keys first so a key that is a prefix of another wins correctly.
    keys = sorted(
        (key for key in vault if isinstance(key, str)),
        key=len,
        reverse=True,
    )
    pattern_parts = [re.escape(key) for key in keys]
    pattern_parts.append(_PLACEHOLDER_TOKEN_PATTERN)
    scanner = re.compile("|".join(pattern_parts))

    restored_count = 0

    def _replace(match):
        nonlocal restored_count
        token = match.group(0)
        if token in vault:
            restored_count += 1
            # Function replacement: the returned string is inserted verbatim
            # and is never re-scanned by re.sub.
            return vault[token]
        return token

    restored_text = scanner.sub(_replace, text)
    return {
        "op": "restore",
        "text": restored_text,
        "restored_count": restored_count,
    }


def run_operations(operations):
    """Execute a list of CLI operation objects and return result dicts."""
    results = []
    for item in operations:
        op = item["op"]
        if op == "detect":
            results.append(detect_pii(item["text"], item.get("types")))
        elif op == "redact":
            results.append(
                redact_pii(
                    item["text"],
                    item.get("mode", "token"),
                    item.get("types"),
                )
            )
        elif op == "restore":
            results.append(restore_pii(item["text"], item["vault"]))
        else:
            raise ValueError(f"unsupported op: {op}")
    return results
