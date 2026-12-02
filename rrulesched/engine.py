"""RFC 5545 recurrence expansion engine (dependency free)."""

import calendar
import re
from datetime import date, datetime, time, timedelta


class RRuleError(ValueError):
    pass


WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
FREQUENCIES = {"SECONDLY", "MINUTELY", "HOURLY", "DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
BY_PARTS = {
    "BYSECOND", "BYMINUTE", "BYHOUR", "BYDAY", "BYMONTHDAY",
    "BYYEARDAY", "BYWEEKNO", "BYMONTH", "BYSETPOS",
}
RULE_PARTS = {"FREQ", "UNTIL", "COUNT", "INTERVAL", "WKST"} | BY_PARTS

# Gregorian calendar repeats every 400 years, so a date pattern that can ever
# match will match within one such cycle.  Used to stop scanning impossible
# combinations (e.g. FREQ=MONTHLY;BYMONTH=2;BYMONTHDAY=31) early.
EMPTY_PERIOD_LIMIT = {
    "YEARLY": 401,
    "MONTHLY": 400 * 12 + 1,
    "WEEKLY": 400 * 53 + 1,
    "DAILY": 400 * 366 + 1,
}

BYDAY_RE = re.compile(r"^([+-]?\d{1,2})?(MO|TU|WE|TH|FR|SA|SU)$")


def parse_utc(text):
    """Parse the UTC timestamp formats accepted by the CLI and fixtures."""
    s = str(text).strip()
    if s.endswith(("Z", "z")):
        s = s[:-1]
    formats = (
        "%Y-%m-%dT%H:%M:%S",
        "%Y%m%dT%H%M%S",
        "%Y-%m-%dT%H:%M",
        "%Y%m%dT%H%M",
        "%Y-%m-%d",
        "%Y%m%d",
    )
    for fmt in formats:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    raise RRuleError(f"Invalid UTC timestamp: {text}")


def fmt_utc(dt):
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}Z"


def _parse_parts(rrule):
    s = str(rrule).strip()
    if s.upper().startswith("RRULE:"):
        s = s[6:].strip()
    if not s:
        raise RRuleError("Empty RRULE")
    parts = {}
    for item in s.split(";"):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise RRuleError(f"Invalid RRULE part: {item}")
        key, value = item.split("=", 1)
        key = key.strip().upper()
        value = value.strip()
        if not key or not value:
            raise RRuleError(f"Invalid RRULE part: {item}")
        if key in parts:
            raise RRuleError(f"Duplicate RRULE part: {key}")
        parts[key] = value
    if "FREQ" not in parts:
        raise RRuleError("Missing FREQ")
    unknown = sorted(set(parts) - RULE_PARTS)
    if unknown:
        raise RRuleError(f"Unsupported RRULE part: {unknown[0]}")
    return parts


def _parse_int(raw, name):
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        raise RRuleError(f"Invalid {name}: {raw}")


def _parse_int_list(raw, name, low, high, allow_zero=False):
    values = []
    for token in str(raw).split(","):
        token = token.strip()
        if not token:
            raise RRuleError(f"Invalid {name}: {raw}")
        value = _parse_int(token, name)
        if (value == 0 and not allow_zero) or value < low or value > high:
            raise RRuleError(f"{name} value out of range: {token}")
        values.append(value)
    return values


def _parse_byday(raw):
    specs = []
    for token in str(raw).split(","):
        token = token.strip().upper()
        match = BYDAY_RE.match(token)
        if not match:
            raise RRuleError(f"Invalid BYDAY value: {token}")
        ordinal_text, weekday_text = match.groups()
        ordinal = None
        if ordinal_text is not None:
            ordinal = int(ordinal_text)
            if ordinal == 0 or ordinal < -53 or ordinal > 53:
                raise RRuleError(f"BYDAY ordinal out of range: {token}")
        specs.append((ordinal, WEEKDAYS[weekday_text]))
    if not specs:
        raise RRuleError("Invalid BYDAY value")
    return specs


