"""Render placeholders and flat message choices."""
import re
from decimal import Decimal


class MessageError(ValueError):
    pass


SIMPLE = re.compile(r"\{\s*(\w+)\s*\}")
CHOICE = re.compile(r"\{\s*(\w+)\s*,\s*(plural|select)\s*,")
OPTION = re.compile(r"\s*(\w+)\s*\{([^{}]*)\}")
LOCALES = ("en", "zh", "ru", "ar", "pl", "fr")


def lookup(args, key):
    if isinstance(args, dict):
        if key in args:
            return args[key]
    elif key.isascii() and key.isdigit():
        if len(key) < 9 and int(key) < len(args):
            return args[int(key)]
    raise MessageError("MISSING_ARGUMENT")


def scalar(value):
    if isinstance(value, str):
        return value
    if type(value) in (int, Decimal):
        return str(value)
    if value is None:
        return "null"
    if type(value) is bool:
        return "true" if value else "false"
    raise MessageError("INVALID_ARGUMENT")


def flat_options(pattern, start):
    options = {}
    position = start
    while position < len(pattern):
        if pattern[position].isspace():
            position += 1
            continue
        if pattern[position] == "}":
            if "other" not in options:
                raise MessageError("MISSING_OTHER")
            return options, position + 1
        match = OPTION.match(pattern, position)
        if not match:
            raise MessageError("SYNTAX_ERROR")
        key, body = match.groups()
        options[key] = body
        position = match.end()
    raise MessageError("UNCLOSED_BRACE")


def choose(kind, value, options):
    if kind == "select":
        if not isinstance(value, str):
            raise MessageError("INVALID_ARGUMENT")
        return options.get(value, options["other"])
    if type(value) not in (int, Decimal):
        raise MessageError("INVALID_ARGUMENT")
    key = "one" if value == 1 else "other"
    return options.get(key, options["other"]).replace("#", str(value))


def render(pattern, args):
    output = []
    position = 0
    while position < len(pattern):
        char = pattern[position]
        if char == "}":
            raise MessageError("SYNTAX_ERROR")
        if char != "{":
            output.append(char)
            position += 1
            continue
        simple = SIMPLE.match(pattern, position)
        if simple:
            output.append(scalar(lookup(args, simple[1])))
            position = simple.end()
            continue
        choice = CHOICE.match(pattern, position)
        if not choice:
            if "}" in pattern[position:]:
                raise MessageError("SYNTAX_ERROR")
            raise MessageError("UNCLOSED_BRACE")
        key, kind = choice.groups()
        options, position = flat_options(pattern, choice.end())
        value = lookup(args, key)
        output.append(choose(kind, value, options))
    return "".join(output)


def evaluate(case, locale):
    locale = case.get("locale", locale).lower()
    if locale not in LOCALES:
        raise MessageError("UNSUPPORTED_LOCALE")
    return render(case["pattern"], case["args"])
