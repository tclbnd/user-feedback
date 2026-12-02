"""RFC 6570 URI Template parser, validator, and expansion engine (Level 1-4)."""
import math
import re
from urllib.parse import unquote


class TemplateError(ValueError):
    """Raised on template syntax or expansion errors."""


# ---------------------------------------------------------------------------
# Operator table (RFC 6570 Appendix A)
# ---------------------------------------------------------------------------
# operator -> (first, sep, named, ifemp, allow_reserved)
_OPERATORS = {
    "":  ("",  ",", False, "",  False),
    "+": ("",  ",", False, "",  True),
    "#": ("#", ",", False, "",  True),
    ".": (".", ".", False, "",  False),
    "/": ("/", "/", False, "",  False),
    ";": (";", ";", True,  "",  False),
    "?": ("?", "&", True,  "=", False),
    "&": ("&", "&", True,  "=", False),
}

# Operators reserved by the RFC grammar but deliberately not implemented.
_RESERVED_OPERATORS = frozenset("=,!@|")

_UNRESERVED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)
_RESERVED = frozenset(":/?#[]@!$&'()*+,;=")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")

# varname = varchar *( ["."] varchar ); varchar = ALPHA / DIGIT / "_" / pct-encoded
_VARCHAR = r"(?:[A-Za-z0-9_]|%[0-9A-Fa-f]{2})"
_VARNAME_RE = re.compile(rf"^{_VARCHAR}+(?:\.{_VARCHAR}+)*$")
_PREFIX_RE = re.compile(r"^[1-9][0-9]{0,3}$")
MAX_PREFIX = 9999


# ---------------------------------------------------------------------------
# Encoding helpers
# ---------------------------------------------------------------------------
def _pct_encode(text, allow_reserved):
    """Percent-encode *text* as UTF-8.

    ``unreserved`` characters are always copied verbatim.  When
    ``allow_reserved`` is true (the ``U+R`` class used by ``+``, ``#`` and
    literal text), reserved characters and syntactically valid ``%HH``
    triplets are copied verbatim as well.  Everything else, including a
    stray ``%``, is encoded as uppercase ``%XX`` over its UTF-8 bytes.
    """
    out = []
    index = 0
    length = len(text)
    while index < length:
        ch = text[index]
        if (
            allow_reserved
            and ch == "%"
            and index + 2 < length
            and text[index + 1] in _HEX_DIGITS
            and text[index + 2] in _HEX_DIGITS
        ):
            out.append(text[index:index + 3])
            index += 3
            continue
        if ch in _UNRESERVED or (allow_reserved and ch in _RESERVED):
            out.append(ch)
        else:
            try:
                raw = ch.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise TemplateError(f"value is not valid unicode: {exc}") from exc
            out.extend("%%%02X" % byte for byte in raw)
        index += 1
    return "".join(out)


# ---------------------------------------------------------------------------
# Variable binding validation / normalisation
# ---------------------------------------------------------------------------
def _check_scalar(value, where):
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TemplateError(f"{where}: non-finite number is not supported")
        return
    raise TemplateError(f"{where}: unsupported value type {type(value).__name__}")


