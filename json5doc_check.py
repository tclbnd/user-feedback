"""Preview configuration documents from the command line."""

import argparse
import json
import re
from pathlib import Path


_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')
_MEMBER = re.compile(_STRING.pattern + r"|([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)")


def strip_line_comments(source):
    pieces = []
    start = 0
    cursor = 0
    while cursor < len(source):
        if source[cursor] == '"':
            literal = _STRING.match(source, cursor)
            if literal is not None:
                cursor = literal.end()
                continue
        if source.startswith("//", cursor):
            pieces.append(source[start:cursor])
            newline = source.find("\n", cursor)
            cursor = len(source) if newline == -1 else newline
            start = cursor
        else:
            cursor += 1
    pieces.append(source[start:])
    return "".join(pieces)


def standard_json(source):
    source = strip_line_comments(source)

    def quote_name(match):
        prefix, name, suffix = match.groups()
        return match[0] if name is None else f'{prefix}"{name}"{suffix}'

    return _MEMBER.sub(quote_name, source)


def stats(root):
    keys = 0
    values = 0
    pending = [root]
    while pending:
        node = pending.pop()
        values += 1
        if isinstance(node, dict):
            keys += len(node)
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return {"keys": keys, "values": values}


def error(code, line=1, column=1):
    return {"error": {"code": code, "line": line, "column": column}}


def inspect_text(source):
    try:
        value = json.loads(standard_json(source), parse_constant=reject_constant)
    except json.JSONDecodeError as exc:
        return error("EXPECTED_VALUE", exc.lineno, exc.colno)
    except (ValueError, RecursionError):
        return error("EXPECTED_VALUE")
    return {"value": value, "stats": stats(value), "warnings": []}


def reject_constant(value):
    raise ValueError(value)


def inspect_file(path):
    try:
        source = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        return error("BAD_FIXTURE")
    return inspect_text(source)


def main():
    parser = argparse.ArgumentParser(description="Preview a configuration document.")
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = inspect_file(args.fixture)
    try:
        output = json.dumps(result, ensure_ascii=True, allow_nan=False)
    except (ValueError, RecursionError):
        result = error("EXPECTED_VALUE")
        output = json.dumps(result)
    print(output)
    return int("error" in result)


if __name__ == "__main__":
    raise SystemExit(main())
