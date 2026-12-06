"""Mustache 1.4.2 core rendering engine for notification previews.

A single JSON fixture supplies the template, data and partials.  The
implementation only relies on the Python standard library and implements
the core modules of the Mustache Specification v1.4.2:

* variables, ``{{{triple}}}`` / ``{{&ampersand}}`` unescaped interpolation
* ``#`` sections, ``^`` inverted sections with JSON-style falsiness
* ``!`` comments, ``>`` partials (with standalone indentation)
* ``=`` set-delimiter tags, dotted names and the implicit iterator ``.``
* standalone-tag whitespace rules and preserved line endings

Malformed templates raise :class:`RenderError` carrying one of the error
codes documented in README.md so the command line can report a precise
diagnostic instead of leaving raw tags behind.
"""

import argparse
import json
import sys
from pathlib import Path

# Node kinds
TEXT = "text"
VARIABLE = "variable"
SECTION = "section"
INVERTED = "inverted"
PARTIAL = "partial"

DEFAULT_OTAG = "{{"
DEFAULT_CTAG = "}}"
DEFAULT_MAX_DEPTH = 32

# Escape table required by the Mustache spec for HTML-escaped interpolation.
_ESCAPE_MAP = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#x27;",
}


class RenderError(Exception):
    """A fixture or template problem identified by a stable error code."""

    def __init__(self, code, detail=None):
        message = code if detail is None else f"{code}: {detail}"
        super().__init__(message)
        self.code = code
        self.detail = detail


# ---------------------------------------------------------------------------
# Name validation
# ---------------------------------------------------------------------------

def _only_whitespace(text):
    return all(ch.isspace() for ch in text)


def _valid_key(key):
    # Mustache 1.4.2 key: one or more non-whitespace characters other than
    # the optional-lookup sigil and the set-delimiter marker.
    return bool(key) and all(not ch.isspace() and ch not in "~=" for ch in key)


def _valid_dotted_name(name):
    if not name or name != name.strip():
        return False
    if name == ".":
        return True
    return all(part != "" and _valid_key(part) for part in name.split("."))


def _require_name(rest, raw):
    if not _valid_dotted_name(rest):
        raise RenderError("BAD_TAG", f"tag {raw!r} contains an invalid name")
    return rest


# ---------------------------------------------------------------------------
# Parsing: template text -> node tree
# ---------------------------------------------------------------------------

def parse(template, partials=None):
    """Parse *template* into a list of renderable nodes.

    When *partials* is given, every partial is parsed as well so that
    diagnostics are deterministic even for branches the data does not select.
    """
    nodes = _Parser(template).parse()
    if partials:
        for source in partials.values():
            if isinstance(source, str):
                _Parser(source).parse()
    return nodes


