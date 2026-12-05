"""Evaluate requests against IAM policy layers.

Implements the rules in the repository README against the AWS IAM User Guide
chapters "Policy evaluation logic", "Condition operators" and
"Multivalued context keys":

* Three ordered layers -- ``scp``, ``boundary`` and ``identity`` -- are enabled
  independently. Enabled layers form an intersection of grants; an enabled but
  empty layer participates and grants nothing. Absent/``null`` ``scp`` and
  ``boundary`` layers are disabled.
* Any matching ``Deny`` statement in any enabled layer is an explicit deny and
  takes precedence over every allow.
* A request is ``Allow`` only when no deny matches and every enabled layer has
  at least one matching ``Allow`` statement. Otherwise it is
  ``ExplicitDeny`` (a matching deny exists) or ``ImplicitDeny`` (some layer
  grants no allow).
* Conditions support ``StringEquals``, ``StringLike``, ``IpAddress``, ``Bool``,
  ``NumericLessThan`` and ``ArnLike`` with the ``ForAllValues:`` /
  ``ForAnyValue:`` set prefixes and the ``IfExists`` suffix, plus AWS
  multivalued-context semantics.
"""

import ipaddress
import math
import re
from decimal import Decimal, InvalidOperation

VERSION = "2012-10-17"
DECISIONS = ("Allow", "ExplicitDeny", "ImplicitDeny")
LAYER_ORDER = ("scp", "boundary", "identity")

STRING_OPERATORS = ("StringEquals", "StringLike", "ArnLike")
CONDITION_OPERATORS = STRING_OPERATORS + ("IpAddress", "Bool", "NumericLessThan")

# Decimal number strings accepted by NumericLessThan (integers, decimals and
# optional exponents, with an optional sign).
_DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


class PolicyError(ValueError):
    """Invalid input document or unsupported policy."""


def glob_match(pattern, text):
    """Match a whole string with AWS-style ``*`` (any chars) and ``?`` (one char).

    ``*`` crosses every separator (it compiles to ``.*`` with DOTALL) and ``?``
    matches exactly one character. Matching is case-sensitive; callers lower-case
    both sides for action patterns.
    """
    pattern = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    return re.fullmatch(pattern, text, flags=re.DOTALL) is not None


# ---------------------------------------------------------------------------
# Validation and normalization
# ---------------------------------------------------------------------------

def _pattern_list(value, label):
    """Validate an Action/NotAction/Resource/NotResource pattern value."""
    if isinstance(value, str):
        if not value:
            raise PolicyError(f"{label} pattern must be a non-empty string")
        return [value]
    if isinstance(value, list) and value:
        for item in value:
            if not isinstance(item, str) or not item:
                raise PolicyError(f"{label} patterns must be non-empty strings")
        return list(value)
    raise PolicyError(
        f"{label} must be a non-empty string or a non-empty list of strings"
    )


def _context_map(context):
    """Normalize request context to ``{lower-case key: [string values]}``.

    Condition/context keys are matched case-insensitively, so context keys that
    are equal after lower-casing are duplicate input keys and rejected.
    """
    if context is None:
        return {}
    if not isinstance(context, dict):
        raise PolicyError("request context must be an object")
    normalized = {}
    for key, value in context.items():
        if not isinstance(key, str) or not key:
            raise PolicyError("context keys must be non-empty strings")
        lower_key = key.lower()
        if lower_key in normalized:
            raise PolicyError(f"duplicate context key {key!r} (case-insensitive)")
        if isinstance(value, str):
            values = [value]
        elif isinstance(value, list):
            if any(not isinstance(item, str) for item in value):
                raise PolicyError(f"context value for key {key!r} must contain strings only")
            values = list(value)
        else:
            raise PolicyError(
                f"context value for key {key!r} must be a string or a list of strings"
            )
        normalized[lower_key] = values
    return normalized


def _parse_operator_name(name):
    """Split a condition operator key into ``(base, quantifier, if_exists)``.

    Recognized shapes are the six base operators optionally prefixed with
    ``ForAllValues:``/``ForAnyValue:`` and/or suffixed with ``IfExists``. The
    prefix+``IfExists`` combination is accepted as well because AWS supports it.
    """
    if not isinstance(name, str) or not name:
        raise PolicyError("condition operator must be a non-empty string")
    quantifier = None
    if name.startswith("ForAllValues:"):
        quantifier = "ForAllValues"
        name = name[len("ForAllValues:"):]
    elif name.startswith("ForAnyValue:"):
        quantifier = "ForAnyValue"
        name = name[len("ForAnyValue:"):]
    if_exists = False
    if name.endswith("IfExists") and len(name) > len("IfExists"):
        if_exists = True
        name = name[: -len("IfExists")]
    if name not in CONDITION_OPERATORS:
        raise PolicyError(f"unsupported condition operator {name!r}")
    return name, quantifier, if_exists


