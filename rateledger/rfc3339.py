"""Strict, zero-dependency RFC 3339 timestamp parsing.

The parser is hand-rolled (no ``datetime`` / ``float``) so that fractional
seconds are scaled with pure integer arithmetic and leap seconds can be
merged onto the monotonic UTC second boundary.

Supported grammar (the only accepted shape)::

    YYYY-MM-DD(T|t)HH:MM:SS(.f{1,9})?(Z|z|[+-]HH:MM)

Semantics implemented here mirror the project contract:

* ``Z``/``z`` and ``+00:00`` -> offset 0, known local offset.
* ``-00:00`` (RFC 3339 section 4.3) -> offset 0 but
  ``unknown_local_offset = True``.
* 1..9 fractional digits are right-padded with zeros to 9 digits and kept
  as integer nanoseconds; ``epoch_ms = epoch_ns // 1_000_000``.
* Gregorian month lengths and leap-year rules are checked explicitly.
* ``23:59:60`` is accepted only when the timestamp converts to UTC
  ``23:59:60`` and is normalized (merged) to the next UTC second boundary.
"""

import re

__all__ = ["RateLimitError", "parse_rfc3339"]


class RateLimitError(ValueError):
    """Raised on invalid timestamps, policies, or ledger operations."""


# Strict full-string grammar.  The fractional group is present only when a
# dot followed by 1..9 digits exists; the timezone group is mandatory (no
# naive timestamps and no space separator).
_RFC3339_RE = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})"
    r"[Tt](?P<hour>\d{2}):(?P<minute>\d{2}):(?P<second>\d{2})"
    r"(?:\.(?P<frac>\d{1,9}))?"
    r"(?P<tz>Z|z|[+-]\d{2}:\d{2})$"
)

_DAYS_IN_MONTH = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
_SECONDS_PER_DAY = 86_400
_NANOS_PER_SECOND = 1_000_000_000
_NANOS_PER_MILLISECOND = 1_000_000


def _is_gregorian_leap(year):
    """Gregorian leap-year rule."""
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def _days_from_civil(year, month, day):
    """Days since 1970-01-01 for a Gregorian date (Howard Hinnant's algo)."""
    y = year - (1 if month <= 2 else 0)
    era = y // 400 if y >= 0 else (y - 399) // 400
    year_of_era = y - era * 400
    day_of_year = (153 * (month + (-3 if month > 2 else 9)) + 2) // 5 + day - 1
    day_of_era = year_of_era * 365 + year_of_era // 4 - year_of_era // 100 + day_of_year
    return era * 146_097 + day_of_era - 719_468


