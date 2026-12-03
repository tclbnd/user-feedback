"""Basic RFC 3339 timestamp helper."""
from datetime import datetime, timezone


class RateLimitError(ValueError):
    """Raised on invalid timestamps, policies, or ledger operations."""


def parse_rfc3339(text):
    if not isinstance(text, str) or not text:
        raise RateLimitError("timestamp must be a non-empty string")
    s = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(s)
    except Exception as exc:
        raise RateLimitError(f"invalid timestamp: {text!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    utc_dt = dt.astimezone(timezone.utc)
    off = int((dt.utcoffset().total_seconds()) // 60)
    epoch_ns = int(utc_dt.timestamp() * 1_000_000_000)
    epoch_ms = epoch_ns // 1_000_000
    frac = f".{str(utc_dt.microsecond).zfill(6).rstrip('0')}" if utc_dt.microsecond else ""
    canon = utc_dt.strftime("%Y-%m-%dT%H:%M:%S") + frac + "Z"
    return {
        "epoch_ms": epoch_ms,
        "epoch_ns": epoch_ns,
        "offset_minutes": off,
        "unknown_local_offset": False,
        "leap_second": False,
        "canonical_utc": canon,
    }
