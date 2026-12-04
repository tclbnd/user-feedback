"""PII detector, overlap arbitrator, and reversible vault engine.

Implements the validation and redaction rules documented in README.md:

* GB 11643-1999 CN_ID validation (province code, Gregorian birth date,
  ISO 7064 MOD 11-2 check digit).
* ISO/IEC 7812 Luhn validation for bank cards.
* Strict boundary isolation for every candidate span.
* Global overlap arbitration with a deterministic priority order.
* Collision-free token allocation and single-pass restore.
"""

import datetime
import re

ALL_TYPES = ("CN_ID", "BANK_CARD", "EMAIL", "CN_PHONE", "IPV4")

# Lower index means higher arbitration priority.
TYPE_PRIORITY = {name: idx for idx, name in enumerate(ALL_TYPES)}

# GB/T 2260 first-level administrative division codes.  Only codes that are
# valid in the GB 11643 scheme are listed.
_VALID_PROVINCE_CODES = {
    "11", "12", "13", "14", "15",          # 北京 天津 河北 山西 内蒙古
    "21", "22", "23",                      # 辽宁 吉林 黑龙江
    "31", "32", "33", "34", "35", "36", "37",  # 上海 江苏 浙江 安徽 福建 江西 山东
    "41", "42", "43", "44", "45", "46",    # 河南 湖北 湖南 广东 广西 海南
    "50", "51", "52", "53", "54",          # 重庆 四川 贵州 云南 西藏
    "61", "62", "63", "64", "65",          # 陕西 甘肃 青海 宁夏 新疆
    "71",                                  # 台湾
    "81", "82",                            # 香港 澳门
    "91",                                  # 国外
}

# ISO 7064 MOD 11-2 weights and check character table.
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK_CHARS = "10X98765432"

# All numeric-ish candidates use alphanumeric boundary guards so that an
# entity is never cut out of a longer identifier such as a 20 digit serial.
_PATTERNS = {
    "CN_ID": re.compile(r"(?<![0-9A-Za-z])[0-9]{17}[0-9Xx](?![0-9A-Za-z])"),
    # Pure digits, or groups joined by a single space/hyphen.  Group lengths
    # are deliberately unconstrained here; the validator enforces 13..19
    # digits and the regex already rules out repeated separators.
    "BANK_CARD": re.compile(
        r"(?<![0-9A-Za-z])(?:[0-9]{13,19}|[0-9]+(?:[ -][0-9]+)+)(?![0-9A-Za-z])"
    ),
    "EMAIL": re.compile(
        r"(?<![A-Za-z0-9_+.-])"
        r"[A-Za-z0-9_+!#$%&'*/=?^`{|}~-]+(?:\.[A-Za-z0-9_+!#$%&'*/=?^`{|}~-]+)*"
        r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
        r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
        r"\.[A-Za-z]{2,}"
        # Allow ordinary trailing punctuation ("...com.") but not a further
        # domain-like continuation, which would mean we cut a longer host.
        r"(?![A-Za-z0-9_+-])(?!\.[A-Za-z0-9])"
    ),
    "CN_PHONE": re.compile(
        r"(?<![0-9A-Za-z])(?:\+?86[ -]?)?1[3-9][0-9](?:[ -]?[0-9]{4}){2}(?![0-9A-Za-z])"
    ),
    # A leading zero is rejected by the validator.  The dot-aware guard
    # prevents matching subnets inside "v1.2.3.4" or "1.2.3.4.5".
    "IPV4": re.compile(
        r"(?<![0-9A-Za-z.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9A-Za-z.])"
    ),
}

_PLACEHOLDER_RE = re.compile(r"<<PII:([A-Za-z_]+):([0-9]+)>>")
_RESTORE_RE = re.compile(r"<<PII:[A-Za-z_]+:[0-9]+>>")


# ---------------------------------------------------------------------------
# Entity validation
# ---------------------------------------------------------------------------


def _is_valid_cn_id(value):
    """Validate an 18 character Chinese resident identity number."""
    if len(value) != 18:
        return False
    if value[:2] not in _VALID_PROVINCE_CODES:
        return False

    birth = value[6:14]
    if not birth.isdigit():
        return False
    year, month, day = int(birth[:4]), int(birth[4:6]), int(birth[6:8])
    if not 1900 <= year <= 2099:
        return False
    try:
        datetime.date(year, month, day)
    except ValueError:
        return False

    total = sum(int(value[i]) * _ID_WEIGHTS[i] for i in range(17))
    expected = _ID_CHECK_CHARS[total % 11]
    return value[17].upper() == expected


def _luhn_ok(digits):
    total = 0
    for idx, char in enumerate(reversed(digits)):
        digit = ord(char) - 48
        if idx % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _is_valid_bank_card(value):
    digits = re.sub(r"[ -]", "", value)
    return 13 <= len(digits) <= 19 and _luhn_ok(digits)


def _is_valid_email(value):
    local, domain = value.rsplit("@", 1)
    if not local or local[0] == "." or local[-1] == "." or ".." in local:
        return False
    labels = domain.split(".")
    if len(labels) < 2:
        return False
    for label in labels:
        if not 1 <= len(label) <= 63:
            return False
        if label[0] == "-" or label[-1] == "-":
            return False
    tld = labels[-1]
    return len(tld) >= 2 and tld.isalpha()


def _is_valid_cn_phone(value):
    digits = re.sub(r"[ +-]", "", value)
    if len(digits) == 13 and digits.startswith("86"):
        digits = digits[2:]
    return (
        len(digits) == 11
        and digits[0] == "1"
        and "3" <= digits[1] <= "9"
        and digits.isdigit()
    )


