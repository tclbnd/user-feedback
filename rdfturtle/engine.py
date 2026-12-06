"""Convert the compact catalog statements used by the preview."""
import re

PREFIX = re.compile(r"@prefix\s+([A-Za-z]*)\s*:\s*<([^>]*)>\s*\.\s*$")
ATOM = r'<[^>]*>|"[^"\n]*"|[A-Za-z]*:[A-Za-z0-9_-]+'
TRIPLE = re.compile(rf"({ATOM})\s+(a|{ATOM})\s+({ATOM})\s*\.\s*$")
RDF_TYPE = "<http://www.w3.org/1999/02/22-rdf-syntax-ns#type>"


class StatementError(ValueError):
    def __init__(self, code, column):
        super().__init__(code)
        self.code = code
        self.column = column


def without_comment(text):
    quoted = False
    in_iri = False
    escaped = False
    for i, character in enumerate(text):
        if escaped:
            escaped = False
        elif quoted:
            if character == '"':
                quoted = False
            elif character == "\\":
                escaped = True
        elif in_iri:
            in_iri = character != ">"
        elif character == '"':
            quoted = True
        elif character == "<":
            in_iri = True
        elif character == "#":
            return text[:i]
    return text


def split_rows(source):
    for number, row in enumerate(source.splitlines(), 1):
        content = without_comment(row)
        text = content.lstrip()
        if text:
            yield number, len(content) - len(text), text


class Preview:
    def __init__(self):
        self.prefixes = {}
        self.triples = []

    def atom(self, word, column):
        if word.startswith("<"):
            return word
        if word == "a":
            return RDF_TYPE
        if word.startswith('"'):
            return word
        prefix, local = word.split(":", 1)
        if prefix not in self.prefixes:
            raise StatementError("UNDEFINED_PREFIX", column)
        return f"<{self.prefixes[prefix]}{local}>"

    def statement(self, text, offset):
        declaration = PREFIX.fullmatch(text)
        if declaration:
            prefix, iri = declaration.groups()
            self.prefixes[prefix] = iri
            return
        triple = TRIPLE.fullmatch(text)
        if not triple:
            raise StatementError("SYNTAX_ERROR", offset + 1)
        for group in (1, 2):
            if triple.group(group).startswith('"'):
                raise StatementError("SYNTAX_ERROR", offset + triple.start(group) + 1)
        subject = self.atom(triple.group(1), offset + triple.start(1) + 1)
        predicate = self.atom(triple.group(2), offset + triple.start(2) + 1)
        obj = self.atom(triple.group(3), offset + triple.start(3) + 1)
        self.triples.append(f"{subject} {predicate} {obj} .")

    def read(self, source):
        for number, offset, text in split_rows(source):
            try:
                self.statement(text, offset)
            except StatementError as exc:
                return [], [{"code": exc.code, "line": number, "column": exc.column}]
        return sorted(set(self.triples)), []


def parse(source, base=None):
    return Preview().read(source)