def _validate_value(name, value):
    """Validate one variable binding, rejecting nested composites."""
    where = f"variable {name!r}"
    if value is None or isinstance(value, (str, bool, int, float)):
        _check_scalar(value, where)
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, (list, dict)):
                raise TemplateError(f"{where}: nested collections are not allowed")
            _check_scalar(item, f"{where}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TemplateError(f"{where}: object keys must be strings")
            if isinstance(item, (list, dict)):
                raise TemplateError(f"{where}: nested collections are not allowed")
            _check_scalar(item, f"{where}[{key!r}]")
        return
    raise TemplateError(f"{where}: unsupported value type {type(value).__name__}")


def _validate_variables(variables, where="variables"):
    if not isinstance(variables, dict):
        raise TemplateError(f"{where} must be an object")
    for name, value in variables.items():
        if not isinstance(name, str):
            raise TemplateError(f"{where}: variable names must be strings")
        _validate_value(name, value)


def _scalar_to_text(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TemplateError("non-finite number is not supported")
        return str(value)
    raise TemplateError(f"unsupported scalar type {type(value).__name__}")


def _is_undefined(value):
    """Null / empty list / all-null list / empty map / all-null map are undefined."""
    if value is None:
        return True
    if isinstance(value, list):
        return all(item is None for item in value)
    if isinstance(value, dict):
        return all(item is None for item in value.values())
    return False


# ---------------------------------------------------------------------------
# Template parsing
# ---------------------------------------------------------------------------
def _parse_varspec(text):
    if not text:
        raise TemplateError("empty variable specification in expression")

    explode = False
    prefix = None

    if text.endswith("*"):
        explode = True
        text = text[:-1]
        if not text:
            raise TemplateError("explode modifier requires a variable name")
        if ":" in text:
            raise TemplateError(
                "a varspec may use either a prefix or an explode modifier, not both"
            )
    elif ":" in text:
        parts = text.split(":")
        if len(parts) != 2:
            raise TemplateError(f"malformed varspec {text!r}")
        name, raw_prefix = parts
        if not _PREFIX_RE.match(raw_prefix) or int(raw_prefix) > MAX_PREFIX:
            raise TemplateError(f"invalid prefix length {raw_prefix!r}")
        prefix = int(raw_prefix)
        text = name

    if not text:
        raise TemplateError("empty variable name in expression")
    if not _VARNAME_RE.match(text):
        raise TemplateError(f"invalid variable name {text!r}")
    return {"name": text, "prefix": prefix, "explode": explode}


def _parse_expression(inner):
    if inner == "":
        raise TemplateError("empty expression")
    first = inner[0]
    if first in _RESERVED_OPERATORS:
        raise TemplateError(f"reserved operator {first!r} is not supported")
    if first in _OPERATORS:
        operator = first
        rest = inner[1:]
    else:
        operator = ""
        rest = inner

    if not rest:
        raise TemplateError(f"expression {inner!r} has no variable names")

    specs = []
    for raw in rest.split(","):
        if not raw:
            raise TemplateError(f"expression {inner!r} contains an empty varspec")
        specs.append(_parse_varspec(raw))
    return {"kind": "expression", "operator": operator, "varspecs": specs}


def _parse_template(template):
    if not isinstance(template, str):
        raise TemplateError("template must be a string")
    parts = []
    index = 0
    length = len(template)
    while index < length:
        ch = template[index]
        if ch == "{":
            end = template.find("}", index + 1)
            if end == -1:
                raise TemplateError(f"unclosed expression at position {index}")
            inner = template[index + 1:end]
            if "{" in inner:
                raise TemplateError(
                    f"nested '{{' inside expression starting at position {index}"
                )
            parts.append(_parse_expression(inner))
            index = end + 1
        elif ch == "}":
            raise TemplateError(f"unmatched '}}' at position {index}")
        else:
            end = index
            while end < length and template[end] not in "{}":
                end += 1
            parts.append({"kind": "literal", "value": template[index:end]})
            index = end
    return parts


def _expression_level(operator, varspecs):
    if any(spec["prefix"] is not None or spec["explode"] for spec in varspecs):
        return 4
    if len(varspecs) > 1:
        return 3
    if operator in (".", "/", ";", "?", "&"):
        return 3
    if operator in ("+", "#"):
        return 2
    return 1


# ---------------------------------------------------------------------------
# Expansion
# ---------------------------------------------------------------------------
def _expand_scalar(name, value, spec, named, ifemp, allow_reserved):
    text = _scalar_to_text(value)
    if spec["prefix"] is not None:
        text = text[:spec["prefix"]]
    encoded = _pct_encode(text, allow_reserved)
    if named:
        if encoded == "":
            return [name + ifemp]
        return [f"{name}={encoded}"]
    return [encoded]


def _expand_list(name, value, spec, named, ifemp, allow_reserved):
    if spec["prefix"] is not None:
        raise TemplateError(
            f"prefix modifier is not allowed for list variable {name!r}"
        )
    items = [item for item in value if item is not None]
    encoded_items = [
        _pct_encode(_scalar_to_text(item), allow_reserved) for item in items
    ]
    if spec["explode"]:
        if named:
            return [name + (ifemp if item == "" else "=" + item) for item in encoded_items]
        return encoded_items
    combined = ",".join(encoded_items)
    if named:
        if combined == "":
            return [name + ifemp]
        return [f"{name}={combined}"]
    return [combined]


def _expand_map(name, value, spec, named, ifemp, allow_reserved):
    if spec["prefix"] is not None:
        raise TemplateError(
            f"prefix modifier is not allowed for object variable {name!r}"
        )
    pairs = [(key, item) for key, item in value.items() if item is not None]
    if spec["explode"]:
        pieces = []
        for key, item in pairs:
            encoded_key = _pct_encode(key, allow_reserved)
            encoded_value = _pct_encode(_scalar_to_text(item), allow_reserved)
            if named:
                suffix = ifemp if encoded_value == "" else "=" + encoded_value
                pieces.append(encoded_key + suffix)
            else:
                pieces.append(f"{encoded_key}={encoded_value}")
        return pieces
    flat = []
    for key, item in pairs:
        flat.append(_pct_encode(key, allow_reserved))
        flat.append(_pct_encode(_scalar_to_text(item), allow_reserved))
    combined = ",".join(flat)
    if named:
        if combined == "":
            return [name + ifemp]
        return [f"{name}={combined}"]
    return [combined]


def _lookup(variables, name):
    """Resolve a varspec name against the bindings.

    RFC 6570 allows ``pct-encoded`` characters inside a ``varname``; such a
    name refers to the variable whose name contains the decoded character.
    """
    if name in variables:
        return True, variables[name]
    if "%" in name:
        decoded = unquote(name)
        if decoded in variables:
            return True, variables[decoded]
    return False, None


def _expand_expression(expr, variables):
    operator = expr["operator"]
    first, sep, named, ifemp, allow_reserved = _OPERATORS[operator]
    pieces = []
    for spec in expr["varspecs"]:
        name = spec["name"]
        present, value = _lookup(variables, name)
        if not present:
            continue
        if _is_undefined(value):
            continue
        if isinstance(value, list):
            pieces.extend(
                _expand_list(name, value, spec, named, ifemp, allow_reserved)
            )
        elif isinstance(value, dict):
            pieces.extend(
                _expand_map(name, value, spec, named, ifemp, allow_reserved)
            )
        else:
            pieces.extend(
                _expand_scalar(name, value, spec, named, ifemp, allow_reserved)
            )
    if not pieces:
        return ""
    return first + sep.join(pieces)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
class UriTemplate:
    """A parsed RFC 6570 URI template (Level 1-4)."""

    def __init__(self, template):
        self.template = template
        self._parts = _parse_template(template)
        self.expressions = []
        self.variables = []
        self.level = 1
        seen = set()
        for part in self._parts:
            if part["kind"] != "expression":
                continue
            self.expressions.append(part)
            self.level = max(
                self.level, _expression_level(part["operator"], part["varspecs"])
            )
            for spec in part["varspecs"]:
                if spec["name"] not in seen:
                    seen.add(spec["name"])
                    self.variables.append(spec["name"])

    def inspect(self):
        return {
            "level": self.level,
            "variables": list(self.variables),
            "expressions": [
                {
                    "operator": expr["operator"],
                    "varspecs": [dict(spec) for spec in expr["varspecs"]],
                }
                for expr in self.expressions
            ],
        }

    def expand(self, variables=None):
        if variables is None:
            variables = {}
        _validate_variables(variables, "variables")
        out = []
        for part in self._parts:
            if part["kind"] == "literal":
                out.append(_pct_encode(part["value"], allow_reserved=True))
            else:
                out.append(_expand_expression(part, variables))
        return "".join(out)


def expand(template, variables=None):
    """Parse *template* and expand it with *variables*."""
    return UriTemplate(template).expand(variables)


def _merge(base, override):
    merged = dict(base)
    merged.update(override)
    return merged


def evaluate_case(case, default_name="case"):
    """Evaluate a JSON case object, returning the documented report dict."""
    if isinstance(case, dict) and isinstance(case.get("name"), str):
        name = case["name"]
    else:
        name = default_name
    try:
        if not isinstance(case, dict):
            raise TemplateError("case must be a JSON object")

        base_vars = case.get("variables", {})
        _validate_variables(base_vars, "case variables")

        operations = case.get("operations", [])
        if not isinstance(operations, list):
            raise TemplateError("operations must be a list")

        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise TemplateError("operation must be an object")
            kind = op.get("op")

            if kind == "expand":
                tmpl = UriTemplate(op.get("template"))
                merged = dict(base_vars)
                if "variables" in op:
                    op_vars = op["variables"]
                    _validate_variables(op_vars, "operation variables")
                    merged = _merge(merged, op_vars)
                results.append({
                    "op": "expand",
                    "uri": tmpl.expand(merged),
                    "level": tmpl.level,
                    "variables": list(tmpl.variables),
                })

            elif kind == "inspect":
                tmpl = UriTemplate(op.get("template"))
                info = tmpl.inspect()
                results.append({"op": "inspect", **info})

            elif kind == "expand_batch":
                tmpl = UriTemplate(op.get("template"))
                items = op.get("items")
                if not isinstance(items, list):
                    raise TemplateError("items must be a list")
                uris = []
                for item in items:
                    if not isinstance(item, dict):
                        raise TemplateError("batch item must be an object")
                    _validate_variables(item, "batch item")
                    uris.append(tmpl.expand(_merge(base_vars, item)))
                results.append({
                    "op": "expand_batch",
                    "uris": uris,
                    "level": tmpl.level,
                    "variables": list(tmpl.variables),
                })

            else:
                raise TemplateError(f"unsupported op: {kind!r}")

        return {"name": name, "valid": True, "error": None, "results": results}

    except TemplateError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}