def _is_valid_ipv4(value):
    octets = value.split(".")
    if len(octets) != 4:
        return False
    for octet in octets:
        if not octet.isdigit() or not 0 <= int(octet) <= 255:
            return False
        if len(octet) > 1 and octet[0] == "0":
            return False
    return True


_VALIDATORS = {
    "CN_ID": _is_valid_cn_id,
    "BANK_CARD": _is_valid_bank_card,
    "EMAIL": _is_valid_email,
    "CN_PHONE": _is_valid_cn_phone,
    "IPV4": _is_valid_ipv4,
}


# ---------------------------------------------------------------------------
# Detection and global arbitration
# ---------------------------------------------------------------------------


def _collect_candidates(text, enabled):
    candidates = []
    for etype in ALL_TYPES:
        if etype not in enabled:
            continue
        validator = _VALIDATORS[etype]
        for match in _PATTERNS[etype].finditer(text):
            value = match.group(0)
            if not validator(value):
                continue
            candidates.append(
                {
                    "type": etype,
                    "value": value,
                    "start": match.start(),
                    "end": match.end(),
                }
            )
    return candidates


def _arbitrate(candidates):
    """Greedily select a non-overlapping subset using global priorities."""
    ordered = sorted(
        candidates,
        key=lambda ent: (
            -(ent["end"] - ent["start"]),  # longer span first
            ent["start"],                  # earlier start first
            TYPE_PRIORITY[ent["type"]],    # CN_ID > ... > IPV4
        ),
    )
    selected = []
    for candidate in ordered:
        if any(
            not (candidate["end"] <= kept["start"] or candidate["start"] >= kept["end"])
            for kept in selected
        ):
            continue
        selected.append(candidate)
    selected.sort(key=lambda ent: (ent["start"], ent["end"]))
    return selected


def detect_pii(text, types=None):
    enabled = set(ALL_TYPES) if types is None else set(types)
    entities = _arbitrate(_collect_candidates(text, enabled))
    return {"op": "detect", "count": len(entities), "entities": entities}


# ---------------------------------------------------------------------------
# Mask rendering
# ---------------------------------------------------------------------------


def _mask_bank_card(value):
    digit_count = sum(1 for char in value if char.isdigit())
    seen = 0
    out = []
    for char in value:
        if char.isdigit():
            seen += 1
            if seen <= 4 or seen > digit_count - 4:
                out.append(char)
            else:
                out.append("*")
        else:
            out.append(char)
    return "".join(out)


def _mask_cn_phone(value):
    digit_positions = [i for i, char in enumerate(value) if char.isdigit()]
    # The last 11 digits are the phone body; mask its middle four digits (3..6).
    body = digit_positions[-11:]
    mask_at = set(body[3:7])
    return "".join("*" if i in mask_at else char for i, char in enumerate(value))


def _mask_entity(etype, value):
    if etype == "CN_ID":
        return value[:3] + "*" * (len(value) - 7) + value[-4:]
    if etype == "BANK_CARD":
        return _mask_bank_card(value)
    if etype == "CN_PHONE":
        return _mask_cn_phone(value)
    if etype == "EMAIL":
        local, domain = value.rsplit("@", 1)
        return local[0] + "***@" + domain
    if etype == "IPV4":
        parts = value.split(".")
        return ".".join(parts[:2] + ["*", "*"])
    return "***"


# ---------------------------------------------------------------------------
# Redaction and restoration
# ---------------------------------------------------------------------------


def _reserved_indices(text, etype):
    reserved = set()
    for match in _PLACEHOLDER_RE.finditer(text):
        if match.group(1) == etype:
            reserved.add(int(match.group(2)))
    return reserved


def redact_pii(text, mode="token", types=None):
    entities = detect_pii(text, types=types)["entities"]
    if mode == "mask":
        pieces = []
        last = 0
        for ent in entities:
            pieces.append(text[last : ent["start"]])
            pieces.append(_mask_entity(ent["type"], ent["value"]))
            last = ent["end"]
        pieces.append(text[last:])
        return {"op": "redact", "text": "".join(pieces), "vault": {}, "entities": entities}

    vault = {}
    value_to_token = {}
    next_index = {etype: 1 for etype in ALL_TYPES}
    reserved = {
        etype: _reserved_indices(text, etype)
        for etype in ALL_TYPES
    }
    pieces = []
    last = 0
    for ent in entities:
        key = (ent["type"], ent["value"])
        if key not in value_to_token:
            etype = ent["type"]
            idx = next_index[etype]
            while idx in reserved[etype]:
                idx += 1
            next_index[etype] = idx + 1
            token = "<<PII:{}:{}>>".format(etype, idx)
            value_to_token[key] = token
            vault[token] = ent["value"]
        pieces.append(text[last : ent["start"]])
        pieces.append(value_to_token[key])
        last = ent["end"]
    pieces.append(text[last:])
    return {
        "op": "redact",
        "text": "".join(pieces),
        "vault": vault,
        "entities": entities,
    }


def restore_pii(text, vault):
    count = 0

    def replace(match):
        nonlocal count
        token = match.group(0)
        if token in vault:
            count += 1
            return vault[token]
        return token

    # re.sub is a single pass over the original text: text introduced through
    # a replacement value is never scanned again, preventing chain expansion.
    return {
        "op": "restore",
        "text": _RESTORE_RE.sub(replace, text),
        "restored_count": count,
    }


def run_operations(operations):
    results = []
    for item in operations:
        op = item["op"]
        if op == "detect":
            results.append(detect_pii(item["text"], item.get("types")))
        elif op == "redact":
            results.append(redact_pii(item["text"], item.get("mode", "token"), item.get("types")))
        elif op == "restore":
            results.append(restore_pii(item["text"], item["vault"]))
        else:
            raise ValueError(f"unsupported op: {op}")
    return results
