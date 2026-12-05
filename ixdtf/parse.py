"""RFC 9557 Internet Extended Date/Time Format parsing and resolution."""
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

OFFSET_POLICIES = ("reject", "use", "prefer", "ignore")
DISAMBIGUATIONS = ("compatible", "earlier", "later", "reject")
DATE_TIME = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?"
    r"([Zz]|[+-]\d{2}:\d{2})((?:\[[^\[\]]*\])*)$")
OFFSET = re.compile(r"^([+-])(\d{2}):(\d{2})$")
TAG_KEY = re.compile(r"^[a-z_][a-z0-9_-]*$")
TAG_VALUE = re.compile(r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$")
ZONE_PART = re.compile(r"^[A-Za-z._][A-Za-z0-9._+-]*$")
UTC = timezone.utc


class IxdtfError(Exception):
    """Schema level problem with an input file."""


class Reject(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@lru_cache(maxsize=1)
def _zone_names():
    return frozenset(available_timezones()) | {"UTC"}


def _is_leap(year):
    return year % 4 == 0


def _days_in_month(year, month):
    if month == 2:
        return 29 if _is_leap(year) else 28
    return 30 if month in (4, 6, 9, 11) else 31


def _parse_offset(text):
    m = OFFSET.match(text)
    if not m or int(m.group(2)) > 23 or int(m.group(3)) > 59:
        raise Reject("SYNTAX")
    minutes = int(m.group(2)) * 60 + int(m.group(3))
    return timedelta(minutes=-minutes if m.group(1) == "-" else minutes)


def _fmt_offset(delta):
    total = int(delta.total_seconds())
    sign = "-" if total < 0 else "+"
    total = abs(total)
    out = f"{sign}{total // 3600:02d}:{total % 3600 // 60:02d}"
    return out + (f":{total % 60:02d}" if total % 60 else "")


def _split_annotations(blob):
    items = re.findall(r"\[([^\[\]]*)\]", blob)
    zone, tags = None, []
    for index, raw in enumerate(items):
        critical = raw.startswith("!")
        body = raw[1:] if critical else raw
        if "=" in body:
            key, _, value = body.partition("=")
            if not TAG_KEY.match(key) or not TAG_VALUE.match(value):
                raise Reject("SYNTAX")
            tags.append((key, value, critical))
            continue
        if index != 0 or not body:
            raise Reject("SYNTAX")
        if not OFFSET.match(body):
            parts = body.split("/")
            if any(p in (".", "..") or not ZONE_PART.match(p) for p in parts):
                raise Reject("SYNTAX")
        zone = (body, critical)
    return zone, tags


def _calendar(tags):
    values = [v for k, v, _c in tags if k == "u-ca"]
    return values[-1] if values else None


def _offset_at(local, tz, fold):
    return local.replace(tzinfo=tz, fold=fold).utcoffset()


def _candidates(local, tz):
    found = []
    for fold in (0, 1):
        off = _offset_at(local, tz, fold)
        back = (local - off).replace(tzinfo=UTC).astimezone(tz).replace(tzinfo=None)
        if back == local and off not in found:
            found.append(off)
    return found


def _disambiguate(local, tz, cands, mode):
    if len(cands) == 1:
        return local - cands[0]
    if mode == "reject":
        raise Reject("AMBIGUOUS_TIME" if cands else "NONEXISTENT_TIME")
    early, late = local - _offset_at(local, tz, 0), local - _offset_at(local, tz, 1)
    return late if mode == "later" else early


def parse(text, offset_policy="reject", disambiguation="compatible"):
    m = DATE_TIME.match(text)
    if not m:
        raise Reject("SYNTAX")
    year, month, day, hour, minute, second = (int(m.group(i)) for i in range(1, 7))
    frac = (m.group(7) or "").rstrip("0")
    off_text = m.group(8)
    known = off_text not in ("Z", "z")
    offset = _parse_offset(off_text) if off_text not in ("Z", "z") else timedelta(0)
    zone, tags = _split_annotations(m.group(9))
    if (year < 1 or not 1 <= month <= 12 or not 1 <= day <= _days_in_month(year, month)
            or hour > 23 or minute > 59 or second > 60):
        raise Reject("INVALID_DATE")
    calendar = _calendar(tags)
    tz, zone_name, zone_critical = None, None, False
    if zone:
        zone_name, zone_critical = zone
        if OFFSET.match(zone_name):
            tz = timezone(_parse_offset(zone_name))
        elif zone_name in _zone_names():
            tz = ZoneInfo(zone_name)
        else:
            raise Reject("UNKNOWN_TIME_ZONE")
    local = datetime(year, month, day, hour, minute, min(second, 59))
    if tz is None or not known:
        instant = local - offset
    elif offset_policy == "ignore":
        instant = _disambiguate(local, tz, _candidates(local, tz), disambiguation)
    else:
        cands = _candidates(local, tz)
        if offset == _offset_at(local, tz, 0):
            instant = local - offset
        elif zone_critical or offset_policy == "reject":
            raise Reject("OFFSET_MISMATCH")
        elif offset_policy == "use":
            instant = local - offset
        else:
            instant = _disambiguate(local, tz, cands, disambiguation)
    try:
        aware = instant.replace(tzinfo=UTC)
        if tz is not None:
            local_offset = _fmt_offset(aware.astimezone(tz).utcoffset())
        else:
            local_offset = _fmt_offset(offset) if known else None
    except (OverflowError, ValueError):
        raise Reject("INVALID_DATE")
    utc = instant.strftime("%Y-%m-%dT%H:%M:%S") if 1 <= instant.year <= 9999 else None
    if utc is None:
        raise Reject("INVALID_DATE")
    return {
        "utc": utc + (f".{frac}" if frac else "") + "Z",
        "local_offset": local_offset,
        "offset_known": known,
        "time_zone": zone_name,
        "calendar": calendar,
    }


def evaluate_case(payload):
    if not isinstance(payload, dict):
        raise IxdtfError("top level must be an object")
    name = payload.get("name")
    ops = payload.get("operations")
    if not isinstance(name, str) or not name:
        raise IxdtfError("name must be a non-empty string")
    if not isinstance(ops, list) or not ops:
        raise IxdtfError("operations must be a non-empty list")
    results = []
    for op in ops:
        if not isinstance(op, dict) or op.get("op") != "parse":
            raise IxdtfError("each operation must be {\"op\": \"parse\", ...}")
        text = op.get("text")
        policy = op.get("offset", "reject")
        mode = op.get("disambiguation", "compatible")
        if not isinstance(text, str):
            raise IxdtfError("text must be a string")
        if policy not in OFFSET_POLICIES:
            raise IxdtfError(f"offset must be one of {OFFSET_POLICIES}")
        if mode not in DISAMBIGUATIONS:
            raise IxdtfError(f"disambiguation must be one of {DISAMBIGUATIONS}")
        try:
            body = parse(text, policy, mode)
            results.append({"op": "parse", "ok": True, "error_code": None, "input": text, **body})
        except Reject as exc:
            results.append({"op": "parse", "ok": False, "error_code": exc.code, "input": text})
    return {"name": name, "valid": True, "error": None, "results": results}
