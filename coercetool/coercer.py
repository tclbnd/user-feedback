"""LLM Function Calling argument coercion and schema validation engine.

Implements the contract documented in ``README.md``:

* ``strict`` / ``coerce`` modes with an explicit coercion cost model;
* precise scalar coercion (``bool`` is never accepted as ``int``, float is
  never silently truncated, numeric strings use an explicit grammar);
* JSON-string unwrapping for stringified arrays / objects;
* field alias mapping with conflict arbitration;
* zero-cost default filling;
* enum exact matching plus unique case-insensitive normalization and
  ambiguity detection;
* ``enum`` / ``minimum`` / ``maximum`` / ``minLength`` / ``maxLength`` /
  ``minItems`` / ``maxItems`` validation on converted values;
* ``anyOf`` branch selection by minimum total coercion cost with
  declaration-order tie breaking.

Standard library only, Python 3.9+.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, List, Tuple

# ---------------------------------------------------------------------------
# Error codes (part of the public result contract)
# ---------------------------------------------------------------------------

TYPE_ERROR = "TYPE_ERROR"
REQUIRED = "REQUIRED"
ALIAS_CONFLICT = "ALIAS_CONFLICT"
ENUM_AMBIGUOUS = "ENUM_AMBIGUOUS"
ANYOF_FAILED = "ANYOF_FAILED"
CONSTRAINT_ERROR = "CONSTRAINT_ERROR"

# Numeric-string grammars (ASCII digits only; underscores are rejected).
_INTEGER_STRING_RE = re.compile(r"[+-]?[0-9]+\Z")
_DECIMAL_STRING_RE = re.compile(
    r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z"
)

_BOOL_TRUE_TOKENS = frozenset({"true", "1"})
_BOOL_FALSE_TOKENS = frozenset({"false", "0"})
_NULL_TOKENS = frozenset({"null"})

# Sentinel for a failed JSON container parse.
_UNPARSEABLE = object()


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _pointer_join(path: str, token: Any) -> str:
    """Append an RFC 6901 reference token to a JSON Pointer."""
    escaped = str(token).replace("~", "~0").replace("/", "~1")
    return f"{path}/{escaped}"


def _parse_json_container(text: str, expected: type) -> Any:
    """Parse a JSON string and require a list/dict container."""
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return _UNPARSEABLE
    if expected is list and isinstance(parsed, list):
        return parsed
    if expected is dict and isinstance(parsed, dict):
        return parsed
    return _UNPARSEABLE


def _enum_equal(item: Any, value: Any) -> bool:
    """Strict JSON-ish equality that keeps ``bool`` distinct from ``int``."""
    if isinstance(item, bool) or isinstance(value, bool):
        return isinstance(item, bool) and isinstance(value, bool) and item == value
    try:
        return bool(item == value)
    except Exception:  # pragma: no cover - defensive for exotic values
        return False


class _State:
    """Mutable per-evaluation state: collected errors and coercion cost."""

    __slots__ = ("errors", "cost")

    def __init__(self) -> None:
        self.errors: List[Tuple[str, str]] = []
        self.cost = 0

    def error(self, path: str, code: str) -> None:
        self.errors.append((path, code))

    def charge(self, amount: int = 1) -> None:
        self.cost += amount


# ---------------------------------------------------------------------------
# Scalar coercion
# ---------------------------------------------------------------------------


def _coerce_integer(value: Any, path: str, strict: bool, st: _State) -> Any:
    # bool is a subclass of int in Python, but the contract rejects it.
    if isinstance(value, bool):
        st.error(path, TYPE_ERROR)
        return value
    if isinstance(value, int):
        return value  # exact integer, cost 0
    if strict:
        st.error(path, TYPE_ERROR)
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            st.charge()
            return int(value)  # 5.0 -> 5; 5.5 / inf / nan rejected
        st.error(path, TYPE_ERROR)
        return value
    if isinstance(value, str):
        token = value.strip()
        if _INTEGER_STRING_RE.fullmatch(token):
            st.charge()
            return int(token)
        st.error(path, TYPE_ERROR)
        return value
    st.error(path, TYPE_ERROR)
    return value


def _coerce_number(value: Any, path: str, strict: bool, st: _State) -> Any:
    if isinstance(value, bool):
        st.error(path, TYPE_ERROR)
        return value
    if isinstance(value, int):
        return value  # finite JSON integer, cost 0
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        st.error(path, TYPE_ERROR)  # NaN / Infinity
        return value
    if strict:
        st.error(path, TYPE_ERROR)
        return value
    if isinstance(value, str):
        token = value.strip()
        if _DECIMAL_STRING_RE.fullmatch(token):
            try:
                parsed = float(token)
            except ValueError:
                parsed = math.nan
            if math.isfinite(parsed):
                st.charge()
                return parsed
        st.error(path, TYPE_ERROR)  # "NaN", "Infinity", "1_000", "abc", ...
        return value
    st.error(path, TYPE_ERROR)
    return value


def _coerce_boolean(value: Any, path: str, strict: bool, st: _State) -> Any:
    if isinstance(value, bool):
        return value  # cost 0
    if strict:
        st.error(path, TYPE_ERROR)
        return value
    if isinstance(value, str):
        token = value.strip().lower()
        if token in _BOOL_TRUE_TOKENS:
            st.charge()
            return True
        if token in _BOOL_FALSE_TOKENS:
            st.charge()
            return False
    # Numeric 1/0 and anything else are NOT implicitly turned into bool.
    st.error(path, TYPE_ERROR)
    return value


def _coerce_null(value: Any, path: str, strict: bool, st: _State) -> Any:
    if value is None:
        return None
    if not strict and isinstance(value, str) and value.strip().lower() in _NULL_TOKENS:
        st.charge()
        return None
    st.error(path, TYPE_ERROR)
    return value


def _coerce_string(value: Any, path: str, strict: bool, st: _State) -> Any:
    if isinstance(value, str):
        return value  # cost 0
    if strict:
        st.error(path, TYPE_ERROR)
        return value
    if isinstance(value, bool):
        st.charge()
        return "true" if value else "false"
    if isinstance(value, int):
        st.charge()
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value):
            st.charge()
            return str(value)
        st.error(path, TYPE_ERROR)
        return value
    # null / list / dict are explicitly rejected as string sources.
    st.error(path, TYPE_ERROR)
    return value


# ---------------------------------------------------------------------------
# Container coercion
# ---------------------------------------------------------------------------


def _coerce_array_items(
    schema: Dict[str, Any], arr: List[Any], path: str, strict: bool, st: _State
) -> List[Any]:
    item_schema = schema.get("items")
    out: List[Any] = []
    for index, item in enumerate(arr):
        child_path = _pointer_join(path, index)
        if isinstance(item_schema, dict):
            out.append(_coerce_node(item_schema, item, child_path, strict, st))
        else:
            out.append(item)
    return out


def _coerce_array(
    schema: Dict[str, Any], value: Any, path: str, strict: bool, st: _State
) -> Any:
    if isinstance(value, list):
        return _coerce_array_items(schema, value, path, strict, st)
    if not strict and isinstance(value, str):
        parsed = _parse_json_container(value, list)
        if parsed is not _UNPARSEABLE:
            st.charge()  # JSON string unwrap
            return _coerce_array_items(schema, parsed, path, strict, st)
    st.error(path, TYPE_ERROR)
    return value


def _build_alias_map(props: Dict[str, Any]) -> Dict[str, str]:
    alias_map: Dict[str, str] = {}
    for canonical, sub_schema in props.items():
        if not isinstance(sub_schema, dict):
            continue
        aliases = sub_schema.get("aliases")
        if not isinstance(aliases, list):
            continue
        for alias in aliases:
            # Canonical field names always win over alias declarations.
            if isinstance(alias, str) and alias and alias not in props:
                alias_map.setdefault(alias, canonical)
    return alias_map


def _coerce_object(
    schema: Dict[str, Any], value: Any, path: str, strict: bool, st: _State
) -> Any:
    props = schema.get("properties")
    props = props if isinstance(props, dict) else {}

    # JSON-stringified object secondary unpacking (coerce mode only).
    if isinstance(value, str):
        if strict:
            st.error(path, TYPE_ERROR)
            return value
        parsed = _parse_json_container(value, dict)
        if parsed is _UNPARSEABLE:
            st.error(path, TYPE_ERROR)
            return value
        st.charge()  # JSON string unwrap
        value = parsed

    if not isinstance(value, dict):
        st.error(path, TYPE_ERROR)
        return value

    alias_map = _build_alias_map(props) if not strict else {}

    # Resolve raw keys onto canonical field names and detect conflicts.
    resolved: Dict[str, Any] = {}
    occurrence_keys: Dict[str, List[str]] = {}
    unknown: List[Tuple[Any, Any]] = []

    for raw_key, raw_value in value.items():
        if isinstance(raw_key, str) and raw_key in props:
            target = raw_key  # primary field
        elif isinstance(raw_key, str) and raw_key in alias_map:
            target = alias_map[raw_key]
            st.charge()  # field alias mapping event
        else:
            unknown.append((raw_key, raw_value))
            continue
        occurrence_keys.setdefault(target, []).append(raw_key)
        if target not in resolved:
            resolved[target] = raw_value

    for target, keys in occurrence_keys.items():
        alias_keys = [key for key in keys if key != target]
        primary_present = target in keys
        if (primary_present and alias_keys) or len(alias_keys) >= 2:
            st.error(_pointer_join(path, target), ALIAS_CONFLICT)

    required = schema.get("required")
    required_list = required if isinstance(required, list) else []
    additional = schema.get("additionalProperties", True)

    out: Dict[str, Any] = {}

    # Known properties, in schema declaration order.
    for name, sub_schema in props.items():
        child_path = _pointer_join(path, name)
        sub_schema = sub_schema if isinstance(sub_schema, dict) else {}
        if name in resolved:
            out[name] = _coerce_node(
                sub_schema, resolved[name], child_path, strict, st
            )
        elif "default" in sub_schema:
            # Default filling costs zero; the default is still validated /
            # coerced against the property schema.
            out[name] = _coerce_node(
                sub_schema, sub_schema["default"], child_path, strict, st
            )
        elif name in required_list:
            st.error(child_path, REQUIRED)

    # required entries that reference no declared property.
    for req in required_list:
        if req not in props and req not in value:
            st.error(_pointer_join(path, req), REQUIRED)

    # Unknown / non-mapped keys.
    for raw_key, raw_value in unknown:
        child_path = _pointer_join(path, raw_key)
        if additional is False:
            st.error(child_path, CONSTRAINT_ERROR)
        else:
            out[raw_key] = raw_value

    return out


# ---------------------------------------------------------------------------
# Enum and constraint validation (on the converted value)
# ---------------------------------------------------------------------------


def _check_enum(
    enum: Any, value: Any, path: str, strict: bool, st: _State
) -> Any:
    if not isinstance(enum, list) or not enum:
        return value

    # Exact, type-strict match -> cost 0.
    for item in enum:
        if _enum_equal(item, value):
            return value

    # Case-insensitive unique normalization (coerce mode only).
    if not strict and isinstance(value, str):
        lowered = value.lower()
        case_matches = [
            item
            for item in enum
            if isinstance(item, str) and item.lower() == lowered
        ]
        if len(case_matches) == 1:
            st.charge()  # enum case correction
            return case_matches[0]
        if len(case_matches) > 1:
            st.error(path, ENUM_AMBIGUOUS)
            return value

    st.error(path, CONSTRAINT_ERROR)
    return value


def _check_constraints(
    schema: Dict[str, Any], value: Any, path: str, strict: bool, st: _State
) -> Any:
    if "enum" in schema:
        value = _check_enum(schema["enum"], value, path, strict, st)

    if isinstance(value, bool):
        # Booleans are not subject to numeric / length / item bounds.
        return value

    if isinstance(value, (int, float)):
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if (
            isinstance(minimum, (int, float))
            and not isinstance(minimum, bool)
            and value < minimum
        ):
            st.error(path, CONSTRAINT_ERROR)
        if (
            isinstance(maximum, (int, float))
            and not isinstance(maximum, bool)
            and value > maximum
        ):
            st.error(path, CONSTRAINT_ERROR)

    elif isinstance(value, str):
        min_length = schema.get("minLength")
        max_length = schema.get("maxLength")
        if isinstance(min_length, int) and not isinstance(min_length, bool):
            if len(value) < min_length:
                st.error(path, CONSTRAINT_ERROR)
        if isinstance(max_length, int) and not isinstance(max_length, bool):
            if len(value) > max_length:
                st.error(path, CONSTRAINT_ERROR)

    elif isinstance(value, list):
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        if isinstance(min_items, int) and not isinstance(min_items, bool):
            if len(value) < min_items:
                st.error(path, CONSTRAINT_ERROR)
        if isinstance(max_items, int) and not isinstance(max_items, bool):
            if len(value) > max_items:
                st.error(path, CONSTRAINT_ERROR)

    return value


# ---------------------------------------------------------------------------
# anyOf branch selection (minimum coercion cost)
# ---------------------------------------------------------------------------


def _coerce_any_of(
    schema: Dict[str, Any], value: Any, path: str, strict: bool, st: _State
) -> Any:
    branches = schema.get("anyOf")
    if not isinstance(branches, list) or not branches:
        st.error(path, ANYOF_FAILED)
        return value

    best_value: Any = value
    best_cost = None

    for branch in branches:
        branch_state = _State()
        branch_schema = branch if isinstance(branch, dict) else {}
        candidate = _coerce_node(
            branch_schema, value, path, strict, branch_state
        )
        if branch_state.errors:
            continue
        # Strict `<` keeps the first branch on equal cost (declaration order).
        if best_cost is None or branch_state.cost < best_cost:
            best_cost = branch_state.cost
            best_value = candidate

    if best_cost is None:
        st.error(path, ANYOF_FAILED)
        return value

    st.cost += best_cost
    return best_value


# ---------------------------------------------------------------------------
# Root entry points
# ---------------------------------------------------------------------------


def _coerce_node(
    schema: Any, value: Any, path: str, strict: bool, st: _State
) -> Any:
    if not isinstance(schema, dict):
        return value

    if "anyOf" in schema:
        return _coerce_any_of(schema, value, path, strict, st)

    schema_type = schema.get("type")
    if schema_type == "integer":
        value = _coerce_integer(value, path, strict, st)
    elif schema_type == "number":
        value = _coerce_number(value, path, strict, st)
    elif schema_type == "boolean":
        value = _coerce_boolean(value, path, strict, st)
    elif schema_type == "null":
        value = _coerce_null(value, path, strict, st)
    elif schema_type == "string":
        value = _coerce_string(value, path, strict, st)
    elif schema_type == "array":
        value = _coerce_array(schema, value, path, strict, st)
    elif schema_type == "object":
        value = _coerce_object(schema, value, path, strict, st)
    # Unknown / absent type: pass the value through unchanged.

    return _check_constraints(schema, value, path, strict, st)


def coerce_arguments(
    schema: Dict[str, Any], arguments: Any, mode: str = "coerce"
) -> Dict[str, Any]:
    """Coerce and validate ``arguments`` against ``schema``.

    Returns the operation result envelope described in README.md.
    """
    strict = mode == "strict"
    state = _State()
    value = _coerce_node(schema, arguments, "", strict, state)

    if state.errors:
        unique_errors = sorted(set(state.errors))
        return {
            "op": "coerce",
            "ok": False,
            "coercions": 0,
            "value": None,
            "errors": [{"path": path, "code": code} for path, code in unique_errors],
        }

    return {
        "op": "coerce",
        "ok": True,
        "coercions": state.cost,
        "value": value,
        "errors": [],
    }


def run_operations(operations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Run every operation from an input payload in order."""
    return [
        coerce_arguments(
            item["schema"],
            item["arguments"],
            item.get("mode", "coerce"),
        )
        for item in operations
    ]

