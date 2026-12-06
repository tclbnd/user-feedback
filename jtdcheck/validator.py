"""RFC 8927 JSON Type Definition (JTD) schema & instance validator.

Implements the eight normative JTD schema forms (Empty, Ref, Type, Enum,
Elements, Properties, Values, Discriminator), strict schema verification per
RFC 8927 section 2.2 and instance validation with the RFC 8927 section 3.2/3.3
diagnostic error paths.
"""

import re

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

INT_RANGES = {
    "int8": (-128, 127),
    "uint8": (0, 255),
    "int16": (-32768, 32767),
    "uint16": (0, 65535),
    "int32": (-2147483648, 2147483647),
    "uint32": (0, 4294967295),
}
TYPE_NAMES = frozenset(
    ("boolean", "string", "timestamp", "float32", "float64")
    + tuple(INT_RANGES)
)

# Keywords that select one of the eight schema forms (properties and
# optionalProperties together constitute the single Properties form).
FORM_KEYWORDS = frozenset((
    "ref", "type", "enum", "elements",
    "properties", "optionalProperties", "values", "discriminator",
))
PROPERTIES_GROUP = frozenset(("properties", "optionalProperties"))
COMMON_KEYWORDS = frozenset(("nullable", "metadata"))
# "mapping" is not a form selector itself; it is structurally bound to
# "discriminator" and validated in the discriminator branch below.
MAPPING_KEYWORD = frozenset(("mapping",))
# "additionalProperties" belongs to the Properties form only.
ADDITIONAL_KEYWORD = frozenset(("additionalProperties",))
ROOT_KEYWORDS = (FORM_KEYWORDS | COMMON_KEYWORDS | MAPPING_KEYWORD
                 | ADDITIONAL_KEYWORD | frozenset(("definitions",)))
NON_ROOT_KEYWORDS = (FORM_KEYWORDS | COMMON_KEYWORDS
                     | MAPPING_KEYWORD | ADDITIONAL_KEYWORD)

# Mapping entries may only use the Properties form (possibly the empty one).
MAPPING_FORBIDDEN = frozenset((
    "ref", "type", "enum", "elements", "values", "discriminator",
))

# Hard guard so pathological nesting can never overflow the C stack.
_MAX_DEPTH = 500

# RFC 3339 date-time: full date, mandatory time-of-day and mandatory offset.
_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt]"
    r"(\d{2}):(\d{2}):(\d{2})(\.\d+)?"
    r"(?:[Zz]|[+-](\d{2}):(\d{2}))$"
)


class _CyclicRef(Exception):
    """Raised when a ref descends into itself against the same instance."""


# ---------------------------------------------------------------------------
# Schema verification (RFC 8927 section 2.2)
# ---------------------------------------------------------------------------

