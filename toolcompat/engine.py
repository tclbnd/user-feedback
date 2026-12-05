"""Compare tool parameter schemas and check tool call arguments.

Rules follow JSON Schema 2020-12 (Core §4.2/§10.2.1/§10.3, Validation §6,
§9.2) and the grading / error-code / output contract in README.md.
"""
import copy

TYPES = ("null", "boolean", "object", "array", "number", "string", "integer")

# Fundamental JSON instance types used for accepted-set comparison; number
# covers both floats and integers (Validation §6.1.1).
_FUNDAMENTAL_TYPES = {
    "null": ("null",),
    "boolean": ("boolean",),
    "object": ("object",),
    "array": ("array",),
    "number": ("int", "float"),
    "string": ("string",),
    "integer": ("int",),
}
_ALL_FUNDAMENTAL = ("null", "boolean", "object", "array", "int", "float", "string")

ALLOWED_KEYS = frozenset((
    "type", "properties", "required", "additionalProperties", "enum",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "default",
    "oneOf", "anyOf", "items", "title", "description",
))
_NUMBER_KEYS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")


class CaseError(ValueError):
    """Invalid input document."""


# --------------------------------------------------------------------------
# Input / schema validation
# --------------------------------------------------------------------------
def _check_schema(schema, where):
    if not isinstance(schema, dict):
        raise CaseError(f"{where}: schema must be an object")
    unknown = set(schema) - ALLOWED_KEYS
    if unknown:
        raise CaseError(f"{where}: unsupported keyword {sorted(unknown)[0]}")
    stype = schema.get("type")
    if stype is not None and (not isinstance(stype, str) or stype not in TYPES):
        raise CaseError(f"{where}: unknown type")
    props = schema.get("properties")
    if props is not None:
        if not isinstance(props, dict) or not all(isinstance(k, str) for k in props):
            raise CaseError(f"{where}: properties must be an object")
        for pname, sub in props.items():
            _check_schema(sub, f"{where}.{pname}")
    required = schema.get("required")
    if required is not None and (
        not isinstance(required, list)
        or any(not isinstance(pname, str) or not pname for pname in required)
    ):
        raise CaseError(f"{where}: required must be an array of non-empty strings")
    if "additionalProperties" in schema and not isinstance(
        schema["additionalProperties"], bool
    ):
        raise CaseError(f"{where}: additionalProperties must be a boolean")
    enum = schema.get("enum")
    if enum is not None and not isinstance(enum, list):
        raise CaseError(f"{where}: enum must be an array")
    for key in _NUMBER_KEYS:
        if key in schema and not _is_number(schema[key]):
            raise CaseError(f"{where}: {key} must be a number")
    for key in ("oneOf", "anyOf"):
        branches = schema.get(key)
        if branches is not None:
            if not isinstance(branches, list) or not branches:
                raise CaseError(f"{where}: {key} must be a non-empty array")
            for i, branch in enumerate(branches):
                _check_schema(branch, f"{where}.{key}[{i}]")
    if "items" in schema:
        _check_schema(schema["items"], f"{where}.items")
    for key in ("title", "description"):
        if key in schema and not isinstance(schema[key], str):
            raise CaseError(f"{where}: {key} must be a string")


def validate(doc):
    if not isinstance(doc, dict) or not isinstance(doc.get("name"), str) or not doc["name"]:
        raise CaseError("expected a named case")
    for key in ("old_schema", "new_schema"):
        schema = doc.get(key)
        _check_schema(schema, key)
        if schema.get("type") != "object":
            raise CaseError(f"{key}: root type must be object")
    calls = doc.get("calls")
    if not isinstance(calls, list) or any(
        not isinstance(c, dict)
        or not isinstance(c.get("id"), str)
        or not c["id"]
        or "args" not in c
        for c in calls
    ):
        raise CaseError("calls must be a list of {id, args} objects")
    if len({c["id"] for c in calls}) != len(calls):
        raise CaseError("call ids must be unique")
    return doc["name"], doc["old_schema"], doc["new_schema"], calls


# --------------------------------------------------------------------------
# Schema compatibility diff
# --------------------------------------------------------------------------
def _type_set(schema):
    """Accepted fundamental instance types.

    JSON Schema 2020-12 Validation §6.1.1: ``integer`` is a subset of
    ``number``, so number expands to both int and float. A schema without
    ``type`` accepts every instance type.
    """
    stype = schema.get("type")
    if stype is None:
        return set(_ALL_FUNDAMENTAL)
    return set(_FUNDAMENTAL_TYPES[stype])