class _Parser:
    """Single-pass scanner honoring delimiter changes and standalone tags."""

    def __init__(self, template):
        self.template = template
        self.length = len(template)
        self.otag = DEFAULT_OTAG
        self.ctag = DEFAULT_CTAG
        # Each frame is (kind, name, nodes); the first frame is the root.
        self.stack = [(None, None, [])]

    # -- node helpers ------------------------------------------------------

    def _nodes(self):
        return self.stack[-1][2]

    def _append(self, node):
        self._nodes().append(node)

    def _append_text(self, text):
        if not text:
            return
        nodes = self._nodes()
        if nodes and nodes[-1][0] == TEXT:
            nodes[-1] = (TEXT, nodes[-1][1] + text)
        else:
            nodes.append((TEXT, text))

    # -- main loop ---------------------------------------------------------

    def parse(self):
        template = self.template
        pos = 0
        while pos < self.length:
            otag_pos = template.find(self.otag, pos)
            if otag_pos < 0:
                self._append_text(template[pos:])
                break

            # Triple mustache only has special meaning for the default
            # delimiters (the 1.4.2 grammar hard-codes literal {{{ / }}}).
            triple = (
                self.otag == DEFAULT_OTAG
                and self.ctag == DEFAULT_CTAG
                and template.startswith("{{{", otag_pos)
            )
            if triple:
                close_pos = template.find("}}}", otag_pos + 3)
                if close_pos < 0:
                    raise RenderError(
                        "UNCLOSED_TAG",
                        "triple-mustache tag opened at offset %d is never "
                        "closed" % otag_pos,
                    )
                inner = template[otag_pos + 3:close_pos]
                tag_end = close_pos + 3
                name = inner.strip()
                if not _valid_dotted_name(name):
                    raise RenderError(
                        "BAD_TAG",
                        "triple-mustache tag %r contains an invalid name"
                        % inner,
                    )
                self._append_text(template[pos:otag_pos])
                self._append((VARIABLE, name, False))
                pos = tag_end
                continue

            close_pos = template.find(self.ctag, otag_pos + len(self.otag))
            if close_pos < 0:
                raise RenderError(
                    "UNCLOSED_TAG",
                    "tag opened at offset %d has no closing %r"
                    % (otag_pos, self.ctag),
                )
            inner = template[otag_pos + len(self.otag):close_pos]
            tag_end = close_pos + len(self.ctag)
            kind, payload, indent = self._classify(inner, otag_pos, tag_end)
            pos = self._consume_tag(kind, payload, indent, pos, otag_pos, tag_end)

        if len(self.stack) > 1:
            kind, name, _ = self.stack[-1]
            label = "inverted" if kind == INVERTED else "section"
            raise RenderError(
                "UNCLOSED_SECTION",
                "%s %r is never closed" % (label, name),
            )
        return self.stack[0][2]

    # -- tag classification ------------------------------------------------

    def _classify(self, inner, tag_start, tag_end):
        standalone, indent = self._standalone_info(tag_start, tag_end)
        stripped = inner.strip()
        if not stripped:
            raise RenderError("BAD_TAG", "empty tag at offset %d" % tag_start)

        sigil = stripped[0]
        rest = stripped[1:].strip()

        if sigil == "!":
            return "comment", None, indent if standalone else None
        if sigil == "=":
            if not stripped.endswith("=") or len(stripped) < 3:
                raise RenderError(
                    "BAD_DELIMITERS",
                    "set-delimiter tag %r must look like {{=A B=}}" % inner,
                )
            self._apply_delimiters(stripped[1:-1].strip(), inner)
            return "delimiter", None, indent if standalone else None
        if sigil in ("{", "}"):
            # {{=...=}} aside, brace tags use the triple form handled above.
            raise RenderError("BAD_TAG", "invalid brace sigil in tag %r" % inner)
        if sigil == "#":
            return SECTION, _require_name(rest, inner), indent if standalone else None
        if sigil == "^":
            return INVERTED, _require_name(rest, inner), indent if standalone else None
        if sigil == "/":
            return "close", _require_name(rest, inner), indent if standalone else None
        if sigil == ">":
            return PARTIAL, _require_name(rest, inner), indent if standalone else None
        if sigil == "&":
            return VARIABLE, (_require_name(rest, inner), False), None
        if sigil == "~":
            # Optional-lookup sigil from the 1.4.2 core: missing keys -> "".
            return VARIABLE, (_require_name(rest, inner), True), None
        if sigil in ("*", "<", "$"):
            raise RenderError(
                "BAD_TAG",
                "unsupported optional feature sigil %r in tag %r"
                % (sigil, inner),
            )
        if not _valid_dotted_name(stripped):
            raise RenderError(
                "BAD_TAG", "variable tag %r contains an invalid name" % inner
            )
        return VARIABLE, (stripped, True), None

    def _apply_delimiters(self, body, raw):
        parts = body.split()
        if len(parts) != 2 or not all(parts) or "=" in body:
            raise RenderError(
                "BAD_DELIMITERS",
                "set-delimiter tag %r needs exactly two non-empty tokens "
                "without '='" % raw,
            )
        otag, ctag = parts
        if any(ch.isspace() for ch in otag + ctag):
            raise RenderError(
                "BAD_DELIMITERS",
                "delimiters in %r may not contain whitespace" % raw,
            )
        self.otag, self.ctag = otag, ctag

    # -- tag consumption and standalone handling ---------------------------

    def _consume_tag(self, kind, payload, indent, pos, tag_start, tag_end):
        # Keep all literal text up to the tag; standalone handling only peels
        # the indentation off that text and swallows the following line end.
        self._append_text(self.template[pos:tag_start])
        if indent is not None:
            self._trim_trailing_text(indent)
            new_end = self._consume_line_ending(tag_end)
        else:
            new_end = tag_end

        if kind in ("comment", "delimiter"):
            return new_end
        if kind == VARIABLE:
            name, escaped = payload
            self._append((VARIABLE, name, escaped))
            return new_end
        if kind == PARTIAL:
            self._append((PARTIAL, payload, indent if indent is not None else ""))
            return new_end
        if kind in (SECTION, INVERTED):
            self.stack.append((kind, payload, []))
            return new_end
        if kind == "close":
            if len(self.stack) == 1:
                raise RenderError(
                    "SECTION_MISMATCH",
                    "closing tag %r has no matching opening section" % payload,
                )
            open_kind, open_name, children = self.stack.pop()
            if open_name != payload:
                raise RenderError(
                    "SECTION_MISMATCH",
                    "section %r is closed by %r" % (open_name, payload),
                )
            self._append((open_kind, open_name, children))
            return new_end
        raise RenderError("BAD_TAG", "internal parser error")  # pragma: no cover

    def _consume_line_ending(self, index):
        template = self.template
        if index < self.length:
            if template[index] == "\r":
                if index + 1 < self.length and template[index + 1] == "\n":
                    return index + 2
                return index + 1
            if template[index] == "\n":
                return index + 1
        return index

    def _trim_trailing_text(self, indent):
        nodes = self._nodes()
        if not nodes or nodes[-1][0] != TEXT or not indent:
            return
        text = nodes[-1][1]
        if text.endswith(indent):
            if len(text) == len(indent):
                nodes.pop()
            else:
                nodes[-1] = (TEXT, text[: len(text) - len(indent)])

    def _standalone_info(self, tag_start, tag_end):
        """Return (standalone, indentation) for the tag at this range."""
        template = self.template
        line_start = tag_start
        while line_start > 0 and template[line_start - 1] not in "\r\n":
            line_start -= 1
        prefix = template[line_start:tag_start]
        if not _only_whitespace(prefix):
            return False, ""
        index = tag_end
        while index < self.length and template[index] not in "\r\n":
            if not template[index].isspace():
                return False, ""
            index += 1
        return True, prefix