def _check(schema, root, is_root):
    if not isinstance(schema, dict):
        return False

    allowed = ROOT_KEYWORDS if is_root else NON_ROOT_KEYWORDS
    if any(key not in allowed for key in schema):
        return False

    # definitions is legal only at the root schema.
    if not is_root and "definitions" in schema:
        return False

    # additionalProperties belongs to the Properties form and therefore
    # cannot appear on a schema that has no properties / optionalProperties.
    if "additionalProperties" in schema and not (
        "properties" in schema or "optionalProperties" in schema
    ):
        return False

    # definitions: root-only keyword, must be an object mapping to schemas.
    if "definitions" in schema:
        defs = schema["definitions"]
        if not isinstance(defs, dict):
            return False
        for sub in defs.values():
            if not _check(sub, root, False):
                return False

    if "nullable" in schema and not isinstance(schema["nullable"], bool):
        return False
    if "metadata" in schema and not isinstance(schema["metadata"], dict):
        return False

    # Discriminator form: discriminator and mapping must appear together.
    if "discriminator" in schema or "mapping" in schema:
        if "discriminator" not in schema or "mapping" not in schema:
            return False
        tag = schema["discriminator"]
        mapping = schema["mapping"]
        if not isinstance(tag, str) or not tag:
            return False
        if not isinstance(mapping, dict) or not mapping:
            return False
        for sub in mapping.values():
            if not isinstance(sub, dict):
                return False
            # Mapping entries are restricted to the Properties form.
            if any(bad in sub for bad in MAPPING_FORBIDDEN):
                return False
            if not _check(sub, root, False):
                return False
            tag_keys = set(sub.get("properties", {})) | set(
                sub.get("optionalProperties", {})
            )
            if tag in tag_keys:
                return False
        # A discriminator schema cannot combine any other form.
        other = FORM_KEYWORDS - frozenset(("discriminator",))
        if any(key in schema for key in other):
            return False
        return True

    # Determine which non-discriminator form groups are present.
    groups = set()
    for key in schema:
        if key in PROPERTIES_GROUP:
            groups.add("__properties__")
        elif key in FORM_KEYWORDS:
            groups.add(key)
    if len(groups) > 1:
        return False

    # Ref form: target must exist in the root definitions.
    if "ref" in schema:
        target = schema["ref"]
        if not isinstance(target, str) or not target:
            return False
        defs = root.get("definitions")
        if not isinstance(defs, dict) or target not in defs:
            return False
        return True

    # Type form.
    if "type" in schema:
        return isinstance(schema["type"], str) and schema["type"] in TYPE_NAMES

    # Enum form: non-empty array of unique strings.
    if "enum" in schema:
        members = schema["enum"]
        if not isinstance(members, list) or not members:
            return False
        if any(not isinstance(member, str) for member in members):
            return False
        if len(set(members)) != len(members):
            return False
        return True

    # Elements / Values forms: the nested schema must itself be valid.
    if "elements" in schema:
        return _check(schema["elements"], root, False)
    if "values" in schema:
        return _check(schema["values"], root, False)

    # Properties form.
    if groups:
        props = schema.get("properties")
        optional = schema.get("optionalProperties")
        if props is not None and not isinstance(props, dict):
            return False
        if optional is not None and not isinstance(optional, dict):
            return False
        for sub in (props or {}).values():
            if not _check(sub, root, False):
                return False
        for sub in (optional or {}).values():
            if not _check(sub, root, False):
                return False
        if props is not None and optional is not None:
            if set(props) & set(optional):
                return False
        if "additionalProperties" in schema:
            if not isinstance(schema["additionalProperties"], bool):
                return False
        return True

    # Empty form.
    return True


def check_schema(schema):
    ok = isinstance(schema, dict) and _check(schema, schema, True)
    return {
        "op": "check_schema",
        "ok": ok,
        "error_code": None if ok else "INVALID_SCHEMA",
    }


# ---------------------------------------------------------------------------
# Timestamp validation (RFC 3339, including leap-year legality)
# ---------------------------------------------------------------------------

def _is_leap_year(year):
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def _valid_timestamp(value):
    if not isinstance(value, str):
        return False
    match = _TS_RE.match(value)
    if match is None:
        return False
    year = int(match.group(1))
    month = int(match.group(2))
    day = int(match.group(3))
    hour = int(match.group(4))
    minute = int(match.group(5))
    second = int(match.group(6))
    off_hour = match.group(8)
    off_minute = match.group(9)

    if not 1 <= month <= 12:
        return False
    month_days = [
        31, 29 if _is_leap_year(year) else 28, 31, 30, 31, 30,
        31, 31, 30, 31, 30, 31,
    ]
    if not 1 <= day <= month_days[month - 1]:
        return False
    if hour > 23 or minute > 59 or second > 60:  # 60 == leap second
        return False
    if off_hour is not None:
        if int(off_hour) > 23 or int(off_minute) > 59:
            return False
    return True


def _type_ok(type_name, inst):
    if type_name == "boolean":
        return isinstance(inst, bool)
    if type_name == "string":
        return isinstance(inst, str)
    if type_name == "timestamp":
        return _valid_timestamp(inst)
    if type_name in ("float32", "float64"):
        # bool is an int subclass in Python but is never a JTD number.
        return isinstance(inst, (int, float)) and not isinstance(inst, bool)
    if type_name in INT_RANGES:
        if not isinstance(inst, int) or isinstance(inst, bool):
            return False
        low, high = INT_RANGES[type_name]
        return low <= inst <= high
    return False


# ---------------------------------------------------------------------------
# Instance validation (RFC 8927 sections 3.2 and 3.3)
# ---------------------------------------------------------------------------