def _json_equal(a, b):
    """Strict JSON-value equality: booleans never equal numbers."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    return a == b


def _enum_contains(enum, value):
    return any(_json_equal(value, member) for member in enum)


def _bounds(schema):
    """Return (lower, upper) bounds; inclusive/exclusive edges are folded in."""
    lower = schema.get("minimum")
    if lower is None and "exclusiveMinimum" in schema:
        lower = schema["exclusiveMinimum"]
    upper = schema.get("maximum")
    if upper is None and "exclusiveMaximum" in schema:
        upper = schema["exclusiveMaximum"]
    return lower, upper


def _bound_narrowed(old_edge, new_edge):
    """True when the new edge rejects instances the old edge accepted."""
    if old_edge is None:
        return new_edge is not None
    if new_edge is None:
        return False
    return new_edge > old_edge


def _bound_widened(old_edge, new_edge):
    if new_edge is None:
        return old_edge is not None
    if old_edge is None:
        return False
    return new_edge < old_edge


def _diff_node(old, new, path, changes):
    # --- type (Validation §6.1.1): compare accepted instance sets ---
    old_types, new_types = _type_set(old), _type_set(new)
    if old_types != new_types:
        if new_types < old_types:
            kind = "TYPE_NARROWED"
        elif old_types < new_types:
            kind = "TYPE_WIDENED"
        else:
            kind = "TYPE_CHANGED"
        changes.append((path, kind, "BREAKING" if kind != "TYPE_WIDENED" else "COMPATIBLE"))

    # --- enum (Validation §6.1.2) ---
    old_enum, new_enum = old.get("enum"), new.get("enum")
    if old_enum is None and new_enum is not None:
        changes.append((path, "ENUM_ADDED", "BREAKING"))
    elif old_enum is not None and new_enum is None:
        changes.append((path, "ENUM_REMOVED", "COMPATIBLE"))
    elif old_enum is not None and new_enum is not None:
        if any(not _enum_contains(new_enum, v) for v in old_enum):
            changes.append((path, "ENUM_VALUE_REMOVED", "BREAKING"))
        if any(not _enum_contains(old_enum, v) for v in new_enum):
            changes.append((path, "ENUM_VALUE_ADDED", "COMPATIBLE"))

    # --- numeric ranges (Validation §6.1.3): one record per direction ---
    old_lo, old_hi = _bounds(old)
    new_lo, new_hi = _bounds(new)
    if _bound_narrowed(old_lo, new_lo) or _bound_narrowed(old_hi, new_hi):
        changes.append((path, "RANGE_NARROWED", "BREAKING"))
    elif _bound_widened(old_lo, new_lo) or _bound_widened(old_hi, new_hi):
        changes.append((path, "RANGE_WIDENED", "COMPATIBLE"))

    # --- additionalProperties (Validation §9.2) ---
    old_closed = old.get("additionalProperties") is False
    new_closed = new.get("additionalProperties") is False
    if not old_closed and new_closed:
        changes.append((path, "ADDITIONAL_CLOSED", "BREAKING"))
    elif old_closed and not new_closed:
        changes.append((path, "ADDITIONAL_OPENED", "COMPATIBLE"))

    # --- composition (Core §10.2.1.3 applicators) ---
    for key, suffix in (("oneOf", "/oneOf"), ("anyOf", "/anyOf")):
        if key in old or key in new:
            if old.get(key) != new.get(key):
                changes.append((path + suffix, "COMPOSITION_CHANGED", "BREAKING"))

    # --- properties and required ---
    old_props, new_props = old.get("properties", {}), new.get("properties", {})
    old_req, new_req = set(old.get("required", [])), set(new.get("required", []))
    for pname in sorted(set(old_props) | set(new_props)):
        prop_path = f"{path}/properties/{pname}"
        if pname not in old_props:
            if pname in new_req:
                changes.append((prop_path, "REQUIRED_ADDED", "BREAKING"))
            else:
                changes.append((prop_path, "PROPERTY_ADDED", "COMPATIBLE"))
            continue
        if pname not in new_props:
            level = "BREAKING" if new_closed else "COMPATIBLE"
            changes.append((prop_path, "PROPERTY_REMOVED", level))
            continue
        if pname not in old_req and pname in new_req:
            changes.append((prop_path, "REQUIRED_ADDED", "BREAKING"))
        elif pname in old_req and pname not in new_req:
            changes.append((prop_path, "REQUIRED_REMOVED", "COMPATIBLE"))
        _diff_node(old_props[pname], new_props[pname], prop_path, changes)

    # --- array items (missing items schema defaults to {}, Core §10.2.1) ---
    if "items" in old or "items" in new:
        _diff_node(old.get("items", {}), new.get("items", {}), f"{path}/items", changes)


def diff_schemas(old, new):
    changes = []
    _diff_node(old, new, "", changes)
    changes = sorted(set(changes))
    return [dict(path=p, kind=k, level=lv) for p, k, lv in changes]


# --------------------------------------------------------------------------
# Instance validation
# --------------------------------------------------------------------------
def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_ok(name, v):
    if name == "null":
        return v is None
    if name == "boolean":
        return isinstance(v, bool)
    if name == "object":
        return isinstance(v, dict)
    if name == "array":
        return isinstance(v, list)
    if name == "string":
        return isinstance(v, str)
    if name == "number":
        return _is_number(v)
    if name == "integer":
        # Core §4.2.1: booleans are not integers; floats without fraction are.
        return (isinstance(v, int) and not isinstance(v, bool)) or (
            isinstance(v, float) and v.is_integer()
        )
    return False


def _branch_errors(schema, v):
    found = []
    check_value(schema, v, "", found)
    return found


def check_value(schema, v, path, errors):
    # Type first: a type mismatch only reports TYPE_MISMATCH (README contract).
    if "type" in schema and not _type_ok(schema["type"], v):
        errors.append((path, "TYPE_MISMATCH"))
        return

    if "enum" in schema and not _enum_contains(schema["enum"], v):
        errors.append((path, "ENUM_MISMATCH"))

    if _is_number(v):
        if "minimum" in schema and v < schema["minimum"]:
            errors.append((path, "OUT_OF_RANGE"))
        if "maximum" in schema and v > schema["maximum"]:
            errors.append((path, "OUT_OF_RANGE"))
        if "exclusiveMinimum" in schema and v <= schema["exclusiveMinimum"]:
            errors.append((path, "OUT_OF_RANGE"))
        if "exclusiveMaximum" in schema and v >= schema["exclusiveMaximum"]:
            errors.append((path, "OUT_OF_RANGE"))

    if isinstance(v, dict):
        closed = schema.get("additionalProperties") is False
        props = schema.get("properties", {})
        for pname in schema.get("required", []):
            if pname not in v:
                errors.append((f"{path}/{pname}", "REQUIRED_MISSING"))
        for pname, value in v.items():
            if pname in props:
                check_value(props[pname], value, f"{path}/{pname}", errors)
            elif closed:
                errors.append((f"{path}/{pname}", "ADDITIONAL_PROPERTY"))

    if isinstance(v, list) and "items" in schema:
        for i, item in enumerate(v):
            check_value(schema["items"], item, f"{path}/{i}", errors)

    if "oneOf" in schema:
        matched = sum(
            1 for branch in schema["oneOf"] if not _branch_errors(branch, v)
        )
        if matched == 0:
            errors.append((path, "NO_ONEOF_MATCH"))
        elif matched > 1:
            errors.append((path, "AMBIGUOUS_ONEOF"))

    if "anyOf" in schema and all(
        _branch_errors(branch, v) for branch in schema["anyOf"]
    ):
        errors.append((path, "NO_ANYOF_MATCH"))


def _errors(schema, v):
    found = []
    check_value(schema, v, "", found)
    return found


# --------------------------------------------------------------------------
# Default application (Validation §10.2.1 annotations)
# --------------------------------------------------------------------------
def fill_defaults(schema, v):
    """Fill defaults only inside objects the caller supplied.

    Inserted default values are independent copies and are never expanded
    themselves, so a default object cannot materialise nested configuration.
    Caller-supplied arrays are descended into so their element objects can
    receive their own defaults.
    """
    if isinstance(v, dict):
        props = schema.get("properties", {})
        for pname, sub in props.items():
            if pname not in v and "default" in sub:
                v[pname] = copy.deepcopy(sub["default"])
            elif pname in v:
                fill_defaults(sub, v[pname])
    elif isinstance(v, list) and "items" in schema:
        for item in v:
            fill_defaults(schema["items"], item)


# --------------------------------------------------------------------------
# Case orchestration
# --------------------------------------------------------------------------
def evaluate_case(doc):
    name, old, new, calls = validate(doc)
    changes = diff_schemas(old, new)
    levels = {c["level"] for c in changes}
    verdict = "BREAKING" if "BREAKING" in levels else ("COMPATIBLE" if changes else "IDENTICAL")
    results = []
    for call in calls:
        # Validate first; never mutate caller data on failure.
        errors = sorted(set(_errors(new, call["args"])))
        if errors:
            results.append(dict(
                id=call["id"],
                ok=False,
                errors=[dict(path=p, code=c) for p, c in errors],
                args=None,
            ))
            continue
        args = copy.deepcopy(call["args"])
        fill_defaults(new, args)
        results.append(dict(id=call["id"], ok=True, errors=[], args=args))
    return dict(
        name=name,
        valid=True,
        error=None,
        verdict=verdict,
        changes=changes,
        calls=results,
    )
