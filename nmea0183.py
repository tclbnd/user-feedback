"""Parse a line-oriented NMEA 0183 navigation and AIS capture."""

import re


class SentenceError(ValueError):
    pass


def frame(raw):
    raw = raw.strip()
    if not raw.startswith((b"$", b"!")) or b"*" not in raw:
        raise SentenceError("FRAME")
    body, checksum = raw[1:].rsplit(b"*", 1)
    if not re.fullmatch(rb"[0-9A-F]{2}", checksum):
        raise SentenceError("FRAME")
    try:
        head, *fields = body.decode("ascii").split(",")
    except UnicodeDecodeError:
        raise SentenceError("FRAME") from None
    return raw[:1], head, fields


def number(text):
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        raise SentenceError("FIELD") from None


def coordinate(text, direction):
    value = number(text)
    return value / 100 if value is not None else None


def position(fields):
    return coordinate(*fields[:2]), coordinate(*fields[2:4])


def optional(value):
    return value or None


def navigation(head, fields, line):
    kind = head[2:]
    base = {"line": line, "type": kind, "talker": head[:2]}
    if kind == "GGA":
        if len(fields) < 9:
            raise SentenceError("FIELD")
        quality = number(fields[5])
        lat, lon = position(fields[1:5])
        return dict(base, time=optional(fields[0]), quality=quality, has_fix=bool(quality),
                    lat=lat, lon=lon, altitude_m=number(fields[8]))
    if kind == "RMC":
        if len(fields) < 9:
            raise SentenceError("FIELD")
        mode = optional(fields[11]) if len(fields) > 11 else None
        lat, lon = position(fields[2:6])
        return dict(base, time=optional(fields[0]), date=optional(fields[8]),
                    mode=mode, has_fix=fields[1] == "A", lat=lat, lon=lon,
                    speed_knots=number(fields[6]), course_deg=number(fields[7]))
    if len(fields) < 8:
        raise SentenceError("FIELD")
    mode = optional(fields[8]) if len(fields) > 8 else None
    return dict(base, mode=mode, valid=True, course_deg=number(fields[0]),
                speed_knots=number(fields[4]), speed_kmh=number(fields[6]))


def ais_frame(head, fields, line):
    if len(fields) != 6:
        raise SentenceError("FIELD")
    total, _, seq, channel, payload, _ = fields
    if total != "1":
        return None
    bits = "".join(format((ord(c) - 48) & 63, "06b") for c in payload)
    return {"type": head, "lines": [line], "channel": channel, "seq": seq or None,
            "bits": bits, "bit_length": len(bits)}


def scan(raw):
    nav, ais, issues = [], [], []
    for line, row in enumerate(raw.split(b"\n"), 1):
        if not row.strip():
            continue
        try:
            prefix, head, fields = frame(row)
            if prefix == b"$" and head[2:] in ("GGA", "RMC", "VTG"):
                nav.append(navigation(head, fields, line))
            elif head in ("AIVDM", "AIVDO"):
                record = ais_frame(head, fields, line)
                if record is not None:
                    ais.append(record)
        except SentenceError as exc:
            issues.append({"line": line, "error": str(exc)})
    return {"navigation": nav, "ais": ais, "issues": issues}