def _val(schema, inst, ipath, spath, errs, root, active, depth, tag=None):
    if depth > _MAX_DEPTH:
        raise _CyclicRef()

    # nullable: an explicit JSON null is accepted before form handling.
    if inst is None and schema.get("nullable") is True:
        return

    if "ref" in schema:
        name = schema["ref"]
        key = (name, id(inst))
        if key in active:  # direct cyclic reference on the same instance
            raise _CyclicRef()
        target = root["definitions"][name]
        active.add(key)
        try:
            _val(target, inst, ipath, ["definitions", name],
                 errs, root, active, depth + 1, tag)
        finally:
            active.discard(key)
        return

    if "type" in schema:
        if not _type_ok(schema["type"], inst):
            errs.append({"instance_path": ipath,
                         "schema_path": spath + ["type"]})
        return

    if "enum" in schema:
        if inst not in schema["enum"]:
            errs.append({"instance_path": ipath,
                         "schema_path": spath + ["enum"]})
        return

    if "elements" in schema:
        if not isinstance(inst, list):
            errs.append({"instance_path": ipath,
                         "schema_path": spath + ["elements"]})
            return
        sub = schema["elements"]
        for i, item in enumerate(inst):
            _val(sub, item, ipath + [str(i)], spath + ["elements"],
                 errs, root, active, depth + 1, tag)
        return

    if "values" in schema:
        if not isinstance(inst, dict):
            errs.append({"instance_path": ipath,
                         "schema_path": spath + ["values"]})
            return
        sub = schema["values"]
        for key in sorted(inst):
            _val(sub, inst[key], ipath + [key], spath + ["values"],
                 errs, root, active, depth + 1, tag)
        return

    if "discriminator" in schema:
        disc = schema["discriminator"]
        mapping = schema["mapping"]
        if not isinstance(inst, dict):
            errs.append({"instance_path": ipath,
                         "schema_path": spath + ["discriminator"]})
            return
        tag_value = inst.get(disc)
        if not isinstance(tag_value, str) or tag_value not in mapping:
            errs.append({"instance_path": ipath,
                         "schema_path": spath + ["discriminator"]})
            return
        _val(mapping[tag_value], inst, ipath,
             spath + ["mapping", tag_value],
             errs, root, active, depth + 1, disc)
        return

    if "properties" in schema or "optionalProperties" in schema:
        form_key = "properties" if "properties" in schema else "optionalProperties"
        props = schema.get("properties", {})
        optional = schema.get("optionalProperties", {})

        if not isinstance(inst, dict):
            errs.append({"instance_path": ipath,
                         "schema_path": spath + [form_key]})
            return

        for key, sub in props.items():
            if key not in inst:
                errs.append({"instance_path": ipath,
                             "schema_path": spath + ["properties", key]})
            else:
                _val(sub, inst[key], ipath + [key],
                     spath + ["properties", key],
                     errs, root, active, depth + 1)
        for key, sub in optional.items():
            if key in inst:
                _val(sub, inst[key], ipath + [key],
                     spath + ["optionalProperties", key],
                     errs, root, active, depth + 1)

        if schema.get("additionalProperties") is not True:
            allowed = set(props) | set(optional)
            if tag is not None:
                allowed.add(tag)  # the discriminator tag is structural
            for key in inst:
                if key not in allowed:
                    errs.append({"instance_path": ipath + [key],
                                 "schema_path": spath + [form_key]})
        return

    # Empty form accepts every instance.


def validate_instance(schema, instance):
    verdict = check_schema(schema)
    if not verdict["ok"]:
        return {"op": "validate", "ok": False,
                "error_code": "INVALID_SCHEMA",
                "valid_instance": None, "errors": None}
    errs = []
    try:
        _val(schema, instance, [], [], errs, schema, set(), 0)
    except _CyclicRef:
        return {"op": "validate", "ok": True,
                "error_code": "CYCLIC_REF",
                "valid_instance": False, "errors": []}
    errs.sort(key=lambda e: (e["instance_path"], e["schema_path"]))
    return {"op": "validate", "ok": True, "error_code": None,
            "valid_instance": len(errs) == 0, "errors": errs}


def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "check_schema":
            out.append(check_schema(item["schema"]))
        else:
            out.append(validate_instance(item["schema"], item["instance"]))
    return out
