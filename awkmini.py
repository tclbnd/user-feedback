"""Run record filters used by the report worker."""

import json
import re
from collections import deque

TOKEN = re.compile(
    r'[ \t]+|\#[^\n]*|"(?:\\.|[^"\\\n])*"|/(?:\\.|[^/\\\n])*/'
    r'|\$(?:[0-9]+|NF)\b|[A-Za-z_][A-Za-z_0-9]*|[0-9]+|[{},=;\n]'
)


def tokenize(program):
    offset = 0
    while offset < len(program):
        match = TOKEN.match(program, offset)
        if not match:
            raise ValueError("unknown token")
        token = match[0]
        offset = match.end()
        if token[0] not in " \t#":
            yield ";" if token == "\n" else token


def parse(program):
    tokens = deque(tokenize(program))
    while tokens:
        first = tokens.popleft()
        if first == ";":
            continue
        if first == "{":
            phase, patterns = "row", ()
            tokens.appendleft(first)
        elif first in {"BEGIN", "END"}:
            phase, patterns = first, ()
        elif first.startswith("/"):
            phase, patterns = "row", (compile_ere(first[1:-1]),)
            if tokens and tokens[0] == ",":
                tokens.popleft()
                end = tokens.popleft()
                if not end.startswith("/"):
                    raise ValueError("expected range end")
                patterns += (compile_ere(end[1:-1]),)
            if not tokens or tokens[0] == ";":
                yield phase, patterns, [("print", [])]
                continue
        else:
            raise ValueError("expected rule")
        if tokens.popleft() != "{":
            raise ValueError("expected action")
        actions, statement = [], []
        while True:
            token = tokens.popleft()
            if token in {";", "}"}:
                if statement:
                    actions.append((statement[0], statement[1:]))
                    statement = []
                if token == "}":
                    break
            else:
                statement.append(token)
        yield phase, patterns, actions


def compile_ere(source):
    return re.compile(source)


def records(text, rs):
    rows = text.split(rs or "\n\n")
    if rows[-1] == "":
        rows.pop()
    return rows


class Report:
    def __init__(self):
        self.options = {"FS": " ", "RS": "\n", "OFS": " ", "ORS": "\n"}
        self.nr = self.fnr = 0
        self.raw, self.fields = "", []
        self.output = []

    def load(self, raw):
        self.raw = raw
        fs = self.options["FS"]
        if fs == " ":
            self.fields = raw.split(" ")
        elif raw:
            self.fields = re.split(fs, raw)
        else:
            self.fields = []

    def field_number(self, token):
        return len(self.fields) if token == "$NF" else int(token[1:])

    def read(self, token):
        if token.startswith('"'):
            return json.loads(token)
        if token.startswith("$"):
            number = self.field_number(token)
            if not number:
                return self.raw
            return self.fields[number - 1] if number <= len(self.fields) else ""
        counters = {"NR": self.nr, "FNR": self.fnr, "NF": len(self.fields)}
        if token in counters:
            return str(counters[token])
        if token in self.options:
            return self.options[token]
        if token.isascii() and token.isdigit():
            return str(int(token))
        raise ValueError("unknown value")

    def act(self, actions):
        for target, args in actions:
            if target == "print":
                if args and (len(args) % 2 == 0 or args[1::2] != [","] * (len(args) // 2)):
                    raise ValueError("expected print arguments")
                values = [self.read(arg) for arg in args[::2]] if args else [self.raw]
                self.output.append(self.options["OFS"].join(values) + self.options["ORS"])
                continue
            if len(args) != 2 or args[0] != "=":
                raise ValueError("expected assignment")
            value = self.read(args[1])
            if target in self.options:
                self.options[target] = value
            elif target.startswith("$"):
                number = self.field_number(target)
                if number == 0:
                    self.raw = value
                else:
                    self.fields.extend([""] * max(0, number - len(self.fields)))
                    self.fields[number - 1] = value
                    self.raw = " ".join(self.fields)
            else:
                raise ValueError("unknown assignment target")


def render(program, inputs):
    rules = list(parse(program))
    report = Report()
    for phase, _, actions in rules:
        if phase == "BEGIN" and inputs:
            report.act(actions)
    for source in inputs:
        for row in records(source, report.options["RS"]):
            report.nr += 1
            report.fnr = report.nr
            report.load(row)
            for phase, patterns, actions in rules:
                if phase == "row" and (not patterns or all(rx.search(row) for rx in patterns)):
                    report.act(actions)
    for phase, _, actions in rules:
        if phase == "END":
            report.act(actions)
    return "".join(report.output)
