"""OAuth 2.0 token exchange (RFC 8693) with impersonation and delegation.

Impersonation (no ``actor_token``) mints a token for the subject alone.
Delegation (with ``actor_token``) nests the actor inside the subject token's
``act`` claim so every hop records who is acting on whose behalf.  The
decision order, error codes and output shape follow the repository README.
"""

DEFAULT_MAX_CHAIN_DEPTH = 2
DEFAULT_LIFETIME = 3600
ISSUED_PREFIX = "issued-"


class ExchangeError(ValueError):
    """Invalid input document (schema/structural failure)."""


class Denied(Exception):
    """A single exchange request was rejected with an OAuth 2.0 error code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def parse_scope(text):
    """Split a scope string into its tokens."""
    if not isinstance(text, str):
        return None
    return text.split() or None


def _is_nonempty_str(value):
    return isinstance(value, str) and value != ""


def _is_int(value):
    # bool is a subclass of int but is never a valid timestamp/count here.
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_act(act):
    """Validate an act claim: an object with a non-empty sub and optional act."""
    if act is None:
        return
    if not isinstance(act, dict):
        raise ExchangeError("token act must be an object or null")
    if not _is_nonempty_str(act.get("sub")):
        raise ExchangeError("token act requires a non-empty sub")
    nested = act.get("act")
    if nested is not None:
        _validate_act(nested)


def _validate_token(token):
    if not isinstance(token, dict):
        raise ExchangeError("token entries must be objects")
    if not _is_nonempty_str(token.get("sub")):
        raise ExchangeError("token requires a non-empty sub")
    if not isinstance(token.get("scope"), str):
        raise ExchangeError("token scope must be a string")
    iat = token.get("iat")
    exp = token.get("exp")
    if not _is_int(iat) or iat < 0:
        raise ExchangeError("token iat must be a non-negative integer")
    if not _is_int(exp) or exp <= iat:
        raise ExchangeError("token exp must be an integer strictly greater than iat")
    if token.get("act") is not None:
        _validate_act(token["act"])
    may_act = token.get("may_act")
    if may_act is not None:
        if not isinstance(may_act, dict) or not _is_nonempty_str(may_act.get("sub")):
            raise ExchangeError("token may_act requires a non-empty sub")


def _validate_request(req):
    if not isinstance(req, dict):
        raise ExchangeError("requests entries must be objects")
    if not _is_nonempty_str(req.get("subject_token")):
        raise ExchangeError("request requires a non-empty subject_token")
    now = req.get("now")
    if not _is_int(now) or now < 0:
        raise ExchangeError("request now must be a non-negative integer")
    if req.get("actor_token") is not None and not _is_nonempty_str(req["actor_token"]):
        raise ExchangeError("request actor_token must be a non-empty string")
    if req.get("scope") is not None and not isinstance(req["scope"], str):
        raise ExchangeError("request scope must be a string")
    for field in ("audience", "resource"):
        values = req.get(field)
        if values is not None:
            if not isinstance(values, list) or not values:
                raise ExchangeError("request " + field + " must be a non-empty list")
            if any(not _is_nonempty_str(item) for item in values):
                raise ExchangeError("request " + field + " entries must be non-empty strings")


def validate(doc):
    if not isinstance(doc, dict) or not _is_nonempty_str(doc.get("name")):
        raise ExchangeError("expected a named case")
    policy = doc.get("policy")
    if not isinstance(policy, dict):
        raise ExchangeError("expected a policy object")
    targets = policy.get("targets")
    if not isinstance(targets, list) or not targets:
        raise ExchangeError("policy.targets must be a non-empty list")
    if any(not _is_nonempty_str(target) for target in targets):
        raise ExchangeError("policy.targets entries must be non-empty strings")
    depth = policy.get("max_chain_depth", DEFAULT_MAX_CHAIN_DEPTH)
    if not _is_int(depth) or not 1 <= depth <= 8:
        raise ExchangeError("policy.max_chain_depth must be an integer from 1 to 8")
    lifetime = policy.get("lifetime", DEFAULT_LIFETIME)
    if not _is_int(lifetime) or lifetime <= 0:
        raise ExchangeError("policy.lifetime must be a positive integer")

    tokens = doc.get("tokens")
    if not isinstance(tokens, dict) or not tokens:
        raise ExchangeError("expected a non-empty tokens object")
    if any(not _is_nonempty_str(tid) or tid.startswith(ISSUED_PREFIX) for tid in tokens):
        raise ExchangeError("invalid token ID")
    for token in tokens.values():
        _validate_token(token)

    requests = doc.get("requests")
    if not isinstance(requests, list) or not requests:
        raise ExchangeError("expected a non-empty requests list")
    for req in requests:
        _validate_request(req)

    return doc["name"], targets, depth, lifetime, tokens, requests


class Exchanger:
    def __init__(self, targets, max_depth, lifetime, tokens):
        self.targets = set(targets)
        self.max_depth = max_depth
        self.lifetime = lifetime
        self.tokens = dict(tokens)
        self.issued = 0

    @staticmethod
    def _alive(token, now):
        # Token validity window is the half-open interval [iat, exp).
        return token["iat"] <= now < token["exp"]

    @staticmethod
    def _chain(subject):
        """Return the existing act chain of a token, outer actor first."""
        chain = []
        act = subject.get("act")
        while act is not None:
            chain.append(act["sub"])
            act = act.get("act")
        return chain

    def _resolve(self, token_id, now):
        """Phase 1 (request validity): reference check then lifetime window."""
        token = self.tokens.get(token_id)
        if token is None:
            raise Denied("invalid_request")
        if not self._alive(token, now):
            raise Denied("invalid_grant")
        return token

    def _authorize_delegation(self, subject, actor):
        """Phase 2 (delegation authorization): may_act then chain rules."""
        may_act = subject.get("may_act")
        if may_act is not None and may_act["sub"] != actor["sub"]:
            raise Denied("unauthorized_client")
        identities = self._chain(subject)
        if actor["sub"] == subject["sub"] or actor["sub"] in identities:
            # Every identity in the chain must be unique and exclude the sub.
            raise Denied("invalid_grant")
        if len(identities) + 1 > self.max_depth:
            raise Denied("invalid_grant")

    def exchange(self, req):
        now = req["now"]
        delegation = req.get("actor_token") is not None

        # Phase 1: request validity (token references and lifetime windows).
        subject = self._resolve(req["subject_token"], now)
        actor = self._resolve(req["actor_token"], now) if delegation else None

        # Phase 2: delegation authorization.
        if delegation:
            self._authorize_delegation(subject, actor)
        elif subject.get("act") is not None:
            # A token that already carries an act chain cannot be impersonated.
            raise Denied("invalid_grant")

        # Phase 3: target restriction. audience and resource share one target
        # space and are merged together into the issued token's aud claim.
        audience = set(req.get("audience") or [])
        resources = set(req.get("resource") or [])
        requested_targets = audience | resources
        if not requested_targets <= self.targets:
            raise Denied("invalid_target")

        # Phase 4: scope narrowing.
        subject_scopes = set(parse_scope(subject["scope"]) or [])
        if delegation:
            actor_scopes = set(parse_scope(actor["scope"]) or [])
            granted = subject_scopes & actor_scopes
        else:
            granted = subject_scopes
        requested_scope = req.get("scope")
        requested = granted if requested_scope is None else set(parse_scope(requested_scope) or [])
        if not requested or not requested <= granted:
            raise Denied("invalid_scope")

        # Issue the new token.
        token_id = ISSUED_PREFIX + str(self.issued + 1)
        if delegation:
            act = {"sub": actor["sub"], "act": subject.get("act")}
        else:
            act = None
        participants = [subject, actor] if delegation else [subject]
        remaining = min(token["exp"] - now for token in participants)
        token = {
            "id": token_id,
            "sub": subject["sub"],
            "scope": " ".join(sorted(requested)),
            "aud": sorted(requested_targets) or None,
            "act": act,
            "iat": now,
            "exp": now + min(self.lifetime, remaining),
        }
        self.tokens[token_id] = token
        self.issued += 1
        return token

    def apply(self, req):
        mode = "delegation" if req.get("actor_token") is not None else "impersonation"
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