def _decimal_value(value):
    """Coerce a JSON number or decimal-number string to ``Decimal`` (or None)."""
    if isinstance(value, bool):
        # bool is a subclass of int but is not a numeric condition value.
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value)) if math.isfinite(value) else None
    if isinstance(value, str) and _DECIMAL_RE.fullmatch(value):
        try:
            return Decimal(value)
        except InvalidOperation:
            return None
    return None


def _bool_value(value):
    """Coerce a boolean or ``"true"``/``"false"`` string to bool (or None)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    return None


def _normalize_condition_scalar(base, value, operator, key):
    """Validate and normalize one condition value for the given operator."""
    if base in STRING_OPERATORS:
        if not isinstance(value, str):
            raise PolicyError(
                f"condition {operator!r} for key {key!r} expects string values"
            )
        return value
    if base == "Bool":
        parsed = _bool_value(value)
        if parsed is None:
            raise PolicyError(
                f"Bool condition {operator!r} for key {key!r} expects a boolean "
                "or the string 'true'/'false'"
            )
        return parsed
    if base == "NumericLessThan":
        parsed = _decimal_value(value)
        if parsed is None:
            raise PolicyError(
                f"NumericLessThan condition {operator!r} for key {key!r} expects "
                "a number or a decimal-number string"
            )
        return parsed
    # IpAddress: IPv4/IPv6 address or CIDR; host bits in a CIDR are ignored
    # (e.g. 10.0.0.5/8 is treated as the 10.0.0.0/8 network).
    if not isinstance(value, str):
        raise PolicyError(
            f"IpAddress condition {operator!r} for key {key!r} expects IP/CIDR strings"
        )
    try:
        ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise PolicyError(
            f"invalid IpAddress/CIDR value {value!r} for condition key {key!r}: {exc}"
        ) from exc
    return value


def _normalize_condition_values(base, raw_values, operator, key):
    """Normalize a condition-key value: a scalar or a non-empty value list."""
    if isinstance(raw_values, list):
        if not raw_values:
            raise PolicyError(
                f"condition {operator!r} for key {key!r} has an empty value list"
            )
        scalars = raw_values
    else:
        scalars = [raw_values]
    return [_normalize_condition_scalar(base, item, operator, key) for item in scalars]


def _ip_matches(expected_cidr, request_value):
    """Return whether the request IP belongs to the expected IP/CIDR value."""
    try:
        address = ipaddress.ip_address(request_value)
        network = ipaddress.ip_network(expected_cidr, strict=False)
    except ValueError:
        return False
    try:
        return address in network
    except TypeError:
        # IPv4 vs IPv6 networks are not comparable.
        return False


def _primitive_match(base, request_value, expected):
    """Compare one request context string against one normalized condition value."""
    if base == "StringEquals":
        # AWS StringEquals is exact and case-sensitive (only keys are CI).
        return request_value == expected
    if base in ("StringLike", "ArnLike"):
        # The policy-side condition value is the wildcard pattern; the request
        # context value is the text being matched.
        return glob_match(expected, request_value)
    if base == "Bool":
        actual = _bool_value(request_value)
        return actual is not None and actual == expected
    if base == "NumericLessThan":
        actual = _decimal_value(request_value)
        return actual is not None and actual < expected
    if base == "IpAddress":
        return _ip_matches(expected, request_value)
    raise PolicyError(f"unsupported condition operator {base!r}")


def _condition_matches(condition, context):
    """Evaluate a statement Condition block against a normalized context map.

    All operator entries are ANDed. For each condition key:

    * a missing context key passes only when the operator carries ``IfExists``;
    * ``ForAllValues`` requires every request value to match at least one of the
      condition values (an empty request value set is vacuously true, matching
      AWS set-operator behavior);
    * the default form and ``ForAnyValue`` pass when any request value matches
      any condition value.
    """
    if not condition:
        return True
    if not isinstance(condition, dict):
        raise PolicyError("Condition must be an operator object")
    for operator, key_map in condition.items():
        base, quantifier, if_exists = _parse_operator_name(operator)
        if not isinstance(key_map, dict):
            raise PolicyError(f"condition operator {operator!r} must map keys to values")
        for key, raw_values in key_map.items():
            if not isinstance(key, str) or not key:
                raise PolicyError("condition keys must be non-empty strings")
            expected_values = _normalize_condition_values(base, raw_values, operator, key)
            request_values = context.get(key.lower())
            if request_values is None:
                if not if_exists:
                    return False
                continue
            if quantifier == "ForAllValues":
                matched = all(
                    any(_primitive_match(base, rv, ev) for ev in expected_values)
                    for rv in request_values
                )
            else:
                matched = any(
                    any(_primitive_match(base, rv, ev) for ev in expected_values)
                    for rv in request_values
                )
            if not matched:
                return False
    return True


def parse_statement(st):
    """Validate one statement object and return it unchanged."""
    if not isinstance(st, dict):
        raise PolicyError("each statement must be a JSON object")
    if st.get("Effect") not in ("Allow", "Deny"):
        raise PolicyError("statement Effect must be 'Allow' or 'Deny'")
    sid = st.get("Sid")
    if sid is not None and not isinstance(sid, str):
        raise PolicyError("statement Sid must be a string or null")
    has_action = "Action" in st
    has_not_action = "NotAction" in st
    if has_action == has_not_action:
        raise PolicyError("statement must specify exactly one of Action or NotAction")
    has_resource = "Resource" in st
    has_not_resource = "NotResource" in st
    if has_resource == has_not_resource:
        raise PolicyError("statement must specify exactly one of Resource or NotResource")
    _pattern_list(
        st["Action"] if has_action else st["NotAction"], "Action/NotAction"
    )
    _pattern_list(
        st["Resource"] if has_resource else st["NotResource"], "Resource/NotResource"
    )
    condition = st.get("Condition", {})
    if condition is None:
        condition = {}
    if not isinstance(condition, dict):
        raise PolicyError("statement Condition must be an operator object")
    # Validate every operator and value up front so malformed policies fail
    # before any request is evaluated.
    for operator, key_map in condition.items():
        base, _quantifier, _if_exists = _parse_operator_name(operator)
        if not isinstance(key_map, dict):
            raise PolicyError(f"condition operator {operator!r} must map keys to values")
        for key, raw_values in key_map.items():
            _normalize_condition_values(base, raw_values, operator, key)
    return st


def parse_policy(doc):
    """Validate one policy document and return its parsed statement list."""
    if not isinstance(doc, dict):
        raise PolicyError("policy must be a JSON object")
    if doc.get("Version") != VERSION:
        raise PolicyError(f"policy Version must be {VERSION!r}")
    statements = doc.get("Statement")
    if statements is None:
        raise PolicyError("policy must contain a Statement")
    if isinstance(statements, dict):
        statements = [statements]
    elif isinstance(statements, list):
        if not statements:
            raise PolicyError("policy Statement list must not be empty")
    else:
        raise PolicyError("policy Statement must be an object or a non-empty list")
    return [parse_statement(st) for st in statements]


def parse_layers(layers):
    """Validate ``layers`` and return only the enabled layers.

    The returned mapping uses the canonical layer order keys and maps each
    enabled layer to its list of parsed policies. An enabled empty list is kept
    (it participates in the intersection); absent/null scp/boundary are dropped
    (disabled); identity is required and must be a list.
    """
    if not isinstance(layers, dict):
        raise PolicyError("layers must be an object")
    unknown = sorted(set(layers) - set(LAYER_ORDER))
    if unknown:
        raise PolicyError(f"unsupported layer(s): {', '.join(unknown)}")
    if "identity" not in layers:
        raise PolicyError("layers.identity is required")
    parsed = {}
    for layer in LAYER_ORDER:
        if layer not in layers:
            continue
        raw = layers[layer]
        if raw is None:
            # Null disables the optional scp/boundary layers. A null identity
            # falls through and is rejected below.
            continue
        if not isinstance(raw, list):
            raise PolicyError(f"layers.{layer} must be a list of policy objects")
        parsed[layer] = [parse_policy(policy) for policy in raw]
    if "identity" not in parsed:
        raise PolicyError("layers.identity must be a list of policy objects")
    return parsed


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _action_applies(st, action):
    if "Action" in st:
        patterns = _pattern_list(st["Action"], "Action")
        return any(
            glob_match(pattern.lower(), action.lower()) for pattern in patterns
        )
    # NotAction is the inverse action set: the statement applies to every
    # action that matches none of the listed patterns.
    patterns = _pattern_list(st["NotAction"], "NotAction")
    return not any(
        glob_match(pattern.lower(), action.lower()) for pattern in patterns
    )


def _resource_applies(st, resource):
    if "Resource" in st:
        patterns = _pattern_list(st["Resource"], "Resource")
        return any(glob_match(pattern, resource) for pattern in patterns)
    # NotResource is the inverse resource set (resources are case-sensitive).
    patterns = _pattern_list(st["NotResource"], "NotResource")
    return not any(glob_match(pattern, resource) for pattern in patterns)


def statement_applies(st, request):
    """Return True when the statement's action, resource and Condition match."""
    context = _context_map(request.get("context", {})) if isinstance(request, dict) else {}
    return (
        _action_applies(st, request["action"])
        and _resource_applies(st, request["resource"])
        and _condition_matches(st.get("Condition", {}) or {}, context)
    )


