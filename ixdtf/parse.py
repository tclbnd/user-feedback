"""RFC 9557 Internet Extended Date/Time Format parsing and resolution.

The resolution rules mirror TC39 Temporal's ``offset`` and
``disambiguation`` options:

* ``offset`` decides how the numeric offset in the date-time interacts
  with the offset of the annotated time zone: ``reject`` (default),
  ``use``, ``prefer`` or ``ignore``.
* ``disambiguation`` resolves local times that are skipped (DST gap) or
  repeated (DST overlap): ``compatible`` (default), ``earlier``,
  ``later`` or ``reject``.

Time-zone calculations use only the standard-library ``zoneinfo``.
"""
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

OFFSET_POLICIES = ("reject", "use", "prefer", "ignore")
DISAMBIGUATIONS = ("compatible", "earlier", "later", "reject")

# RFC 3339 date-time with a mandatory offset (1-9 fractional digits) and
# the RFC 9557 suffix made of zero or more ``[annotation]`` brackets.
DATE_TIME = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?"
    r"([Zz]|[+-]\d{2}:\d{2})((?:\[[^\[\]]*\])*)\Z")
OFFSET = re.compile(r"^([+-])(\d{2}):(\d{2})$")
TAG_KEY = re.compile(r"^[a-z_][a-z0-9_-]*$")
TAG_VALUE = re.compile(r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$")
ZONE_PART = re.compile(r"^[A-Za-z._][A-Za-z0-9._+-]*$")
UTC = timezone.utc


class IxdtfError(Exception):
    """Schema level problem with an input file or call."""


class Reject(Exception):
    """A text-level rejection carrying one of the README error codes."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@lru_cache(maxsize=1)
def _zone_names():
    return frozenset(available_timezones()) | {"UTC"}


def _is_leap(year):
    """Gregorian leap-year rule: divisible by 4, except centuries unless
    divisible by 400."""
    return year % 400 == 0 or (year % 4 == 0 and year % 100 != 0)


def _days_in_month(year, month):
    if month == 2:
        return 29 if _is_leap(year) else 28
    return 30 if month in (4, 6, 9, 11) else 31


def _parse_offset(text):
    """Parse ``±HH:MM`` into a signed :class:`timedelta`.

    Raises ``Reject("SYNTAX")`` for malformed or out-of-range offsets.
    Note that ``-00:00`` yields a zero delta; its special "offset unknown"
    meaning is handled by the caller via the raw token.
    """
    m = OFFSET.match(text)
    if not m or int(m.group(2)) > 23 or int(m.group(3)) > 59:
        raise Reject("SYNTAX")
    minutes = int(m.group(2)) * 60 + int(m.group(3))
    return timedelta(minutes=-minutes if m.group(1) == "-" else minutes)


def _fmt_offset(delta):
    """Format an offset as ``±HH:MM``, appending ``:SS`` when needed."""
    total = int(delta.total_seconds())
    sign = "-" if total < 0 else "+"
    total = abs(total)
    out = f"{sign}{total // 3600:02d}:{total % 3600 // 60:02d}"
    return out + (f":{total % 60:02d}" if total % 60 else "")


def _split_annotations(blob):
    """Split the RFC 9557 suffix into ``(zone, tags)``.

    ``zone`` is ``(raw_name, critical)`` or ``None``; it may only occupy
    the first bracket and is either an IANA name or a ``±HH:MM`` offset.
    ``tags`` is a list of ``(key, value, critical)`` for ``[key=value]``
    annotations.  Lexical problems raise ``Reject("SYNTAX")``.
    """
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
        # A bare bracket is the timezone annotation and must be first.
        if index != 0 or not body:
            raise Reject("SYNTAX")
        if OFFSET.match(body):
            # Validate the range now so offset problems stay SYNTAX-level.
            _parse_offset(body)
        else:
            parts = body.split("/")
            if any(p in (".", "..") or not ZONE_PART.match(p) for p in parts):
                raise Reject("SYNTAX")
        zone = (body, critical)
    return zone, tags


def _resolve_calendar(tags):
    """Resolve repeated ``u-ca`` annotations per RFC 9557 §3.3.

    * No ``u-ca`` -> ``None``.
    * Repeated equal values -> that value.
    * Repeated differing values with a critical occurrence ->
      ``CALENDAR_CONFLICT``.
    * Repeated differing non-critical values -> the first value wins.
    """
    calendars = [(value, critical) for key, value, critical in tags if key == "u-ca"]
    if not calendars:
        return None
    values = [value for value, _ in calendars]
    if len(set(values)) > 1 and any(critical for _value, critical in calendars):
        raise Reject("CALENDAR_CONFLICT")
    return values[0]


def _make_time_zone(name):
    """Build a :class:`tzinfo` for a zone annotation body.

    Accepts a ``±HH:MM`` fixed offset, ``UTC`` or an IANA name present in
    ``zoneinfo.available_timezones()``.  Unknown names raise
    ``Reject("UNKNOWN_TIME_ZONE")``.
    """
    if OFFSET.match(name):
        return timezone(_parse_offset(name))
    if name == "UTC":
        return UTC
    if name in _zone_names():
        try:
            return ZoneInfo(name)
        except (KeyError, ValueError, OSError):
            pass
    raise Reject("UNKNOWN_TIME_ZONE")


def _back_to_wall(utc_naive, tz):
    """Map a naive UTC instant back to naive local wall time in ``tz``."""
    return utc_naive.replace(tzinfo=UTC).astimezone(tz).replace(tzinfo=None)


def _classify_local(local, tz):
    """Classify a naive local time in ``tz``.

    Returns ``(kind, instants)`` where ``kind`` is one of ``"unique"``,
    ``"ambiguous"`` (DST overlap, two real instants) or ``"nonexistent"``
    (DST gap, two fold-derived virtual instants).  ``instants`` are naive
    UTC datetimes ordered ascending.
    """
    fold_instants = []
    round_trips = []
    for fold in (0, 1):
        offset = local.replace(tzinfo=tz, fold=fold).utcoffset()
        instant = local - offset
        fold_instants.append(instant)
        round_trips.append(_back_to_wall(instant, tz) == local)
    i0, i1 = fold_instants
    rt0, rt1 = round_trips
    if rt0 and rt1:
        off0 = local.replace(tzinfo=tz, fold=0).utcoffset()
        off1 = local.replace(tzinfo=tz, fold=1).utcoffset()
        if off0 == off1:
            return "unique", [i0]
        return "ambiguous", sorted((i0, i1))
    if rt0 or rt1:
        return "unique", [i0 if rt0 else i1]
    # Neither fold maps back: the wall time falls in a spring-forward gap.
    return "nonexistent", sorted((i0, i1))


def _disambiguate(local, tz, mode):
    """Resolve a zone-annotated local time using ``disambiguation``."""
    kind, instants = _classify_local(local, tz)
    if kind == "unique":
        return instants[0]
    if mode == "reject":
        raise Reject("AMBIGUOUS_TIME" if kind == "ambiguous" else "NONEXISTENT_TIME")
    if mode == "earlier":
        return instants[0]
    if mode == "later":
        return instants[-1]
    # "compatible" mirrors legacy/Temporal behaviour: for an overlap take
    # the earlier (DST-side) occurrence; for a gap shift forward through
    # the transition (the later virtual instant).
    return instants[0] if kind == "ambiguous" else instants[-1]


def _resolve_zoned(local, delta, tz, zone_critical, offset_policy, mode):
    """Resolve the UTC instant for a numeric text offset + zone annotation."""
    text_instant = local - delta
    # Temporal's consistency test: the offset in effect in the annotated
    # zone at the instant implied by the text offset must equal the text
    # offset.  This also selects the right occurrence in an overlap when
    # the text offset matches one of the two.
    actual = text_instant.replace(tzinfo=UTC).astimezone(tz).utcoffset()
    consistent = actual == delta

    if offset_policy == "ignore":
        return _disambiguate(local, tz, mode)

    # A critical zone annotation asserts the zone/offset agreement; the
    # README mandates rejection for any mismatch except under "ignore".
    if zone_critical and not consistent:
        raise Reject("OFFSET_MISMATCH")

    if offset_policy == "reject":
        if consistent:
            return text_instant
        raise Reject("OFFSET_MISMATCH")
    if offset_policy == "use":
        return text_instant
    if offset_policy == "prefer":
        if consistent:
            return text_instant
        return _disambiguate(local, tz, mode)
    raise IxdtfError(f"unknown offset policy: {offset_policy!r}")


def _format_utc(instant, frac):
    if not 1 <= instant.year <= 9999:
        raise Reject("INVALID_DATE")
    out = (f"{instant.year:04d}-{instant.month:02d}-{instant.day:02d}"
           f"T{instant.hour:02d}:{instant.minute:02d}:{instant.second:02d}")
    return out + (f".{frac}" if frac else "") + "Z"


def parse(text, offset="reject", disambiguation="compatible", *, offset_policy=None):
    """Parse one RFC 9557 / RFC 3339 text into a resolved result dict.

    The second positional argument is the ``offset`` policy (``reject``,
    ``use``, ``prefer``, ``ignore``); ``offset_policy`` is accepted as a
    keyword alias for backwards compatibility with the initial snapshot.
    Raises :class:`Reject` with an error code on text-level rejection and
    :class:`IxdtfError` for invalid option values / non-string input.
    """
    if offset_policy is not None:
        offset = offset_policy
    if not isinstance(text, str):
        raise IxdtfError("text must be a string")
    if offset not in OFFSET_POLICIES:
        raise IxdtfError(f"offset must be one of {OFFSET_POLICIES}")
    if disambiguation not in DISAMBIGUATIONS:
        raise IxdtfError(f"disambiguation must be one of {DISAMBIGUATIONS}")

    m = DATE_TIME.match(text)
    if not m:
        raise Reject("SYNTAX")
    year, month, day, hour, minute, second = (int(m.group(i)) for i in range(1, 7))
    frac = (m.group(7) or "").rstrip("0")
    off_token = m.group(8)

    # Lexical/syntax-level validation first (error code order: SYNTAX).
    delta = timedelta(0) if off_token in ("Z", "z") else _parse_offset(off_token)
    zone, tags = _split_annotations(m.group(9) or "")

    # Calendar date/time validity (INVALID_DATE).  The Gregorian leap rule
    # is enforced here; second=60 (leap second) is accepted as 59.
    if (year < 1 or not 1 <= month <= 12
            or not 1 <= day <= _days_in_month(year, month)
            or hour > 23 or minute > 59 or second > 60):
        raise Reject("INVALID_DATE")

    # Critical unknown extensions (UNKNOWN_CRITICAL) precede calendar
    # conflict and unknown-zone checks in the documented error order.
    for key, _value, critical in tags:
        if critical and key != "u-ca":
            raise Reject("UNKNOWN_CRITICAL")

    calendar = _resolve_calendar(tags)

    zone_name, zone_critical, tz = None, False, None
    if zone is not None:
        zone_name, zone_critical = zone
        tz = _make_time_zone(zone_name)

    try:
        local = datetime(year, month, day, hour, minute, min(second, 59))

        if off_token in ("Z", "z"):
            # ``Z`` is the explicit UTC designator (RFC 9557 §2): it anchors
            # the instant at the given wall components in UTC.  A zone
            # annotation only supplies the display offset; the offset
            # options do not re-resolve an explicit Z.
            instant = local
            offset_known = True
        else:
            # RFC 3339 reserves ``-00:00`` as the unknown-offset marker;
            # its arithmetic delta is still zero.
            offset_known = off_token != "-00:00"
            if tz is None:
                instant = local - delta
            else:
                instant = _resolve_zoned(
                    local, delta, tz, zone_critical, offset, disambiguation)

        utc = _format_utc(instant, frac)

        if tz is not None:
            local_offset = _fmt_offset(
                instant.replace(tzinfo=UTC).astimezone(tz).utcoffset())
        else:
            local_offset = _fmt_offset(delta) if offset_known else None
    except Reject:
        raise
    except (ValueError, OverflowError) as exc:
        # Defensive: any calendar/arithmetic overflow is an invalid date.
        raise Reject("INVALID_DATE") from exc

    return {
        "utc": utc,
        "local_offset": local_offset,
        "offset_known": offset_known,
        "time_zone": zone_name,
        "calendar": calendar,
    }


def evaluate_case(payload):
    """Validate a file payload and evaluate every ``parse`` operation."""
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
            raise IxdtfError('each operation must be {"op": "parse", ...}')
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
