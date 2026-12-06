"""Replay a recorded approval trail and report decisions and ticket states."""
import hashlib
import json
from urllib.parse import urlsplit


class GateError(ValueError):
    """Invalid input document."""


class PathTraversal(GateError):
    """A path cannot be used as the subject of an authorization."""


RISK_LEVELS = ("low", "medium", "high", "critical")
POLICY_ACTIONS = ("allow", "require_approval", "deny")
SCOPES = ("once", "session", "path_prefix")
DEFAULT_ACTIONS = {"low": "allow", "medium": "allow",
                   "high": "require_approval", "critical": "require_approval"}


def _need(condition, message):
    if not condition:
        raise GateError(message)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def normalize_path(path):
    if not isinstance(path, str) or not path.startswith("/"):
        raise PathTraversal("expected an absolute path")
    if "%" in path or "\\" in path or "\x00" in path:
        raise PathTraversal("expected an unencoded POSIX path")
    segments = [segment for segment in path.split("/") if segment and segment != "."]
    if ".." in segments:
        raise PathTraversal("path traversal is not allowed")
    return "/" + "/".join(segments)


def path_within(path, prefix):
    if prefix == "/":
        return True
    return path == prefix or path.startswith(prefix + "/")


def args_hash(args, tool=None):
    _need(isinstance(args, dict), "expected call arguments to be an object")
    canonical = dict(args)
    path_key = tool.get("path_arg") if isinstance(tool, dict) else None
    if path_key:
        _need(isinstance(canonical.get(path_key), str), "call is missing its path argument")
        canonical[path_key] = normalize_path(canonical[path_key])
    data = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def choose_policy(call, tool, policies):
    path = ""
    path_key = tool.get("path_arg")
    if path_key:
        path = normalize_path(call["args"][path_key])
    url_key = tool.get("url_arg")
    host = ""
    if url_key:
        value = call["args"][url_key]
        _need(isinstance(value, str), "call is missing its url argument")
        host = urlsplit(value).hostname or ""
    for policy in policies:
        if policy.get("tool", "*") not in ("*", call["tool"]):
            continue
        if policy.get("risk") and policy["risk"] != tool["risk"]:
            continue
        prefix = policy.get("path_prefix")
        if prefix:
            prefix = normalize_path(prefix)
            if not path or not path_within(path, prefix):
                continue
        domain = policy.get("domain")
        if domain and not (host and (host == domain or host.endswith("." + domain))):
            continue
        if policy.get("action") not in POLICY_ACTIONS:
            raise GateError("unknown policy action")
        return policy["id"], policy["action"]
    return None, DEFAULT_ACTIONS[tool["risk"]]


def check_ticket(ticket, call, tool, tickets):
    """Return the error code that makes the presented ticket unusable, if any."""
    if ticket["status"] == "revoked":
        return "TICKET_REVOKED"
    if call["t"] >= ticket["expires_at"]:
        return "TICKET_EXPIRED"
    if (ticket["session"], ticket["tool"]) != (call["session"], call["tool"]):
        return "TICKET_SCOPE_MISMATCH"
    if ticket["status"] == "consumed":
        return "TICKET_CONSUMED"
    if ticket["scope"] == "path_prefix":
        path_key = tool.get("path_arg")
        if not path_key:
            return "TICKET_SCOPE_MISMATCH"
        try:
            if not path_within(normalize_path(call["args"][path_key]), ticket["path_prefix"]):
                return "TICKET_SCOPE_MISMATCH"
        except PathTraversal:
            return "PATH_TRAVERSAL"
        return None
    try:
        if args_hash(call["args"], tool) != ticket["args_hash"]:
            return "ARG_TAMPERED"
    except PathTraversal:
        return "PATH_TRAVERSAL"
    return None


def decide(call, tools, policies, tickets, commit=True):
    """Decide one call. Returns the report item and whether a once ticket is spent."""
    tool, tid = tools.get(call["tool"]), call.get("ticket")
    result = {"event": "call", "id": call["id"], "decision": "DENY", "code": None, "policy": None, "ticket": None}
    if tool is None:
        return dict(result, code="UNKNOWN_TOOL"), False
    try:
        result["policy"], action = choose_policy(call, tool, policies)
    except PathTraversal:
        return dict(result, code="PATH_TRAVERSAL"), False
    if action == "allow":
        return dict(result, decision="ALLOW"), False
    if action != "require_approval":
        return dict(result, code="POLICY_DENIED"), False
    if tid is None:
        return dict(result, decision="PENDING", code="APPROVAL_REQUIRED"), False
    ticket = tickets.get(tid)
    result["ticket"] = tid
    if ticket is None:
        return dict(result, code="TICKET_UNKNOWN"), False
    code = check_ticket(ticket, call, tool, tickets)
    if code:
        return dict(result, code=code), False
    if ticket["scope"] == "once":
        if commit:
            ticket["status"] = "consumed"
        return dict(result, decision="ALLOW"), True
    return dict(result, decision="ALLOW"), False


def _revocation_chain(ticket_id, tickets):
    """A ticket plus every ticket issued under it, in issuance order."""
    doomed = [ticket_id]
    changed = True
    while changed:
        changed = False
        for tid, ticket in tickets.items():
            if tid not in doomed and ticket.get("parent") in doomed:
                doomed.append(tid)
                changed = True
    return [tid for tid in tickets if tid in doomed]


def _register_call(event, session, t):
    _need(isinstance(event, dict), "expected a call object")
    _need(isinstance(event.get("id"), str) and event["id"], "expected a call id")
    _need(isinstance(event.get("tool"), str), "expected a call tool")
    _need(isinstance(event.get("args"), dict), "expected call arguments to be an object")
    _need(_is_number(t), "expected a call time")
    call = dict(event, type="call", session=session, t=t)
    call.setdefault("ticket", None)
    return call


