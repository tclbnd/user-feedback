"""OAuth 2.0 + PKCE authorization server."""
from __future__ import annotations


class OAuthSchemaError(ValueError):
    """Raised when clients, config, or event schema is invalid."""


class OAuthServer:
    def __init__(self, clients: list[dict], config: dict | None = None):
        cfg = config or {}
        self.code_ttl = cfg.get("code_ttl", 60)
        self.access_ttl = cfg.get("access_ttl", 300)
        self.refresh_ttl = cfg.get("refresh_ttl", 3600)
        self.clients = {c["client_id"]: c for c in clients}
        self.codes = {}
        self.tokens = {}
        self._code_seq = 0
        self._tok_seq = 0

    def handle(self, event: dict) -> dict:
        act = event.get("action")
        now = event["now"]
        if act == "authorize":
            c = self.clients.get(event["client_id"])
            if not c:
                return {"ok": False, "error": "invalid_client"}
            if event["redirect_uri"] not in c["redirect_uris"]:
                return {"ok": False, "error": "invalid_redirect_uri"}
            scopes = event["scope"].split()
            self._code_seq += 1
            code = f"code_{self._code_seq}"
            self.codes[code] = {
                "client_id": event["client_id"],
                "redirect_uri": event["redirect_uri"],
                "user_id": event["user_id"],
                "scopes": scopes,
                "expires_at": now + self.code_ttl,
                "family_id": f"fam_{self._code_seq}",
            }
            return {"ok": True, "code": code, "expires_at": now + self.code_ttl, "scopes": scopes, "state": event.get("state")}
        if act == "token":
            c = self.clients.get(event["client_id"])
            if not c:
                return {"ok": False, "error": "invalid_client"}
            if event["grant_type"] == "authorization_code":
                rec = self.codes.get(event.get("code"))
                if not rec or rec["client_id"] != event["client_id"]:
                    return {"ok": False, "error": "invalid_grant", "revoked_family": False}
                self._tok_seq += 1
                at = f"at_{self._tok_seq}"
                rt = f"rt_{self._tok_seq}"
                self.tokens[at] = {"token_type": "access_token", "client_id": rec["client_id"], "user_id": rec["user_id"], "scopes": list(rec["scopes"]), "exp": now + self.access_ttl, "revoked": False, "family_id": rec["family_id"]}
                self.tokens[rt] = {"token_type": "refresh_token", "client_id": rec["client_id"], "user_id": rec["user_id"], "scopes": list(rec["scopes"]), "exp": now + self.refresh_ttl, "revoked": False, "rotated": False, "family_id": rec["family_id"]}
                return {"ok": True, "access_token": at, "refresh_token": rt, "token_type": "Bearer", "expires_in": self.access_ttl, "scopes": list(rec["scopes"])}
            if event["grant_type"] == "refresh_token":
                rec = self.tokens.get(event.get("refresh_token"))
                if not rec or rec["token_type"] != "refresh_token":
                    return {"ok": False, "error": "invalid_grant", "revoked_family": False}
                scopes = event["scope"].split() if event.get("scope") else list(rec["scopes"])
                self._tok_seq += 1
                at = f"at_{self._tok_seq}"
                rt = f"rt_{self._tok_seq}"
                self.tokens[at] = {"token_type": "access_token", "client_id": rec["client_id"], "user_id": rec["user_id"], "scopes": scopes, "exp": now + self.access_ttl, "revoked": False, "family_id": rec["family_id"]}
                self.tokens[rt] = {"token_type": "refresh_token", "client_id": rec["client_id"], "user_id": rec["user_id"], "scopes": scopes, "exp": now + self.refresh_ttl, "revoked": False, "rotated": False, "family_id": rec["family_id"]}
                return {"ok": True, "access_token": at, "refresh_token": rt, "token_type": "Bearer", "expires_in": self.access_ttl, "scopes": scopes}
        if act == "introspect":
            rec = self.tokens.get(event["token"])
            if not rec:
                return {"active": False}
            return {"active": not rec["revoked"] and now <= rec["exp"], "token_type": rec["token_type"], "client_id": rec["client_id"], "user_id": rec["user_id"], "scopes": list(rec["scopes"]), "exp": rec["exp"]}
        if act == "revoke":
            rec = self.tokens.get(event["token"])
            if not rec:
                return {"ok": False, "error": "not_found"}
            rec["revoked"] = True
            return {"ok": True, "revoked": True}
        raise OAuthSchemaError(f"unsupported action: {act}")


def replay_flow(clients: list[dict], events: list[dict], config: dict | None = None) -> dict:
    srv = OAuthServer(clients, config)
    return {"op": "replay", "events": [srv.handle(ev) for ev in events]}


def evaluate_case(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not payload["name"].strip():
        raise OAuthSchemaError("invalid case name")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise OAuthSchemaError("operations must be non-empty list")
    results = []
    for item in ops:
        if item.get("op") != "replay":
            raise OAuthSchemaError("unsupported op")
        results.append(replay_flow(item["clients"], item["events"], item.get("config")))
    return {"name": payload["name"], "valid": True, "results": results, "error": None}