def _entry_sort_key(entry):
    return (LAYER_ORDER.index(entry["layer"]), entry["policy"], entry["statement"])


def decide(layers, request):
    """Evaluate one request against the parsed enabled layers.

    Returns ``(decision, matched, missing)``. ``matched`` contains every hitting
    Allow statement for ``Allow`` or every hitting Deny statement for
    ``ExplicitDeny`` (sorted by layer/policy/statement); it is empty for
    ``ImplicitDeny``, whose ``missing`` lists the enabled layers without a
    matching Allow in canonical order.
    """
    matched_allow = []
    matched_deny = []
    layer_has_allow = {}

    for layer in LAYER_ORDER:
        policies = layers.get(layer)
        if policies is None:
            # Disabled layer (absent or null). An enabled empty layer is [] and
            # is intentionally evaluated (and grants nothing).
            continue
        has_allow = False
        for policy_index, policy in enumerate(policies):
            for statement_index, st in enumerate(policy):
                if not statement_applies(st, request):
                    continue
                entry = {
                    "layer": layer,
                    "policy": policy_index,
                    "statement": statement_index,
                    "sid": st.get("Sid"),
                }
                if st["Effect"] == "Allow":
                    matched_allow.append(entry)
                    has_allow = True
                else:
                    matched_deny.append(entry)
        layer_has_allow[layer] = has_allow

    matched_deny.sort(key=_entry_sort_key)
    matched_allow.sort(key=_entry_sort_key)

    if matched_deny:
        # An explicit deny in any layer overrides all allows across all layers.
        return "ExplicitDeny", matched_deny, []

    missing = [
        layer for layer in LAYER_ORDER
        if layer in layer_has_allow and not layer_has_allow[layer]
    ]
    if not missing:
        # Intersection of enabled layers: every layer grants at least one Allow.
        return "Allow", matched_allow, []

    return "ImplicitDeny", [], missing