def _build_options(parts):
    freq = parts["FREQ"].strip().upper()
    if freq not in FREQUENCIES:
        raise RRuleError(f"Unsupported FREQ: {parts['FREQ']}")

    interval = _parse_int(parts.get("INTERVAL", "1"), "INTERVAL")
    if interval < 1:
        raise RRuleError("INTERVAL must be a positive integer")

    count = None
    if "COUNT" in parts:
        count = _parse_int(parts["COUNT"], "COUNT")
        if count < 1:
            raise RRuleError("COUNT must be a positive integer")

    until = None
    if "UNTIL" in parts:
        raw_until = parts["UNTIL"]
        until = parse_utc(raw_until)
        if "T" not in raw_until.upper():
            # A DATE-only UNTIL includes the whole day.
            until = until.replace(hour=23, minute=59, second=59)

    if count is not None and until is not None:
        raise RRuleError("COUNT and UNTIL MUST NOT occur in the same RRULE")

    wkst_text = parts.get("WKST", "MO").strip().upper()
    if wkst_text not in WEEKDAYS:
        raise RRuleError(f"Invalid WKST: {parts.get('WKST')}")

    if "BYWEEKNO" in parts and freq != "YEARLY":
        raise RRuleError("BYWEEKNO is only valid with FREQ=YEARLY")
    if "BYYEARDAY" in parts and freq in ("DAILY", "WEEKLY", "MONTHLY"):
        raise RRuleError("BYYEARDAY is only valid with FREQ=YEARLY")
    if "BYMONTHDAY" in parts and freq == "WEEKLY":
        raise RRuleError("BYMONTHDAY MUST NOT be used with FREQ=WEEKLY")

    byday = _parse_byday(parts["BYDAY"]) if "BYDAY" in parts else None
    if byday is not None:
        has_ordinal = any(ordinal is not None for ordinal, _ in byday)
        if has_ordinal and freq not in ("MONTHLY", "YEARLY"):
            raise RRuleError("Numeric BYDAY is only valid with FREQ=MONTHLY or FREQ=YEARLY")
        if has_ordinal and freq == "YEARLY" and "BYWEEKNO" in parts:
            raise RRuleError("Numeric BYDAY MUST NOT be used together with BYWEEKNO")

    bysetpos = _parse_int_list(parts["BYSETPOS"], "BYSETPOS", -366, 366) if "BYSETPOS" in parts else None
    if bysetpos is not None and not any(k in parts for k in BY_PARTS - {"BYSETPOS"}):
        raise RRuleError("BYSETPOS MUST be used together with another BYxxx rule part")

    return {
        "FREQ": freq,
        "INTERVAL": interval,
        "COUNT": count,
        "UNTIL": until,
        "WKST": WEEKDAYS[wkst_text],
        "BYSECOND": _parse_int_list(parts["BYSECOND"], "BYSECOND", 0, 59, allow_zero=True) if "BYSECOND" in parts else None,
        "BYMINUTE": _parse_int_list(parts["BYMINUTE"], "BYMINUTE", 0, 59, allow_zero=True) if "BYMINUTE" in parts else None,
        "BYHOUR": _parse_int_list(parts["BYHOUR"], "BYHOUR", 0, 23, allow_zero=True) if "BYHOUR" in parts else None,
        "BYDAY": byday,
        "BYMONTHDAY": _parse_int_list(parts["BYMONTHDAY"], "BYMONTHDAY", -31, 31) if "BYMONTHDAY" in parts else None,
        "BYYEARDAY": _parse_int_list(parts["BYYEARDAY"], "BYYEARDAY", -366, 366) if "BYYEARDAY" in parts else None,
        "BYWEEKNO": _parse_int_list(parts["BYWEEKNO"], "BYWEEKNO", -53, 53) if "BYWEEKNO" in parts else None,
        "BYMONTH": _parse_int_list(parts["BYMONTH"], "BYMONTH", 1, 12) if "BYMONTH" in parts else None,
        "BYSETPOS": bysetpos,
    }


def _week1_start(year, wkst):
    """First day of ISO-style week 1 (weeks start on ``wkst``)."""
    jan1 = date(year, 1, 1)
    start = jan1 - timedelta(days=(jan1.weekday() - wkst) % 7)
    if (jan1 - start).days <= 3:
        return start
    return start + timedelta(days=7)


def _weeks_in_year(year, wkst):
    return (_week1_start(year + 1, wkst) - _week1_start(year, wkst)).days // 7


def _week_matches(day, byweekno, wkst):
    """True when ``day`` falls in the requested week of its WKST week-year."""
    if day >= _week1_start(day.year + 1, wkst):
        owner, number = day.year + 1, 1
    elif day < _week1_start(day.year, wkst):
        owner = day.year - 1
        number = (day - _week1_start(owner, wkst)).days // 7 + 1
    else:
        owner = day.year
        number = (day - _week1_start(owner, wkst)).days // 7 + 1
    if number in byweekno:
        return True
    return number - _weeks_in_year(owner, wkst) - 1 in byweekno


