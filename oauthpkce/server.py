"""OAuth 2.0 + PKCE authorization server.

The implementation follows RFC 6749, RFC 7636, RFC 7009, RFC 7662 and the
refresh-token rotation guidance of the OAuth 2.0 Security BCP.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
from urllib.parse import urlsplit


class OAuthSchemaError(ValueError):
    """Raised when clients, config, or event schema is invalid."""


# RFC 7636 section 6.1: verifiers/plain challenges use unreserved URI characters.
_PLAIN_PKCE_RE = re.compile(r"^[A-Za-z0-9._~-]+$")
# An S256 challenge is unpadded base64url: exactly 43 characters for SHA-256.
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_DEFAULT_TTLS = {"code_ttl": 60, "access_ttl": 300, "refresh_ttl": 3600}


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_str(mapping: dict, key: str, *, nonempty: bool = False) -> str:
    if key not in mapping:
        raise OAuthSchemaError(f"{key} is required")
    value = mapping[key]
    if not isinstance(value, str):
        raise OAuthSchemaError(f"{key} must be a string")
    if nonempty and not value:
        raise OAuthSchemaError(f"{key} must be non-empty")
    return value


def _valid_redirect_uri(uri) -> bool:
    """Return True for an absolute redirect URI without a fragment."""
    if not isinstance(uri, str) or not uri:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in uri):
        return False
    # RFC 6749 section 3.1.2: no fragment component.  Checking the raw string
    # also rejects an explicitly empty fragment ("https://example/cb#").
    if "#" in uri:
        return False
    try:
        parts = urlsplit(uri)
    except ValueError:
        return False
    if not parts.scheme:
        return False
    if parts.scheme.lower() in ("http", "https") and not parts.netloc:
        return False
    return True


def _validate_clients(clients):
    if not isinstance(clients, list) or not clients:
        raise OAuthSchemaError("clients must be a non-empty list")

    validated = []
    seen_ids = set()
    for raw in clients:
        if not isinstance(raw, dict):
            raise OAuthSchemaError("client entries must be objects")

        client_id = _require_str(raw, "client_id", nonempty=True)
        if any(ch.isspace() for ch in client_id):
            raise OAuthSchemaError("client_id must not contain whitespace")
        if client_id in seen_ids:
            raise OAuthSchemaError("duplicate client_id")
        seen_ids.add(client_id)

        client_type = _require_str(raw, "client_type")
        if client_type not in ("public", "confidential"):
            raise OAuthSchemaError("client_type must be public or confidential")

        secret = raw.get("client_secret")
        if client_type == "confidential":
            if not isinstance(secret, str) or not secret:
                raise OAuthSchemaError("confidential clients require client_secret")
        else:
            if "client_secret" in raw and secret is not None:
                raise OAuthSchemaError("public clients must not have a client_secret")

        redirect_uris = raw.get("redirect_uris")
        if not isinstance(redirect_uris, list) or not redirect_uris:
            raise OAuthSchemaError("redirect_uris must be a non-empty list")
        seen_uris = set()
        for uri in redirect_uris:
            if not _valid_redirect_uri(uri):
                raise OAuthSchemaError("invalid redirect_uri")
            if uri in seen_uris:
                raise OAuthSchemaError("duplicate redirect_uri")
            seen_uris.add(uri)

        allowed_scopes = raw.get("allowed_scopes")
        if not isinstance(allowed_scopes, list) or not allowed_scopes:
            raise OAuthSchemaError("allowed_scopes must be a non-empty list")
        seen_scopes = set()
        for scope in allowed_scopes:
            if not isinstance(scope, str) or not scope:
                raise OAuthSchemaError("allowed_scopes entries must be non-empty strings")
            if any(ch.isspace() for ch in scope):
                raise OAuthSchemaError("scope tokens must not contain whitespace")
            if scope in seen_scopes:
                raise OAuthSchemaError("duplicate scope")
            seen_scopes.add(scope)

        require_pkce = raw.get("require_pkce")
        if require_pkce is None:
            # Public clients cannot keep a secret, so PKCE is mandatory by
            # default (RFC 7636 section 2.1 / Security BCP).
            require_pkce = client_type == "public"
        elif not isinstance(require_pkce, bool):
            raise OAuthSchemaError("require_pkce must be a boolean")

        allow_plain_pkce = raw.get("allow_plain_pkce")
        if allow_plain_pkce is None:
            allow_plain_pkce = False
        elif not isinstance(allow_plain_pkce, bool):
            raise OAuthSchemaError("allow_plain_pkce must be a boolean")

        client = dict(raw)
        client["require_pkce"] = require_pkce
        client["allow_plain_pkce"] = allow_plain_pkce
        validated.append(client)

    return {c["client_id"]: c for c in validated}


def _validate_config(config):
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise OAuthSchemaError("config must be an object")
    unknown = set(config) - set(_DEFAULT_TTLS)
    if unknown:
        raise OAuthSchemaError(f"unknown config keys: {sorted(unknown)}")
    values = dict(_DEFAULT_TTLS)
    for key in _DEFAULT_TTLS:
        if key in config:
            value = config[key]
            if not _is_int(value) or value <= 0:
                raise OAuthSchemaError(f"{key} must be a positive integer")
            values[key] = value
    return values


def _parse_scopes(scope) -> list:
    """Split an OAuth scope string on ASCII spaces, preserving order."""
    if not isinstance(scope, str):
        raise OAuthSchemaError("scope must be a string")
    out = []
    for token in scope.split(" "):
        if token and token not in out:
            out.append(token)
    return out


def _valid_pkce_challenge(challenge: str, method: str) -> bool:
    if method == "S256":
        return len(challenge) == 43 and bool(_B64URL_RE.fullmatch(challenge))
    if method == "plain":
        # RFC 7636 section 4.1: 43..128 unreserved characters.
        return 43 <= len(challenge) <= 128 and bool(_PLAIN_PKCE_RE.fullmatch(challenge))
    return False


class OAuthServer:
    def __init__(self, clients: list[dict], config: dict | None = None):
        cfg = _validate_config(config)
        self.code_ttl = cfg["code_ttl"]
        self.access_ttl = cfg["access_ttl"]
        self.refresh_ttl = cfg["refresh_ttl"]
        self.clients = _validate_clients(clients)
        self.codes: dict[str, dict] = {}
        # All issued access and refresh tokens, keyed by token value.
        self.tokens: dict[str, dict] = {}
        self._code_seq = 0
        self._tok_seq = 0

    # ------------------------------------------------------------------
    # helpers
    def _authenticate_client(self, client_id, secret):
        client = self.clients.get(client_id) if isinstance(client_id, str) else None
        if client is None:
            return None
        if client["client_type"] == "confidential":
            if not isinstance(secret, str):
                return None
            if not hmac.compare_digest(secret, client["client_secret"]):
                return None
        return client

    def _revoke_family(self, family_id: str) -> None:
        for rec in self.tokens.values():
            if rec.get("family_id") == family_id:
                rec["revoked"] = True

    @staticmethod
    def _token_active(rec: dict, now: int) -> bool:
        # A rotated refresh token has already been consumed and can no longer
        # be used, so it is not "active" for introspection purposes either.
        return (
            not rec.get("revoked", False)
            and not rec.get("rotated", False)
            and now < rec["exp"]
        )

    def _issue_tokens(self, family_id, client_id, user_id, scopes, now):
        self._tok_seq += 1
        seq = self._tok_seq
        access_token = f"at_{seq}"
        refresh_token = f"rt_{seq}"
        self.tokens[access_token] = {
            "token_type": "access_token",
            "client_id": client_id,
            "user_id": user_id,
            "scopes": list(scopes),
            "exp": now + self.access_ttl,
            "revoked": False,
            "family_id": family_id,
        }
        self.tokens[refresh_token] = {
            "token_type": "refresh_token",
            "client_id": client_id,
            "user_id": user_id,
            "scopes": list(scopes),
            "exp": now + self.refresh_ttl,
            "revoked": False,
            "rotated": False,
            "family_id": family_id,
        }
        return access_token, refresh_token

    @staticmethod
    def _verify_pkce(record: dict, verifier) -> bool:
        challenge = record.get("code_challenge")
        if challenge is None:
            # This authorization code was not bound to a PKCE challenge.
            return True
        if not isinstance(verifier, str):
            return False
        # RFC 7636 section 4.1: the verifier itself must be well formed.
        if not (43 <= len(verifier) <= 128 and _PLAIN_PKCE_RE.fullmatch(verifier)):
            return False
        method = record["code_challenge_method"]
        if method == "S256":
            digest = hashlib.sha256(verifier.encode("utf-8")).digest()
            computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            return hmac.compare_digest(computed, challenge)
        return hmac.compare_digest(verifier, challenge)

    # ------------------------------------------------------------------
    # event validation
    @staticmethod
    def _validate_event(event: dict) -> int:
        if not isinstance(event, dict):
            raise OAuthSchemaError("event must be an object")
        now = event.get("now")
        if not _is_int(now):
            raise OAuthSchemaError("now must be an integer")
        if not isinstance(event.get("action"), str):
            raise OAuthSchemaError("action must be a string")
        return now

    # ------------------------------------------------------------------
    # actions
    def _authorize(self, event: dict, now: int) -> dict:
        # Presence and type are schema concerns; *value* validity (unknown
        # client, unknown redirect URI, ...) is reported as an OAuth error.
        client_id = _require_str(event, "client_id")
        redirect_uri = _require_str(event, "redirect_uri")
        scope = _require_str(event, "scope")
        _require_str(event, "user_id")
        state = event.get("state")
        if state is not None and not isinstance(state, str):
            raise OAuthSchemaError("state must be a string")

        challenge = event.get("code_challenge")
        if challenge is not None and not isinstance(challenge, str):
            raise OAuthSchemaError("code_challenge must be a string")
        method = event.get("code_challenge_method")
        if method is not None and not isinstance(method, str):
            raise OAuthSchemaError("code_challenge_method must be a string")

        client = self.clients.get(client_id)
        if client is None:
            return {"ok": False, "error": "invalid_client"}
        # RFC 6749 section 3.1.2.3: exact string comparison, no wildcards.
        if redirect_uri not in client["redirect_uris"]:
            return {"ok": False, "error": "invalid_redirect_uri"}

        scopes = _parse_scopes(scope)
        if not scopes or any(s not in client["allowed_scopes"] for s in scopes):
            return {"ok": False, "error": "invalid_scope"}

        if challenge is None:
            if method is not None:
                return {"ok": False, "error": "invalid_request"}
            if client["require_pkce"]:
                return {"ok": False, "error": "invalid_request"}
        else:
            # RFC 7636 section 4.3: "plain" is the default when omitted.
            if method is None:
                method = "plain"
            if method == "plain" and not client["allow_plain_pkce"]:
                return {"ok": False, "error": "invalid_request"}
            if not _valid_pkce_challenge(challenge, method):
                return {"ok": False, "error": "invalid_request"}

        self._code_seq += 1
        seq = self._code_seq
        code = f"code_{seq}"
        self.codes[code] = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "user_id": event["user_id"],
            "scopes": scopes,
            "expires_at": now + self.code_ttl,
            "family_id": f"fam_{seq}",
            "used": False,
            "code_challenge": challenge,
            "code_challenge_method": method if challenge is not None else None,
        }
        return {
            "ok": True,
            "code": code,
            "expires_at": now + self.code_ttl,
            "scopes": list(scopes),
            "state": state,
        }

    def _token(self, event: dict, now: int) -> dict:
        grant_type = _require_str(event, "grant_type")
        client_id = _require_str(event, "client_id")
        if grant_type not in ("authorization_code", "refresh_token"):
            raise OAuthSchemaError("unsupported grant_type")
        secret = event.get("client_secret")
        if secret is not None and not isinstance(secret, str):
            raise OAuthSchemaError("client_secret must be a string")

        if grant_type == "authorization_code":
            code = _require_str(event, "code")
            redirect_uri = _require_str(event, "redirect_uri")
            verifier = event.get("code_verifier")
            if verifier is not None and not isinstance(verifier, str):
                raise OAuthSchemaError("code_verifier must be a string")
        else:
            refresh_token = _require_str(event, "refresh_token")
            scope = event.get("scope")
            if scope is not None and not isinstance(scope, str):
                raise OAuthSchemaError("scope must be a string")

        client = self._authenticate_client(client_id, secret)
        if client is None:
            return {"ok": False, "error": "invalid_client"}

        if grant_type == "authorization_code":
            record = self.codes.get(code)
            if record is None:
                return {"ok": False, "error": "invalid_grant", "revoked_family": False}

            # Replaying a consumed authorization code is evidence of
            # compromise, regardless of which client presents it.  RFC 6749
            # section 10.5 requires that every token previously issued from
            # this grant be revoked.
            if record.get("used"):
                self._revoke_family(record["family_id"])
                return {"ok": False, "error": "invalid_grant", "revoked_family": True}

            if record["client_id"] != client_id:
                return {"ok": False, "error": "invalid_grant", "revoked_family": False}
            if record["redirect_uri"] != redirect_uri:
                return {"ok": False, "error": "invalid_grant", "revoked_family": False}

            if now >= record["expires_at"]:
                return {"ok": False, "error": "invalid_grant", "revoked_family": False}

            if not self._verify_pkce(record, verifier):
                return {"ok": False, "error": "invalid_grant", "revoked_family": False}

            record["used"] = True
            access_token, refresh_token = self._issue_tokens(
                record["family_id"], client_id, record["user_id"],
                record["scopes"], now,
            )
            return {
                "ok": True,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "token_type": "Bearer",
                "expires_in": self.access_ttl,
                "scopes": list(record["scopes"]),
            }

        # grant_type == "refresh_token"
        record = self.tokens.get(refresh_token)
        if record is None or record.get("token_type") != "refresh_token":
            return {"ok": False, "error": "invalid_grant", "revoked_family": False}

        # Refresh token rotation: a rotated token may be presented exactly
        # once.  A second presentation indicates theft, so revoke the whole
        # family even if the presenting client claims a different identity.
        if record.get("rotated"):
            self._revoke_family(record["family_id"])
            return {"ok": False, "error": "invalid_grant", "revoked_family": True}

        if record["client_id"] != client_id:
            return {"ok": False, "error": "invalid_grant", "revoked_family": False}
        if not self._token_active(record, now):
            return {"ok": False, "error": "invalid_grant", "revoked_family": False}

        if scope is None:
            scopes = list(record["scopes"])
        else:
            scopes = _parse_scopes(scope)
            # RFC 6749 section 6: the requested scope must not expand the
            # scope originally granted to the client.
            if not scopes or any(s not in record["scopes"] for s in scopes):
                return {"ok": False, "error": "invalid_scope", "revoked_family": False}

        record["rotated"] = True
        access_token, new_refresh_token = self._issue_tokens(
            record["family_id"], client_id, record["user_id"], scopes, now,
        )
        return {
            "ok": True,
            "access_token": access_token,
            "refresh_token": new_refresh_token,
            "token_type": "Bearer",
            "expires_in": self.access_ttl,
            "scopes": list(scopes),
        }

    def _introspect(self, event: dict, now: int) -> dict:
        token = _require_str(event, "token")
        record = self.tokens.get(token)
        # RFC 7662 section 2.2: inactive tokens must not disclose any
        # metadata (owner, scopes, token type or expiry).
        if record is None or not self._token_active(record, now):
            return {"active": False}
        return {
            "active": True,
            "token_type": record["token_type"],
            "client_id": record["client_id"],
            "user_id": record["user_id"],
            "scopes": list(record["scopes"]),
            "exp": record["exp"],
        }

    def _revoke(self, event: dict, now: int) -> dict:
        client_id = _require_str(event, "client_id")
        token = _require_str(event, "token")
        secret = event.get("client_secret")
        if secret is not None and not isinstance(secret, str):
            raise OAuthSchemaError("client_secret must be a string")

        client = self._authenticate_client(client_id, secret)
        if client is None:
            return {"ok": False, "error": "invalid_client"}

        record = self.tokens.get(token)
        # RFC 7009 section 2.2: an unknown token is not an error.  A token
        # owned by another client must be treated identically, otherwise
        # the endpoint leaks token ownership.
        if record is None or record["client_id"] != client_id:
            return {"ok": True, "revoked": False}

        if record.get("token_type") == "refresh_token":
            # RFC 7009 section 2.1: revoke the related access tokens issued
            # from the same authorization grant as well.
            self._revoke_family(record["family_id"])
        record["revoked"] = True
        return {"ok": True, "revoked": True}

    def handle(self, event: dict) -> dict:
        now = self._validate_event(event)
        action = event["action"]
        if action == "authorize":
            return self._authorize(event, now)
        if action == "token":
            return self._token(event, now)
        if action == "introspect":
            return self._introspect(event, now)
        if action == "revoke":
            return self._revoke(event, now)
        raise OAuthSchemaError(f"unsupported action: {action}")


def replay_flow(clients: list[dict], events: list[dict], config: dict | None = None) -> list:
    """Replay events against a fresh server and return the per-event results."""
    if not isinstance(events, list):
        raise OAuthSchemaError("events must be a list")
    srv = OAuthServer(clients, config)
    return [srv.handle(ev) for ev in events]


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise OAuthSchemaError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise OAuthSchemaError("operations must be non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict) or item.get("op") != "replay":
            raise OAuthSchemaError("unsupported op")
        if "events" not in item:
            raise OAuthSchemaError("events is required")
        results.append({"op": "replay", "events": replay_flow(item.get("clients"), item["events"], item.get("config"))})
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
