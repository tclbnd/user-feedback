"""Basic Set-Cookie parser and simple domain/path helpers."""
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit


class CookieError(ValueError):
    """Raised on invalid input cases or arguments."""


def parse_request_url(url):
    if not isinstance(url, str) or not url:
        raise CookieError("url must be a string")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host:
        raise CookieError("url missing host")
    return parts.scheme.lower(), host, (parts.path or "/"), False


def normalize_public_suffixes(items):
    return frozenset(str(x).lower() for x in (items or []))


def default_path(request_path):
    return "/"


def parse_cookie_date(text):
    try:
        dt = parsedate_to_datetime(text)
        return int(dt.timestamp())
    except Exception:
        return None


def domain_matches(request_host, cookie_domain, host_only):
    if host_only:
        return request_host == cookie_domain
    return request_host == cookie_domain or request_host.endswith(cookie_domain)


def path_matches(request_path, cookie_path):
    return request_path.startswith(cookie_path)


def parse_set_cookie(header, url, now, public_suffixes=frozenset(), api="http"):
    if not isinstance(header, str):
        raise CookieError("set_cookie must be a string")
    scheme, req_host, req_path, _ = parse_request_url(url)
    parts = [p.strip() for p in header.split(";") if p.strip()]
    if not parts or "=" not in parts[0]:
        return None
    name, _, value = parts[0].partition("=")
    name, value = name.strip(), value.strip()
    if not name:
        return None

    domain = req_host
    host_only = True
    path = default_path(req_path)
    secure = False
    http_only = False
    same_site = "Lax"
    max_age = None
    expires_ts = None

    for attr in parts[1:]:
        if "=" in attr:
            k, _, v = attr.partition("=")
            k, v = k.strip().lower(), v.strip()
        else:
            k, v = attr.strip().lower(), ""
        if k == "domain" and v:
            domain = v.lstrip(".").lower()
            host_only = False
        elif k == "path" and v:
            path = v
        elif k == "secure":
            secure = True
        elif k == "httponly":
            http_only = True
        elif k == "samesite" and v:
            same_site = v
        elif k == "max-age":
            try:
                max_age = int(v)
            except ValueError:
                max_age = None
        elif k == "expires":
            expires_ts = parse_cookie_date(v)

    if expires_ts is not None:
        persistent, expiry_time = True, expires_ts
    elif max_age is not None:
        persistent, expiry_time = True, now + max_age
    else:
        persistent, expiry_time = False, None

    return {
        "name": name, "value": value, "domain": domain, "host_only": host_only,
        "path": path, "secure": secure, "http_only": http_only, "same_site": same_site,
        "persistent": persistent, "expiry_time": expiry_time, "scheme": scheme,
    }
