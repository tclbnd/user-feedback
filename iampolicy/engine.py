"""Evaluate requests against a set of identity policies."""

import re

VERSION = "2012-10-17"
DECISIONS = ("Allow", "ExplicitDeny", "ImplicitDeny")


class PolicyError(ValueError):
    """Invalid input document or unsupported policy."""


def glob_match(pattern, text):
    pattern = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    return re.fullmatch(pattern, text, flags=re.DOTALL) is not None


def _strings(value, label):
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list):
        raise PolicyError(f"{label} must be a string or list")
    return value


def statement_applies(st, request):
    actions = _strings(st["Action"], "Action")
    resources = _strings(st["Resource"], "Resource")
    if not any(glob_match(action.lower(), request["action"].lower()) for action in actions):
        return False
    if not any(glob_match(resource, request["resource"]) for resource in resources):
        return False
    context = request.get("context", {})
    equals = st.get("Condition", {}).get("StringEquals", {})
    return all(context.get(key) == value for key, value in equals.items())


def parse_statement(st):
    if "Action" not in st or "Resource" not in st or "NotAction" in st or "NotResource" in st:
        raise PolicyError("expected Action and Resource")
    if st.get("Effect") not in ("Allow", "Deny"):
        raise PolicyError("expected Allow or Deny")
    if set(st.get("Condition", {})) - {"StringEquals"}:
        raise PolicyError("unsupported condition operator")
    return st


def parse_policy(doc):
    if doc.get("Version") != VERSION:
        raise PolicyError(f"expected Version {VERSION}")
    statements = doc["Statement"]
    if isinstance(statements, dict):
        statements = [statements]
    return [parse_statement(st) for st in statements]


def parse_layers(layers):
    identity = layers["identity"]
    if not isinstance(identity, list):
        raise PolicyError("expected an identity policy list")
    if layers.get("scp") is not None or layers.get("boundary") is not None:
        raise PolicyError("only identity policies are supported")
    return {"identity": [parse_policy(policy) for policy in identity]}


def decide(layers, request):
    matches = {"Allow": [], "Deny": []}
    for policy_index, policy in enumerate(layers["identity"]):
        for statement_index, st in enumerate(policy):
            if statement_applies(st, request):
                matches[st["Effect"]].append({
                    "layer": "identity", "policy": policy_index,
                    "statement": statement_index, "sid": st.get("Sid"),
                })
    if matches["Deny"]:
        return "ExplicitDeny", matches["Deny"], []
    if matches["Allow"]:
        return "Allow", matches["Allow"], []
    return "ImplicitDeny", [], ["identity"]


def evaluate_case(payload):
    if not isinstance(payload, dict) or not payload.get("name"):
        raise PolicyError("expected a named case")
    layers = parse_layers(payload["layers"])
    requests = payload.get("requests")
    if not isinstance(requests, list) or not requests:
        raise PolicyError("expected a non-empty requests list")

    decisions = []
    summary = dict.fromkeys(DECISIONS, 0)
    for request in requests:
        decision, matched, missing = decide(layers, request)
        decisions.append({"id": request["id"], "decision": decision, "matched": matched, "missing": missing})
        summary[decision] += 1
    return {"name": payload["name"], "valid": True, "error": None, "decisions": decisions, "summary": summary}