def _match_ordinal_in_month(day, ordinal, weekday):
    if day.weekday() != weekday:
        return False
    if ordinal > 0:
        return (day.day - 1) // 7 + 1 == ordinal
    last = calendar.monthrange(day.year, day.month)[1]
    return (last - day.day) // 7 + 1 == -ordinal


def _match_ordinal_in_year(day, ordinal, weekday):
    if day.weekday() != weekday:
        return False
    if ordinal > 0:
        jan1 = date(day.year, 1, 1)
        first = jan1 + timedelta(days=(weekday - jan1.weekday()) % 7)
        return (day - first).days // 7 + 1 == ordinal
    dec31 = date(day.year, 12, 31)
    last = dec31 - timedelta(days=(dec31.weekday() - weekday) % 7)
    return (last - day).days // 7 + 1 == -ordinal


def _match_byday(day, specs, within_month):
    for ordinal, weekday in specs:
        if ordinal is None:
            if day.weekday() == weekday:
                return True
        elif within_month:
            if _match_ordinal_in_month(day, ordinal, weekday):
                return True
        else:
            if _match_ordinal_in_year(day, ordinal, weekday):
                return True
    return False


def _matches_monthday(day, bymonthday):
    if not bymonthday:
        return True
    last = calendar.monthrange(day.year, day.month)[1]
    return day.day in bymonthday or (day.day - last - 1) in bymonthday


def _month_dates(year, month):
    last = calendar.monthrange(year, month)[1]
    return [date(year, month, day) for day in range(1, last + 1)]


def _yearly_dates(year, opts, dtstart):
    bymonth = opts["BYMONTH"]
    byweekno = opts["BYWEEKNO"]
    byyearday = opts["BYYEARDAY"]
    bymonthday = opts["BYMONTHDAY"]
    byday = opts["BYDAY"]
    wkst = opts["WKST"]
    year_length = 366 if calendar.isleap(year) else 365
    if byweekno:
        # Weeks of a period year may include days from the adjacent calendar
        # years (e.g. week 1 can start in December).
        first = _week1_start(year, wkst)
        last = _week1_start(year + 1, wkst)
        span = (last - first).days
    else:
        first = date(year, 1, 1)
        span = year_length
    dates = []
    for offset in range(span):
        day = first + timedelta(days=offset)
        if bymonth and day.month not in bymonth:
            continue
        if byyearday:
            yday = (day - date(year, 1, 1)).days + 1
            if yday not in byyearday and yday - year_length - 1 not in byyearday:
                continue
        if byweekno and not _week_matches(day, byweekno, wkst):
            continue
        if bymonthday and not _matches_monthday(day, bymonthday):
            continue
        if byday is not None:
            if not _match_byday(day, byday, within_month=bool(bymonth)):
                continue
        elif not (byyearday or byweekno or bymonthday):
            if bymonth:
                if day.day != dtstart.day:
                    continue
            elif day.month != dtstart.month or day.day != dtstart.day:
                continue
        elif byweekno and not (byyearday or bymonthday):
            if day.weekday() != dtstart.weekday():
                continue
        dates.append(day)
    return dates


def _monthly_dates(year, month, opts, dtstart):
    bymonth = opts["BYMONTH"]
    bymonthday = opts["BYMONTHDAY"]
    byday = opts["BYDAY"]
    if bymonth and month not in bymonth:
        return []
    dates = []
    for day in _month_dates(year, month):
        if bymonthday and not _matches_monthday(day, bymonthday):
            continue
        if byday is not None and not _match_byday(day, byday, within_month=True):
            continue
        if byday is None and not bymonthday and day.day != dtstart.day:
            continue
        dates.append(day)
    return dates


def _weekly_dates(week_start, opts, dtstart):
    byday = opts["BYDAY"]
    bymonth = opts["BYMONTH"]
    dates = []
    for offset in range(7):
        day = week_start + timedelta(days=offset)
        if bymonth and day.month not in bymonth:
            continue
        if byday is not None:
            if not any(ordinal is None and day.weekday() == weekday for ordinal, weekday in byday):
                continue
        elif day.weekday() != dtstart.weekday():
            continue
        dates.append(day)
    return dates


def _date_allowed(day, opts, dtstart):
    bymonth = opts["BYMONTH"]
    if bymonth and day.month not in bymonth:
        return False
    if opts["BYMONTHDAY"] and not _matches_monthday(day, opts["BYMONTHDAY"]):
        return False
    if opts["BYYEARDAY"]:
        year_length = 366 if calendar.isleap(day.year) else 365
        yday = day.timetuple().tm_yday
        if yday not in opts["BYYEARDAY"] and yday - year_length - 1 not in opts["BYYEARDAY"]:
            return False
    if opts["BYDAY"] is not None:
        if not any(day.weekday() == weekday for _, weekday in opts["BYDAY"]):
            return False
    return True