# ---------------------------------------------------------------------------
# Context lookup and value semantics
# ---------------------------------------------------------------------------

def lookup(stack, name):
    """Resolve *name* against the context stack following dotted-name rules."""
    if name == ".":
        return stack[-1], True
    parts = name.split(".")
    for context in reversed(stack):
        current = context
        found = True
        for part in parts:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                found = False
                break
        if found:
            return current, True
    return None, False


def is_falsy(value):
    """JSON-style falsiness; note that empty objects stay truthy."""
    if value is None or value is False or value == "" or value == 0:
        return True
    if isinstance(value, list) and not value:
        return True
    return False


def as_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def html_escape(text):
    return "".join(_ESCAPE_MAP.get(ch, ch) for ch in text)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

class _Renderer:
    def __init__(self, partials, max_depth):
        self.partials = partials or {}
        self.max_depth = max_depth
        self.partial_cache = {}
        self._partial_depth = 0

    def render_nodes(self, nodes, stack):
        out = []
        for node in nodes:
            kind = node[0]
            if kind == TEXT:
                out.append(node[1])
            elif kind == VARIABLE:
                _, name, escaped = node
                value, _ = lookup(stack, name)
                text = as_text(value)
                out.append(html_escape(text) if escaped else text)
            elif kind in (SECTION, INVERTED):
                out.append(self._render_section(node, stack))
            elif kind == PARTIAL:
                out.append(self._render_partial(node, stack))
        return "".join(out)

    def _render_section(self, node, stack):
        _, name, children = node
        value, present = lookup(stack, name)
        empty = (not present) or is_falsy(value)

        if node[0] == INVERTED:
            return self.render_nodes(children, stack) if empty else ""
        if empty:
            return ""
        if isinstance(value, list):
            out = []
            for item in value:
                # A null list item inherits the parent context per the spec.
                frame = stack if item is None else stack + [item]
                out.append(self.render_nodes(children, frame))
            return "".join(out)
        if isinstance(value, dict):
            return self.render_nodes(children, stack + [value])
        # Any other truthy scalar renders the block once in this context.
        return self.render_nodes(children, stack)

    def _render_partial(self, node, stack):
        _, name, indent = node
        source = self.partials.get(name)
        if source is None:
            return ""
        if self._partial_depth >= self.max_depth:
            raise RenderError(
                "PARTIAL_RECURSION",
                "partial %r exceeds max_partial_depth=%d"
                % (name, self.max_depth),
            )
        if name not in self.partial_cache:
            # Each partial parses with fresh default delimiters; delimiter
            # changes inside a partial never leak into the caller.
            self.partial_cache[name] = _Parser(source).parse()
        self._partial_depth += 1
        try:
            rendered = self.render_nodes(self.partial_cache[name], stack)
        finally:
            self._partial_depth -= 1
        if not indent:
            return rendered
        # Indent every line except the empty line after a trailing newline;
        # honor both LF and CRLF line endings.
        if rendered.endswith("\r\n"):
            body, newline = rendered[:-2], "\r\n"
        elif rendered.endswith("\n"):
            body, newline = rendered[:-1], "\n"
        else:
            body, newline = rendered, ""
        indented = indent + body.replace("\n", "\n" + indent)
        return indented + newline


