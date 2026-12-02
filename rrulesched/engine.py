import calendar
from datetime import datetime, timedelta


class RRuleError(ValueError):
    pass


def parse_utc(text):
    s = str(text).strip()
    if "T" in s and "-" in s:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")
    return datetime.strptime(s, "%Y%m%dT%H%M%SZ")


def fmt_utc(dt):
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}Z"


def _parse_parts(rrule):
    s = rrule.strip()
    if s.upper().startswith("RRULE:"):
        s = s[6:].strip()
    parts = {}
    for item in s.split(";"):
        if "=" in item:
            k, v = item.split("=", 1)
            parts[k.upper()] = v
    if "FREQ" not in parts:
        raise RRuleError("Missing FREQ")
    return parts


def expand_schedule(case):
    name = case.get("name") or "case"
    try:
        dtstart = parse_utc(case["dtstart"])
        parts = _parse_parts(case["rrule"])
        freq = parts["FREQ"].upper()
        interval = int(parts.get("INTERVAL", "1"))
        count = int(parts["COUNT"]) if "COUNT" in parts else None
        until = parse_utc(parts["UNTIL"]) if "UNTIL" in parts else None
        limit = int(case.get("limit", 50))
        cap = count if count is not None else limit

        out = []
        cur = dtstart
        while len(out) < cap:
            if until is not None and cur > until:
                break
            out.append(cur)
            if freq == "DAILY":
                cur = cur + timedelta(days=interval)
            elif freq == "WEEKLY":
                cur = cur + timedelta(days=7 * interval)
            elif freq == "MONTHLY":
                tot = (cur.year * 12 + cur.month - 1) + interval
                y, m0 = divmod(tot, 12)
                m = m0 + 1
                day = min(cur.day, calendar.monthrange(y, m)[1])
                cur = cur.replace(year=y, month=m, day=day)
            elif freq == "YEARLY":
                y = cur.year + interval
                day = min(cur.day, calendar.monthrange(y, cur.month)[1])
                cur = cur.replace(year=y, day=day)
            else:
                raise RRuleError(f"Unsupported FREQ: {freq}")
        return {"name": name, "valid": True, "error": None, "occurrences": [fmt_utc(x) for x in out]}
    except Exception as exc:
        return {"name": name, "valid": False, "error": str(exc), "occurrences": []}
