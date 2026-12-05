"""Exchange a subject token for a new token."""

DEFAULT_MAX_CHAIN_DEPTH = 2
DEFAULT_LIFETIME = 3600
ISSUED_PREFIX = "issued-"


class ExchangeError(ValueError):
    """Invalid input document."""


class Denied(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def parse_scope(text):
    """Split a scope string into its tokens."""
    if not isinstance(text, str):
        return None
    return text.split() or None


def validate(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise ExchangeError("expected a named case")
    policy = doc["policy"]
    tokens = doc.get("tokens")
    requests = doc.get("requests")
    if not isinstance(tokens, dict) or not tokens:
        raise ExchangeError("expected a non-empty tokens object")
    if any(not tid or tid.startswith(ISSUED_PREFIX) for tid in tokens):
        raise ExchangeError("invalid token ID")
    if not isinstance(requests, list) or not requests:
        raise ExchangeError("expected a non-empty requests list")
    depth = policy.get("max_chain_depth", DEFAULT_MAX_CHAIN_DEPTH)
    lifetime = policy.get("lifetime", DEFAULT_LIFETIME)
    return doc["name"], policy["targets"], depth, lifetime, tokens, requests


class Exchanger:
    def __init__(self, targets, max_depth, lifetime, tokens):
        self.targets = set(targets)
        self.lifetime = lifetime
        self.tokens = dict(tokens)
        self.issued = 0

    def exchange(self, req):
        if req.get("actor_token") is not None:
            raise Denied("invalid_request")
        subject = self.tokens.get(req["subject_token"])
        if subject is None:
            raise Denied("invalid_request")
        audience = set(req.get("audience") or [])
        if not audience <= self.targets:
            raise Denied("invalid_target")

        granted = set(parse_scope(subject["scope"]) or [])
        scope = req.get("scope")
        requested = granted if scope is None else set(parse_scope(scope) or [])
        if not requested or not requested <= granted:
            raise Denied("invalid_scope")

        now = req["now"]
        token_id = f"{ISSUED_PREFIX}{self.issued + 1}"
        token = {
            "id": token_id,
            "sub": subject["sub"],
            "scope": " ".join(sorted(requested)),
            "aud": sorted(audience) or None,
            "act": None,
            "iat": now,
            "exp": now + self.lifetime,
        }
        self.tokens[token_id] = token
        self.issued += 1
        return token

    def apply(self, req):
        mode = "impersonation" if req.get("actor_token") is None else "delegation"
        try:
            token = self.exchange(req)
        except Denied as exc:
            return {"mode": mode, "ok": False, "error": exc.code, "token": None}
        return {"mode": mode, "ok": True, "error": None, "token": token}


def evaluate_case(doc):
    name, targets, depth, lifetime, tokens, requests = validate(doc)
    exchanger = Exchanger(targets, depth, lifetime, tokens)
    results = [exchanger.apply(req) for req in requests]
    return {"name": name, "valid": True, "error": None, "results": results,
            "issued": exchanger.issued}