def render(template, data, partials=None, max_partial_depth=DEFAULT_MAX_DEPTH):
    nodes = _Parser(template).parse()
    if partials:
        for source in partials.values():
            if isinstance(source, str):
                _Parser(source).parse()
    renderer = _Renderer(partials, max_partial_depth)
    return renderer.render_nodes(nodes, [data])


# ---------------------------------------------------------------------------
# Fixture loading and command line
# ---------------------------------------------------------------------------

def read_fixture(path):
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (ValueError, OSError, RecursionError) as exc:
        raise RenderError("BAD_FIXTURE", str(exc)) from exc
    return validate_fixture(payload)


def validate_fixture(payload):
    if not isinstance(payload, dict):
        raise RenderError("BAD_FIXTURE", "fixture root must be a JSON object")
    if not isinstance(payload.get("template"), str):
        raise RenderError("BAD_FIXTURE", "field 'template' must be a string")
    if "data" not in payload:
        raise RenderError("BAD_FIXTURE", "field 'data' is required")

    partials = payload.get("partials", {})
    if partials is None:
        partials = {}
    if not isinstance(partials, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in partials.items()
    ):
        raise RenderError(
            "BAD_FIXTURE", "field 'partials' must map strings to strings"
        )

    max_depth = payload.get("max_partial_depth", DEFAULT_MAX_DEPTH)
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 1:
        raise RenderError(
            "BAD_FIXTURE",
            "field 'max_partial_depth' must be a positive integer",
        )
    return {
        "template": payload["template"],
        "data": payload["data"],
        "partials": partials,
        "max_partial_depth": max_depth,
    }


def render_fixture(payload):
    return render(
        payload["template"],
        payload["data"],
        payload.get("partials"),
        payload.get("max_partial_depth", DEFAULT_MAX_DEPTH),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Render a Mustache 1.4.2 preview from a JSON fixture."
    )
    parser.add_argument("fixture", type=Path, help="JSON fixture path")
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit a single JSON report (the default output format)",
    )
    args = parser.parse_args(argv)
    try:
        fixture = read_fixture(args.fixture)
        report = {"output": render_fixture(fixture)}
    except RenderError as exc:
        print(json.dumps({"error": exc.code}, ensure_ascii=False))
        print(f"mustachex: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
