"""RFC 6265bis-compatible Set-Cookie parsing and domain/path/date helpers.

The helpers in this module are intentionally zero-dependency and implement
the lenient date parsing (RFC 6265 section 5.1.1), the default-path algorithm
(section 5.1.4) and the domain/path matching rules used by the cookie engine.
"""
import datetime as _dt
import ipaddress
import re
from urllib.parse import urlsplit


class CookieError(ValueError):
    """Raised on invalid case schema or request arguments."""


# Maximum accepted size of a raw Set-Cookie header in UTF-8 bytes.
MAX_SET_COOKIE_BYTES = 4096

# Control characters that reject a Set-Cookie header outright:
#   0x00-0x08, 0x0A-0x1F and 0x7F.  HTAB (0x09) is allowed as OWS.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")

# A single DNS label (letters/digits/hyphen, no leading/trailing hyphen).
_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")

# HH:MM:SS time token used by the lenient Expires parser.
_TIME_RE = re.compile(r"(\d{1,2}):(\d{1,2}):(\d{1,2})")

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_MAX_AGE_RE = re.compile(r"^-?[0-9]+$")


def _strip_ows(value):
    """Strip leading/trailing SP and HTAB only (RFC OWS), never quotes."""
    if not isinstance(value, str):
        return value
    return value.strip(" \t")


def has_rejected_control_char(text):
    """Return True when ``text`` contains a forbidden control character."""
    return bool(_CONTROL_RE.search(text))


def is_ip_literal(host):
    """Return True if ``host`` is an IPv4 or IPv6 literal (brackets removed)."""
    if not isinstance(host, str) or not host:
        return False
    candidate = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return True


def is_valid_host(host):
    """Validate a request host / cookie domain syntactically.

    IP literals (IPv4/IPv6) and LDH DNS names (including single labels such
    as ``localhost``) are accepted; empty labels and trailing dots are not.
    """
    if not isinstance(host, str) or not host:
        return False
    if is_ip_literal(host):
        return True
    if len(host) > 253:
        return False
    labels = host.split(".")
    if any(not label for label in labels):
        return False
    return all(_LABEL_RE.match(label) for label in labels)


def normalize_public_suffixes(items):
    """Normalize configured public suffixes to a lower-cased frozenset.

    Each entry is lower-cased and at most one optional leading ``.`` is
    stripped.  Single-label hostnames are always treated as public suffixes by
    the engine regardless of this configuration.
    """
    suffixes = set()
    for item in items or ():
        if isinstance(item, str):
            value = item.lower()
        else:
            value = str(item).lower()
        if value.startswith("."):
            value = value[1:]
        if value:
            suffixes.add(value)
    return frozenset(suffixes)


