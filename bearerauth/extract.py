"""Basic Bearer token extractor prototype."""
from urllib.parse import parse_qsl


class BearerConfigError(ValueError):
    """Raised on invalid input cases or configurations."""


def is_valid_b64token(text):
    return isinstance(text, str) and len(text.strip()) > 0


def build_www_authenticate(realm, error=None, error_description=None, scopes=None):
    parts = [f'realm="{realm}"']
    if error:
        parts.append(f'error="{error}"')
    if error_description:
        parts.append(f'error_description="{error_description}"')
    return "Bearer " + ", ".join(parts)


def _get_hdr(headers, target):
    t = target.lower()
    for k, v in headers.items():
        if k.lower() == t:
            return v[0] if isinstance(v, list) and v else v
    return None


def extract_bearer_token(request, policy=None):
    if not isinstance(request, dict) or not isinstance(request.get("headers", {}), dict):
        raise BearerConfigError("request must be an object with headers")
    pol = policy or {}
    realm = pol.get("realm", "api")
    headers = request.get("headers", {})
    auth = _get_hdr(headers, "Authorization")
    if isinstance(auth, str) and auth.startswith("Bearer "):
        tok = auth[7:].strip()
        if tok:
            return {"ok": True, "status": 200, "error": None, "reason": "ok", "source": "header", "token": tok, "www_authenticate": None}
    body = request.get("body", "")
    if body:
        vals = [v for k, v in parse_qsl(body) if k == "access_token"]
        if vals:
            return {"ok": True, "status": 200, "error": None, "reason": "ok", "source": "form", "token": vals[0], "www_authenticate": None}
    query = request.get("query", "")
    if query:
        vals = [v for k, v in parse_qsl(query.lstrip("?")) if k == "access_token"]
        if vals:
            return {"ok": True, "status": 200, "error": None, "reason": "ok", "source": "query", "token": vals[0], "www_authenticate": None}
    return {
        "ok": False, "status": 401, "error": "invalid_token", "reason": "missing_credentials",
        "source": None, "token": None, "www_authenticate": build_www_authenticate(realm, error="invalid_token"),
    }
