"""Basic Digest header parser and URI helpers (prototype)."""


class DigestError(ValueError):
    """Raised on malformed input cases, headers, or arguments."""


def parse_auth_header(header, expected_scheme="Digest"):
    if not isinstance(header, str) or not header.strip():
        raise DigestError("empty header")
    text = header.strip()
    if expected_scheme is not None:
        if not text.startswith(expected_scheme + " "):
            raise DigestError("invalid scheme")
        text = text[len(expected_scheme) + 1:].strip()
    params = {}
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise DigestError("missing =")
        k, _, v = item.partition("=")
        k, v = k.strip().lower(), v.strip()
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1]
        params[k] = v
    return params


def decode_ext_value(value):
    raise DigestError("RFC 8187 username* not implemented in prototype")


def normalize_uri(uri):
    if not isinstance(uri, str) or not uri:
        raise DigestError("invalid uri")
    return uri


def uris_equivalent(auth_uri, request_uri, scheme="https", host=None):
    return auth_uri == request_uri


def uri_in_domain(request_uri, domains, scheme="https", host=None):
    return any(request_uri.startswith(d) for d in domains)


def format_www_authenticate(realm, nonce, domain=("/",), opaque=None, stale=None,
                            algorithm="MD5", qop=("auth",), charset_utf8=False, userhash=False):
    parts = [f'realm="{realm}"', f'domain="{" ".join(domain)}"', f'nonce="{nonce}"']
    if opaque is not None:
        parts.append(f'opaque="{opaque}"')
    if stale is not None:
        parts.append(f"stale={'true' if stale else 'false'}")
    parts.append(f"algorithm={algorithm}")
    if qop:
        parts.append(f'qop="{",".join(qop)}"')
    return "Digest " + ", ".join(parts)


def format_authentication_info(rspauth, qop=None, cnonce=None, nc=None, nextnonce=None):
    return None
