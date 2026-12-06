"""Render a small template preview from a JSON file."""

import argparse
import json
import re
from html import escape
from pathlib import Path

TAG = re.compile(r"\{\{\{\s*([^{}]+?)\s*\}\}\}|\{\{\s*([^{}]+?)\s*\}\}")
NAME = re.compile(r"[^\s{}]+")


class RenderError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def read_fixture(path):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError, RecursionError) as exc:
        raise RenderError("BAD_FIXTURE") from exc
    if not isinstance(payload, dict):
        raise RenderError("BAD_FIXTURE")
    if not isinstance(payload.get("template"), str) or "data" not in payload:
        raise RenderError("BAD_FIXTURE")
    return payload


def lookup(data, name):
    if name == ".":
        return data
    present = data
    for part in name.split("."):
        if not isinstance(present, dict) or part not in present:
            return None
        present = present[part]
    return present


def as_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def substitute(match, data):
    triple, ordinary = match.groups()
    if triple is not None:
        name = triple.strip()
        escaped = False
    else:
        name = ordinary.strip()
        if name.startswith("!"):
            return ""
        escaped = not name.startswith("&")
        if not escaped:
            name = name[1:].strip()
    if not NAME.fullmatch(name) or name[0] in "#^/>=":
        return match[0]
    content = as_text(lookup(data, name))
    if escaped:
        return escape(content, quote=True)
    return content


def render_fixture(payload):
    template, data = payload["template"], payload["data"]
    output = []
    start = 0
    for match in TAG.finditer(template):
        output.append(template[start:match.start()])
        output.append(substitute(match, data))
        start = match.end()
    output.append(template[start:])
    return "".join(output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true", help="emit a JSON report")
    args = parser.parse_args(argv)
    try:
        fixture = read_fixture(args.fixture)
        report = {"output": render_fixture(fixture)}
    except RenderError as exc:
        print(json.dumps({"error": exc.code}))
        return 1
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
