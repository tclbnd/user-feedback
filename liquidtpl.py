"""Render placeholders in a storefront preview."""
import re


class LiquidError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


PLACEHOLDER = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
FILTERS = {
    "upcase": str.upper,
    "downcase": str.lower,
    "strip": str.strip,
    "lstrip": str.lstrip,
    "rstrip": str.rstrip,
}


def resolve(expression, context):
    if not NAME.fullmatch(expression):
        raise LiquidError("SYNTAX_ERROR")
    value = context
    for key in expression.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def as_text(value):
    if value is None:
        return ""
    if type(value) is bool:
        return "true" if value else "false"
    return str(value)


def literal_or_path(text, context):
    if text in ("nil", "null"):
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if len(text) >= 2 and text[0] in "\"'" and text[-1] == text[0]:
        return text[1:-1]
    return resolve(text, context)


def argument_list(text, context):
    if not text.strip():
        raise LiquidError("SYNTAX_ERROR")
    return [literal_or_path(part.strip(), context) for part in text.split(",")]


def apply_filter(name, value, args):
    if name in FILTERS:
        if args:
            raise LiquidError("SYNTAX_ERROR")
        return FILTERS[name](as_text(value))
    if name == "replace":
        if len(args) != 2:
            raise LiquidError("SYNTAX_ERROR")
        old, new = map(as_text, args)
        return as_text(value).replace(old, new)
    if name == "size":
        return len(value) if isinstance(value, (str, list, dict)) else 0
    raise LiquidError("UNKNOWN_FILTER")


def interpolate(match, context):
    expression, *filters = map(str.strip, match[1].split("|"))
    value = literal_or_path(expression, context)
    for clause in filters:
        name, separator, rest = clause.partition(":")
        args = argument_list(rest, context) if separator else []
        value = apply_filter(name.strip(), value, args)
    return as_text(value)


def render(template, context, max_iterations=50):
    if "{%" in template:
        raise LiquidError("UNKNOWN_TAG")
    return PLACEHOLDER.sub(lambda match: interpolate(match, context), template)