def parse_request_url(url):
    """Parse and strictly validate a cookie request URL.

    Returns ``(scheme, host, path, is_ip)`` where ``scheme`` is lower-cased
    ``http``/``https``, ``host`` is lower-cased and bracket-free, ``path`` is
    the URL path (always starting with ``/``) and ``is_ip`` marks an IP
    literal host.  Raises :class:`CookieError` for invalid URLs.
    """
    if not isinstance(url, str) or not url:
        raise CookieError("url must be a non-empty string")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise CookieError("url must not contain whitespace or control characters")
    try:
        parts = urlsplit(url)
    except ValueError as exc:  # pragma: no cover - urlsplit is liberal
        raise CookieError(f"invalid url: {exc}") from exc

    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise CookieError("url scheme must be http or https")

    host = (parts.hostname or "").lower()
    if not host:
        raise CookieError("url is missing a valid host")
    if not is_valid_host(host):
        raise CookieError(f"url has an invalid host: {host!r}")

    try:
        port = parts.port
    except ValueError as exc:
        raise CookieError(f"url has an invalid port: {exc}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise CookieError("url port must be in the range 1..65535")

    path = parts.path or "/"
    if not path.startswith("/"):
        path = "/"
    return scheme, host, path, is_ip_literal(host)


def default_path(request_path):
    """Compute the default cookie path per RFC 6265 section 5.1.4."""
    if not isinstance(request_path, str) or not request_path.startswith("/"):
        return "/"
    rightmost = request_path.rfind("/")
    if rightmost <= 0:
        # Empty path or a single leading slash (e.g. "/login").
        return "/"
    return request_path[:rightmost]


def parse_cookie_date(text):
    """Parse an Expires value with the RFC 6265 section 5.1.1 lenient rules.

    Returns an integer UTC epoch second, or ``None`` when no valid date/time
    can be recovered.  Two-digit years follow ``00..69 -> 2000..2069`` and
    ``70..99 -> 1970..1999``; the resulting year must be at least 1601 and the
    date must be a real calendar date with ``HH:MM:SS``.
    """
    if not isinstance(text, str) or not text.strip():
        return None

    time_match = _TIME_RE.search(text)
    if time_match is None:
        return None
    hour = int(time_match.group(1))
    minute = int(time_match.group(2))
    second = int(time_match.group(3))
    if hour > 23 or minute > 59 or second > 59:
        return None

    # Remove the recognized time span so its digits cannot be mistaken for the
    # day-of-month or year.
    remainder = text[:time_match.start()] + " " + text[time_match.end():]
    tokens = [token for token in re.split(r"[^0-9A-Za-z]+", remainder) if token]

    day = None
    month = None
    year = None

    for token in tokens:
        lower = token.lower()
        month_number = _MONTHS.get(lower)
        if month_number is None and len(lower) >= 3 and lower[:3] in _MONTHS:
            month_number = _MONTHS[lower[:3]]
        if month_number is not None:
            if month is None:
                month = month_number
            continue

        if token.isdigit():
            number = int(token)
            if day is None and len(token) <= 2 and 1 <= number <= 31:
                day = number
            elif year is None:
                if len(token) <= 2:
                    year = 2000 + number if number <= 69 else 1900 + number
                else:
                    year = number
                if year < 1601:
                    return None

    if day is None or month is None or year is None or year < 1601:
        return None

    try:
        parsed = _dt.datetime(
            year, month, day, hour, minute, second, tzinfo=_dt.timezone.utc
        )
    except ValueError:
        # e.g. 31 February.
        return None
    return int(parsed.timestamp())


def domain_matches(request_host, cookie_domain, host_only):
    """RFC 6265 section 5.1.3 domain matching with a label boundary."""
    request_host = (request_host or "").lower()
    cookie_domain = (cookie_domain or "").lower()

    # IP literals only match exactly; suffix matching must not turn
    # 192.168.1.10 into a match for Domain=168.1.10.
    if is_ip_literal(request_host):
        return request_host == cookie_domain

    if host_only:
        return request_host == cookie_domain
    if request_host == cookie_domain:
        return True
    return request_host.endswith("." + cookie_domain)


def path_matches(request_path, cookie_path):
    """RFC 6265 section 5.1.4 path matching."""
    if not isinstance(request_path, str) or not isinstance(cookie_path, str):
        return False
    if request_path == cookie_path:
        return True
    if not request_path.startswith(cookie_path):
        return False
    # The cookie path ends with a slash, so every request below it matches.
    if cookie_path.endswith("/"):
        return True
    # Otherwise the first character of the request path outside the cookie
    # path must itself be a slash (prevents /app matching /apple).
    return request_path[len(cookie_path):len(cookie_path) + 1] == "/"


def _canonical_same_site(value):
    """Normalize a SameSite attribute value; unknown values default to Lax."""
    if value is None:
        return "Lax"
    normalized = _strip_ows(value).lower()
    if normalized == "strict":
        return "Strict"
    if normalized == "lax":
        return "Lax"
    if normalized == "none":
        return "None"
    return "Lax"


def parse_set_cookie(header, url, now, public_suffixes=frozenset(), api="http"):
    """Parse and validate one ``Set-Cookie`` header.

    Returns a candidate dict ready for the jar state machine, or ``None`` when
    the header must be rejected at the protocol level (length/control chars,
    malformed name/value, failed domain/security-prefix/SameSite rules).

    ``api`` is accepted for interface compatibility; script-context HttpOnly
    isolation that depends on jar state is enforced by :class:`CookieJar`.
    """
    if not isinstance(header, str):
        raise CookieError("set_cookie must be a string")
    if not isinstance(now, int) or isinstance(now, bool) or now < 0:
        raise CookieError("now must be a non-negative integer")

    suffixes = normalize_public_suffixes(public_suffixes)

    # --- Wire-level rejection: size and control characters ---------------
    if len(header.encode("utf-8")) > MAX_SET_COOKIE_BYTES:
        return None
    if has_rejected_control_char(header):
        return None

    scheme, req_host, req_path, req_is_ip = parse_request_url(url)

    # --- Split the cookie-pair and attributes ----------------------------
    segments = header.split(";")
    first_pair = _strip_ows(segments[0])

    if "=" in first_pair:
        name_raw, _, value_raw = first_pair.partition("=")
        name = _strip_ows(name_raw)
        value = _strip_ows(value_raw)
        nameless = False
    else:
        # Nameless cookie: the whole first token is the value and the name is
        # the empty string; it serializes on send as the bare value.
        name = ""
        value = first_pair
        nameless = True

    if not name and not nameless:
        return None
    if value == "":
        return None
    if nameless and value.lower().startswith(("__secure-", "__host-")):
        # A prefix token carried in the value position would bypass the
        # name-based security-prefix checks; reject it.
        return None

    domain_attr = None
    path_attr = None
    domain_seen = False
    path_seen = False
    secure = False
    http_only = False
    same_site_raw = None
    # For Max-Age/Expires the last *valid* occurrence wins; malformed repeats
    # are ignored without discarding an earlier usable value.
    max_age = None
    expires_ts = None

    for segment in segments[1:]:
        if "=" in segment:
            key_raw, _, value_raw = segment.partition("=")
            key = _strip_ows(key_raw).lower()
            attr_value = _strip_ows(value_raw)
        else:
            key = _strip_ows(segment).lower()
            attr_value = ""
        if not key:
            continue

        if key == "domain":
            domain_seen = True
            domain_attr = attr_value
        elif key == "path":
            path_seen = True
            path_attr = attr_value
        elif key == "secure":
            secure = True
        elif key == "httponly":
            http_only = True
        elif key == "samesite":
            same_site_raw = attr_value
        elif key == "max-age":
            if _MAX_AGE_RE.match(attr_value):
                max_age = int(attr_value)
        elif key == "expires":
            parsed_date = parse_cookie_date(attr_value)
            if parsed_date is not None:
                expires_ts = parsed_date
        # Unknown attribute names are ignored.

    # --- Expiration: Max-Age takes precedence over Expires ---------------
    if max_age is not None:
        persistent = True
        expiry_time = now + max_age
    elif expires_ts is not None:
        persistent = True
        expiry_time = expires_ts
    else:
        persistent = False
        expiry_time = None

    # --- SameSite normalization and None/Secure coupling ------------------
    same_site = _canonical_same_site(same_site_raw)
    if same_site == "None" and not secure:
        return None

    # --- Secure attribute over a non-secure origin ------------------------
    if secure and scheme != "https":
        return None

    # --- Domain canonicalization and scope validation --------------------
    if domain_attr:
        domain = domain_attr
        # Strip at most one leading dot.
        if domain.startswith("."):
            domain = domain[1:]
        domain = domain.lower()

        if not domain or domain.endswith(".") or not is_valid_host(domain):
            return None

        if req_is_ip:
            # For IP literal request hosts only an exact IP Domain matches and
            # the cookie is always host-only.
            if domain != req_host:
                return None
            host_only = True
        elif not domain_matches(req_host, domain, host_only=False):
            return None
        elif domain in suffixes or "." not in domain:
            # Public suffix (configured entry or any single-label name).
            if domain == req_host:
                # Domain equal to the request host: downgrade to host-only.
                host_only = True
            else:
                return None
        else:
            host_only = False
    else:
        # Empty/missing Domain: host-only cookie scoped to the request host.
        domain = req_host
        host_only = True

    # --- Path resolution --------------------------------------------------
    if path_seen and path_attr and path_attr.startswith("/"):
        path = path_attr
    else:
        path = default_path(req_path)

    # --- Security prefixes (case-insensitive) -----------------------------
    lowered_name = name.lower()
    if lowered_name.startswith("__host-"):
        if not secure or scheme != "https":
            return None
        if domain_seen and domain_attr:
            # __Host- cookies must not carry a non-empty Domain attribute.
            return None
        if not (path_seen and path_attr == "/"):
            # __Host- cookies require an explicit Path=/ .
            return None
    elif lowered_name.startswith("__secure-"):
        if not secure or scheme != "https":
            return None

    return {
        "name": name,
        "value": value,
        "domain": domain,
        "host_only": host_only,
        "path": path,
        "secure": secure,
        "http_only": http_only,
        "same_site": same_site,
        "persistent": persistent,
        "expiry_time": expiry_time,
        "scheme": scheme,
    }