def _time_values(opts, dtstart):
    hours = sorted(set(opts["BYHOUR"])) if opts["BYHOUR"] else [dtstart.hour]
    minutes = sorted(set(opts["BYMINUTE"])) if opts["BYMINUTE"] else [dtstart.minute]
    seconds = sorted(set(opts["BYSECOND"])) if opts["BYSECOND"] else [dtstart.second]
    return [time(hour, minute, second) for hour in hours for minute in minutes for second in seconds]


def _period_candidates(freq, anchor, opts, dtstart):
    byhour = opts["BYHOUR"]
    byminute = opts["BYMINUTE"]
    bysecond = opts["BYSECOND"]

    if freq in ("YEARLY", "MONTHLY", "WEEKLY", "DAILY"):
        if freq == "YEARLY":
            days = _yearly_dates(anchor.year, opts, dtstart)
        elif freq == "MONTHLY":
            days = _monthly_dates(anchor.year, anchor.month, opts, dtstart)
        elif freq == "WEEKLY":
            days = _weekly_dates(anchor.date(), opts, dtstart)
        else:
            day = anchor.date()
            days = [day] if _date_allowed(day, opts, dtstart) else []
        times = _time_values(opts, dtstart)
        return sorted({datetime.combine(day, moment) for day in days for moment in times})

    day = anchor.date()
    if not _date_allowed(day, opts, dtstart):
        return []
    if freq == "HOURLY":
        if byhour and anchor.hour not in byhour:
            return []
        hours = [anchor.hour]
        minutes = sorted(set(byminute)) if byminute else [dtstart.minute]
        seconds = sorted(set(bysecond)) if bysecond else [dtstart.second]
    elif freq == "MINUTELY":
        if byhour and anchor.hour not in byhour:
            return []
        if byminute and anchor.minute not in byminute:
            return []
        hours = [anchor.hour]
        minutes = [anchor.minute]
        seconds = sorted(set(bysecond)) if bysecond else [dtstart.second]
    else:  # SECONDLY
        if byhour and anchor.hour not in byhour:
            return []
        if byminute and anchor.minute not in byminute:
            return []
        if bysecond and anchor.second not in bysecond:
            return []
        hours = [anchor.hour]
        minutes = [anchor.minute]
        seconds = [anchor.second]
    return sorted({datetime.combine(day, time(hour, minute, second))
                   for hour in hours for minute in minutes for second in seconds})


def _apply_setpos(candidates, setpos):
    if not setpos:
        return candidates
    total = len(candidates)
    selected = set()
    for position in setpos:
        index = position - 1 if position > 0 else total + position
        if 0 <= index < total:
            selected.add(candidates[index])
    return sorted(selected)