def evaluate_case(doc):
    _need(isinstance(doc, dict), "expected a JSON object")
    _need(isinstance(doc.get("name"), str) and doc["name"], "expected a named case")
    _need(isinstance(doc.get("tools"), dict) and doc["tools"], "expected tool definitions")
    _need(isinstance(doc.get("events"), list), "expected an event list")
    policies = doc.get("policies", [])
    _need(isinstance(policies, list), "expected a policy list")
    tools = doc["tools"]
    for name, tool in tools.items():
        _need(isinstance(tool, dict) and tool.get("risk") in RISK_LEVELS, "unknown tool risk for %s" % name)
    for policy in policies:
        _need(isinstance(policy, dict) and isinstance(policy.get("id"), str), "expected a policy id")
        _need(policy.get("action") in POLICY_ACTIONS, "unknown policy action for %s" % policy["id"])
        _need(policy.get("risk", "low") in RISK_LEVELS, "unknown policy risk for %s" % policy["id"])

    results, calls, tickets, last_t = [], {}, {}, None
    for event in doc["events"]:
        _need(isinstance(event, dict), "expected an event object")
        kind = event.get("type")
        if kind in ("call", "batch", "approve", "revoke"):
            _need(_is_number(event.get("t")), "expected an event time")
            last_t = event["t"] if last_t is None else max(last_t, event["t"])
        if kind == "call":
            call = _register_call(event, event.get("session"), event["t"])
            calls[call["id"]] = call
            results.append(decide(call, tools, policies, tickets)[0])
        elif kind == "batch":
            _need(isinstance(event.get("calls"), list), "expected batch calls")
            batch_results, spends, blocked = [], [], False
            for item in event["calls"]:
                call = _register_call(item, event.get("session"), last_t)
                calls[call["id"]] = call
                item_result, spend = decide(call, tools, policies, tickets, commit=False)
                batch_results.append(item_result)
                spends.append((call, spend))
                blocked = blocked or item_result["decision"] != "ALLOW"
            if blocked:
                for item_result in batch_results:
                    if item_result["decision"] == "ALLOW":
                        item_result["decision"] = "BLOCKED"
                        item_result["code"] = "BATCH_BLOCKED"
            else:
                for call, spend in spends:
                    if spend:
                        tickets[call["ticket"]]["status"] = "consumed"
            results.append({"event": "batch", "blocked": blocked, "results": batch_results})
        elif kind == "approve":
            _need(isinstance(event.get("ticket"), str) and event["ticket"], "expected an approval ticket")
            _need(event.get("scope") in SCOPES, "expected a known approval scope")
            _need(_is_number(event.get("ttl_s")) and event["ttl_s"] > 0, "expected a positive approval ttl")
            call = calls.get(event.get("call"))
            _need(call is not None, "approval references an unknown call")
            tid = event["ticket"]
            _need(tid not in tickets, "duplicate approval ticket")
            parent = event.get("parent")
            if parent is not None:
                _need(parent in tickets and parent != tid, "approval references an unknown parent ticket")
            if event["scope"] == "path_prefix":
                _need(event.get("path_prefix") is not None, "path_prefix approval requires a prefix")
                prefix = normalize_path(event["path_prefix"])
                if tools.get(call["tool"]) and tools[call["tool"]].get("path_arg"):
                    _need(path_within(normalize_path(call["args"][tools[call["tool"]]["path_arg"]]), prefix),
                          "approval prefix does not cover the approved call")
            else:
                prefix = None
            expires = event["t"] + event["ttl_s"]
            digest = args_hash(call["args"], tools.get(call["tool"]))
            tickets[tid] = {"ticket": tid, "scope": event["scope"], "session": call["session"],
                            "tool": call["tool"], "path_prefix": prefix, "args_hash": digest,
                            "expires_at": expires, "status": "active", "parent": parent}
            results.append({"event": "approve", "ticket": tid, "args_hash": digest,
                            "expires_at": expires, "active": True})
        elif kind == "revoke":
            _need(event.get("ticket") is not None or event.get("session") is not None,
                  "revocation requires a ticket or a session")
            if event.get("ticket") is not None:
                _need(event["ticket"] in tickets, "revocation references an unknown ticket")
                doomed = _revocation_chain(event["ticket"], tickets)
            else:
                doomed = [tid for tid, ticket in tickets.items() if ticket["session"] == event["session"]]
            revoked = []
            for tid in doomed:
                if tickets[tid]["status"] == "active":
                    tickets[tid]["status"] = "revoked"
                    revoked.append(tid)
            results.append({"event": "revoke", "revoked": revoked})
        else:
            raise GateError("expected a call, batch, approval or revocation")

    summary = []
    for ticket in tickets.values():
        status = ticket["status"]
        if status not in ("consumed", "revoked") and last_t is not None and last_t >= ticket["expires_at"]:
            status = "expired"
        summary.append({"ticket": ticket["ticket"], "scope": ticket["scope"], "session": ticket["session"],
                        "tool": ticket["tool"], "expires_at": ticket["expires_at"], "status": status})
    return {"name": doc["name"], "valid": True, "error": None, "results": results, "tickets": summary}


def read_report(path):
    doc = None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {"file": path.name, **evaluate_case(doc)}
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        name = doc.get("name") if isinstance(doc, dict) else None
        return {"file": path.name, "name": name if isinstance(name, str) else path.stem, "valid": False,
                "error": str(exc) or type(exc).__name__, "results": None, "tickets": None}