def _civil_from_days(days):
    """Inverse of :func:`_days_from_civil`."""
    z = days + 719_468
    era = z // 146_097 if z >= 0 else (z - 146_096) // 146_097
    day_of_era = z - era * 146_097
    year_of_era = (
        (day_of_era - day_of_era // 1460 + day_of_era // 36524 - day_of_era // 146096)
        // 365
    )
    year = year_of_era + era * 400
    day_of_year = day_of_era - (365 * year_of_era + year_of_era // 4 - year_of_era // 100)
    mp = (5 * day_of_year + 2) // 153
    day = day_of_year - (153 * mp + 2) // 5 + 1
    month = mp + (3 if mp < 10 else -9)
    year += 1 if month <= 2 else 0
    return year, month, day


def _format_canonical_utc(utc_sec, frac_ns):
    """Format the normalized UTC second plus trimmed fractional part."""
    day_index, second_of_day = divmod(utc_sec, _SECONDS_PER_DAY)
    year, month, day = _civil_from_days(day_index)
    hour, remainder = divmod(second_of_day, 3600)
    minute, second = divmod(remainder, 60)
    text = (
        f"{year:04d}-{month:02d}-{day:02d}"
        f"T{hour:02d}:{minute:02d}:{second:02d}"
    )
    if frac_ns > 0:
        # Re-expand to exactly 9 digits and drop trailing zeroes so that
        # ".500" -> ".5" while ".050000123" stays ".050000123".
        trimmed = str(frac_ns).zfill(9).rstrip("0")
        text += "." + trimmed
    return text + "Z"


def parse_rfc3339(text):
    """Parse a strict RFC 3339 timestamp into an exact integer descriptor.

    Returns a dict with ``epoch_ms``, ``epoch_ns``, ``offset_minutes``,
    ``unknown_local_offset``, ``leap_second`` and ``canonical_utc``.
    Raises :class:`RateLimitError` for any violation of the strict contract.
    """
    if not isinstance(text, str) or not text:
        raise RateLimitError("timestamp must be a non-empty string")

    match = _RFC3339_RE.match(text)
    if match is None:
        raise RateLimitError(f"invalid RFC 3339 timestamp: {text!r}")

    year = int(match.group("year"))
    month = int(match.group("month"))
    day = int(match.group("day"))
    hour = int(match.group("hour"))
    minute = int(match.group("minute"))
    second = int(match.group("second"))
    frac_digits = match.group("frac")
    tz_token = match.group("tz")

    # ---- Calendar validation (strict Gregorian) -------------------------
    if not 1 <= month <= 12:
        raise RateLimitError(f"invalid month in timestamp: {text!r}")
    max_day = _DAYS_IN_MONTH[month - 1]
    if month == 2 and _is_gregorian_leap(year):
        max_day += 1
    if not 1 <= day <= max_day:
        raise RateLimitError(f"invalid calendar date in timestamp: {text!r}")

    # ---- Time-of-day validation -----------------------------------------
    if hour > 23:
        raise RateLimitError(f"invalid hour in timestamp: {text!r}")
    if minute > 59:
        raise RateLimitError(f"invalid minute in timestamp: {text!r}")
    # 60 is only permitted as a leap second and is validated below against the
    # converted UTC wall clock.
    if second > 60:
        raise RateLimitError(f"invalid second in timestamp: {text!r}")

    # ---- Pure-integer fractional-second scaling -------------------------
    if frac_digits is not None:
        frac_ns = int(frac_digits.ljust(9, "0"))
    else:
        frac_ns = 0

    # ---- Timezone semantics ---------------------------------------------
    unknown_local_offset = False
    if tz_token in ("Z", "z"):
        offset_minutes = 0
    else:
        sign = 1 if tz_token[0] == "+" else -1
        offset_hour = int(tz_token[1:3])
        offset_minute = int(tz_token[4:6])
        if offset_hour > 23 or offset_minute > 59:
            raise RateLimitError(f"timezone offset out of range in timestamp: {text!r}")
        offset_minutes = sign * (offset_hour * 60 + offset_minute)
        # RFC 3339 4.3: "-00:00" means the local offset is unknown; the
        # instant is still computed with a zero offset.
        if tz_token == "-00:00":
            unknown_local_offset = True

    # ---- Convert to a linear UTC second count ---------------------------
    local_day_index = _days_from_civil(year, month, day)
    local_second_of_day = hour * 3600 + minute * 60 + second
    utc_linear = (
        local_day_index * _SECONDS_PER_DAY
        + local_second_of_day
        - offset_minutes * 60
    )

    leap_second = False
    utc_second = utc_linear
    if second == 60:
        # The textual UTC wall clock must be exactly 23:59:60.  Mapping the
        # leap label onto the linear axis yields day_start + 86400; the
        # preceding linear second decomposes to 23:59:59 of the UTC date.
        previous_second = utc_linear - 1
        if previous_second % _SECONDS_PER_DAY != _SECONDS_PER_DAY - 1:
            raise RateLimitError(
                f"leap second 23:59:60 does not convert to UTC 23:59:60: {text!r}"
            )
        leap_second = True
        # Merge onto the monotonic boundary: utc_23_59_59 + 1, i.e. the
        # first second of the following UTC day.
        utc_second = utc_linear

    epoch_ns = utc_second * _NANOS_PER_SECOND + frac_ns
    epoch_ms = epoch_ns // _NANOS_PER_MILLISECOND
    canonical_utc = _format_canonical_utc(utc_second, frac_ns)

    return {
        "epoch_ms": epoch_ms,
        "epoch_ns": epoch_ns,
        "offset_minutes": offset_minutes,
        "unknown_local_offset": unknown_local_offset,
        "leap_second": leap_second,
        "canonical_utc": canonical_utc,
    }

