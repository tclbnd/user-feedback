"""Replay simple content strings from a resource fixture."""

import argparse
import json
import re
from pathlib import Path

ASSIGNMENT = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*) *= *(.*)$")
VARIABLE = re.compile(r"\{ *\$([A-Za-z][A-Za-z0-9_-]*) *\}")


def read_messages(resource):
    messages = {}
    for line in resource.splitlines():
        candidate = ASSIGNMENT.fullmatch(line)
        if candidate and candidate[2]:
            messages[candidate[1]] = candidate[2].rstrip()
    return messages


def message_value(messages, target, variables):
    pattern = messages.get(target)
    if pattern is None:
        return "{" + target + "}", [{"code": "MISSING_REFERENCE", "target": target}]

    errors = []

    def variable(match):
        name = match[1]
        if name not in variables:
            target = "$" + name
            errors.append({"code": "MISSING_VARIABLE", "target": target})
            return "{" + target + "}"
        return str(variables[name])

    return VARIABLE.sub(variable, pattern), errors


def format_queries(messages, queries):
    results = []
    for query in queries:
        target = query["id"]
        variables = query.get("vars", {})
        if not isinstance(target, str) or not isinstance(variables, dict):
            raise ValueError("invalid query")
        value, errors = message_value(messages, target, variables)
        results.append({"id": target, "value": value, "errors": errors})
    return results


def replay(fixture):
    if not isinstance(fixture, dict):
        raise ValueError("invalid document")
    source = fixture.get("resource")
    queries = fixture.get("queries")
    if not isinstance(source, str) or not isinstance(queries, list):
        raise ValueError("resource and queries required")
    messages = read_messages(source)
    return {"diagnostics": [], "results": format_queries(messages, queries)}


def load_fixture(path):
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def cli_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main():
    args = cli_args()
    try:
        report = replay(load_fixture(args.fixture))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print(json.dumps({"error": {"code": "BAD_FIXTURE"}}))
        return 1
    print(json.dumps(report, ensure_ascii=True))
    return 0