def _validate_request(request, seen_ids):
    if not isinstance(request, dict):
        raise PolicyError("each request must be a JSON object")
    request_id = request.get("id")
    if not isinstance(request_id, str) or not request_id:
        raise PolicyError("request id must be a non-empty string")
    if request_id in seen_ids:
        raise PolicyError(f"duplicate request id: {request_id!r}")
    seen_ids.add(request_id)

    action = request.get("action")
    if not isinstance(action, str) or not action:
        raise PolicyError(f"request {request_id!r}: action must be a non-empty string")
    if "*" in action or "?" in action:
        raise PolicyError(f"request {request_id!r}: action must not contain wildcards")
    action_parts = action.split(":")
    if len(action_parts) != 2 or not action_parts[0] or not action_parts[1]:
        raise PolicyError(
            f"request {request_id!r}: action must be formatted as 'service:operation'"
        )

    resource = request.get("resource")
    if not isinstance(resource, str) or not resource:
        raise PolicyError(f"request {request_id!r}: resource must be a non-empty string")

    _context_map(request.get("context", {}))
    return request_id


def evaluate_case(payload):
    """Validate and evaluate a full case document; return the report body."""
    if not isinstance(payload, dict):
        raise PolicyError("case document must be a JSON object")
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        raise PolicyError("case 'name' must be a non-empty string")

    layers = parse_layers(payload.get("layers"))

    requests = payload.get("requests")
    if not isinstance(requests, list) or not requests:
        raise PolicyError("case 'requests' must be a non-empty list")

    decisions = []
    summary = dict.fromkeys(DECISIONS, 0)
    seen_ids = set()
    for request in requests:
        request_id = _validate_request(request, seen_ids)
        decision, matched, missing = decide(layers, request)
        decisions.append({
            "id": request_id,
            "decision": decision,
            "matched": matched,
            "missing": missing,
        })
        summary[decision] += 1

    return {
        "name": name,
        "valid": True,
        "error": None,
        "decisions": decisions,
        "summary": summary,
    }