def _iter_anchors(freq, dtstart, interval, wkst, floor=None):
    """Yield period anchors in order, optionally fast-forwarded to ``floor``.

    Anchors before ``floor`` only contribute occurrences before that instant,
    so they may be skipped whenever no COUNT is in effect.
    """
    if freq == "YEARLY":
        year = dtstart.year
        # A YEARLY period may contain days of the following calendar year
        # (BYWEEKNO), so start one period early when fast-forwarding.
        if floor is not None and floor.year - 1 > year:
            year += ((floor.year - 1 - year) // interval) * interval
        while True:
            yield datetime(year, 1, 1)
            year += interval
    elif freq == "MONTHLY":
        year, month = dtstart.year, dtstart.month
        if floor is not None:
            delta = (floor.year - year) * 12 + (floor.month - month)
            if delta > 0:
                month += (delta // interval) * interval
                year += (month - 1) // 12
                month = (month - 1) % 12 + 1
        while True:
            yield datetime(year, month, 1)
            month += interval
            year += (month - 1) // 12
            month = (month - 1) % 12 + 1
    elif freq == "WEEKLY":
        day = dtstart.date() - timedelta(days=(dtstart.weekday() - wkst) % 7)
        if floor is not None and floor.date() > day:
            weeks = (floor.date() - day).days // 7
            day += timedelta(days=(weeks // interval) * 7 * interval)
        while True:
            yield datetime.combine(day, time())
            day += timedelta(days=7 * interval)
    elif freq == "DAILY":
        day = dtstart.date()
        if floor is not None and floor.date() > day:
            days = (floor.date() - day).days
            day += timedelta(days=(days // interval) * interval)
        while True:
            yield datetime.combine(day, time())
            day += timedelta(days=interval)
    elif freq == "HOURLY":
        current = dtstart.replace(minute=0, second=0, microsecond=0)
        if floor is not None and floor > current:
            hours = int((floor - current).total_seconds() // 3600)
            current += timedelta(hours=(hours // interval) * interval)
        while True:
            yield current
            current += timedelta(hours=interval)
    elif freq == "MINUTELY":
        current = dtstart.replace(second=0, microsecond=0)
        if floor is not None and floor > current:
            minutes = int((floor - current).total_seconds() // 60)
            current += timedelta(minutes=(minutes // interval) * interval)
        while True:
            yield current
            current += timedelta(minutes=interval)
    else:  # SECONDLY
        current = dtstart.replace(microsecond=0)
        if floor is not None and floor > current:
            seconds = int((floor - current).total_seconds())
            current += timedelta(seconds=(seconds // interval) * interval)
        while True:
            yield current
            current += timedelta(seconds=interval)


def _rule_occurrences(dtstart, opts, limit, window_start, window_end):
    until = opts["UNTIL"]
    count = opts["COUNT"]
    bound = until
    if window_end is not None and (bound is None or window_end < bound):
        bound = window_end

    # Without COUNT the window start can only discard results, so periods
    # entirely before it are skipped instead of being enumerated.
    floor = window_start if count is None else None
    anchors = _iter_anchors(opts["FREQ"], dtstart, opts["INTERVAL"], opts["WKST"], floor)
    result = []
    seen = set()
    idle = 0
    empty_limit = EMPTY_PERIOD_LIMIT.get(opts["FREQ"], 1000000)
    while idle < empty_limit:
        try:
            anchor = next(anchors)
        except (StopIteration, OverflowError, ValueError):
            return result
        if bound is not None and anchor > bound:
            return result
        candidates = _apply_setpos(
            _period_candidates(opts["FREQ"], anchor, opts, dtstart), opts["BYSETPOS"]
        )
        produced = False
        for candidate in candidates:
            if candidate < dtstart:
                continue
            if until is not None and candidate > until:
                continue
            if candidate in seen:
                continue
            seen.add(candidate)
            result.append(candidate)
            produced = True
            if count is not None and len(result) >= count:
                return result
            if count is None and until is None and window_end is None and len(result) >= limit:
                return result
        idle = 0 if produced else idle + 1
    return result


def _parse_timestamp_list(raw, field):
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise RRuleError(f"{field} must be a list of timestamps")
    return [parse_utc(item) for item in raw]


def expand_schedule(case):
    name = case.get("name") or "case"
    try:
        if not isinstance(case, dict):
            raise RRuleError("Schedule must be a JSON object")
        if "dtstart" not in case:
            raise RRuleError("Missing dtstart")
        if "rrule" not in case:
            raise RRuleError("Missing rrule")
        dtstart = parse_utc(case["dtstart"])

        limit = _parse_int(case.get("limit", 50), "limit")
        if limit < 1:
            raise RRuleError("limit must be a positive integer")

        window_start = parse_utc(case["window_start"]) if case.get("window_start") else None
        window_end = parse_utc(case["window_end"]) if case.get("window_end") else None
        if window_start is not None and window_end is not None and window_start > window_end:
            raise RRuleError("window_start must not be after window_end")

        opts = _build_options(_parse_parts(case["rrule"]))
        rdates = _parse_timestamp_list(case.get("rdate"), "rdate")
        exdates = set(_parse_timestamp_list(case.get("exdate"), "exdate"))

        # When the RRULE is bounded by COUNT/UNTIL the window only filters the
        # finished set; otherwise the window bounds generation as well.
        bounded = opts["COUNT"] is not None or opts["UNTIL"] is not None
        gen_start = None if bounded else window_start
        gen_end = opts["UNTIL"] if bounded else window_end
        rule_values = _rule_occurrences(dtstart, opts, limit, gen_start, gen_end)

        merged = set(rule_values) | set(rdates)
        merged -= exdates
        if window_start is not None:
            merged = {value for value in merged if value >= window_start}
        if window_end is not None:
            merged = {value for value in merged if value <= window_end}

        occurrences = sorted(merged)
        if opts["COUNT"] is None and opts["UNTIL"] is None and window_end is None:
            occurrences = occurrences[:limit]

        return {
            "name": name,
            "valid": True,
            "error": None,
            "occurrences": [fmt_utc(value) for value in occurrences],
        }
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "occurrences": []}
