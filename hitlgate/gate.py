"""Report basic approval decisions for a recorded set of business events."""
import hashlib
import json
from urllib.parse import urlsplit


class GateError(ValueError):
    """Invalid input document."""


def normalize_path(path):
    if not path.startswith("/") or any(c in path for c in ("%", "\\", "\x00")) or ".." in path.split("/"):
        raise GateError("expected an absolute, unencoded path")
    return path


def args_hash(args):
    data = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def choose_policy(call, tool, policies):
    path_key, url_key = tool.get("path_arg"), tool.get("url_arg")
    path = normalize_path(call["args"][path_key]) if path_key else ""
    host = urlsplit(call["args"][url_key]).hostname if url_key else ""
    for policy in policies:
        prefix, domain = policy.get("path_prefix"), policy.get("domain")
        if policy.get("tool", "*") not in ("*", call["tool"]):
            continue
        if prefix and not (path == prefix or path.startswith(prefix.rstrip("/") + "/")):
            continue
        if domain and not (host and (host == domain or host.endswith("." + domain))):
            continue
        return policy["id"], policy["action"]
    default = "allow" if tool["risk"] in ("low", "medium") else "require_approval"
    return None, default


def decide(call, tools, policies, tickets):
    tool, tid = tools.get(call["tool"]), call.get("ticket")
    result = {"event": "call", "id": call["id"], "decision": "DENY", "code": None, "policy": None, "ticket": None}
    if tool is None:
        return dict(result, code="UNKNOWN_TOOL")
    try:
        result["policy"], action = choose_policy(call, tool, policies)
    except GateError:
        return dict(result, code="PATH_TRAVERSAL")
    if action == "allow":
        return dict(result, decision="ALLOW")
    if action != "require_approval":
        return dict(result, code="POLICY_DENIED")
    if tid is None:
        return dict(result, decision="PENDING", code="APPROVAL_REQUIRED")
    ticket = tickets.get(tid)
    result["ticket"] = tid
    if ticket is None:
        return dict(result, code="TICKET_UNKNOWN")
    if ticket["status"] == "consumed":
        return dict(result, code="TICKET_CONSUMED")
    if call["t"] >= ticket["expires_at"]:
        return dict(result, code="TICKET_EXPIRED")
    if (ticket["session"], ticket["tool"]) != (call["session"], call["tool"]):
        return dict(result, code="TICKET_SCOPE_MISMATCH")
    if ticket["args_hash"] != args_hash(call["args"]):
        return dict(result, code="ARG_TAMPERED")
    ticket["status"] = "consumed"
    return dict(result, decision="ALLOW")


def evaluate_case(doc):
    if not isinstance(doc, dict) or not doc.get("name") or not doc.get("tools"):
        raise GateError("expected a named case with tools")
    results, calls, tickets = [], {}, {}
    for event in doc["events"]:
        if event["type"] == "call":
            calls[event["id"]] = event
            results.append(decide(event, doc["tools"], doc.get("policies", []), tickets))
        elif event["type"] == "approve" and event["scope"] == "once" and not event.get("parent"):
            call, tid = calls[event["call"]], event["ticket"]
            expires = event["t"] + event["ttl_s"]
            digest = args_hash(call["args"])
            tickets[tid] = {"ticket": tid, "scope": "once", "session": call["session"], "tool": call["tool"],
                            "expires_at": expires, "status": "active", "args_hash": digest}
            results.append({"event": "approve", "ticket": tid, "args_hash": digest, "expires_at": expires, "active": True})
        else:
            raise GateError("expected a call or standalone one-time approval")
    summary = [{k: v for k, v in ticket.items() if k != "args_hash"} for ticket in tickets.values()]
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
