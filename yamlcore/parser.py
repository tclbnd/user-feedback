"""Indentation-aware YAML 1.2 Core parser (zero third-party dependencies).

The parser is a line/indentation driven block parser with a character level
flow-collection parser.  It produces a small AST per document and a separate
materialisation pass resolves anchors/aliases and merge keys while enforcing
cycle and expansion-bomb limits.
"""
import sys

from .scalars import (
    YamlSchemaError,
    YamlParseError,
    resolve_plain,
    decode_single_quoted,
    decode_double_quoted,
)

# Deeply nested (but still budgeted) documents should not crash on the
# interpreter's default recursion limit.
sys.setrecursionlimit(max(sys.getrecursionlimit(), 10000))


# ---------------------------------------------------------------------------
# AST nodes
# ---------------------------------------------------------------------------

class Node:
    __slots__ = ("anchor",)

    def __init__(self, anchor=None):
        self.anchor = anchor


class ScalarNode(Node):
    __slots__ = ("value", "raw")

    def __init__(self, value, raw=None, anchor=None):
        super().__init__(anchor)
        self.value = value
        self.raw = raw


class AliasNode(Node):
    __slots__ = ("name",)

    def __init__(self, name):
        super().__init__(None)
        self.name = name


class SeqNode(Node):
    __slots__ = ("items",)

    def __init__(self, items, anchor=None):
        super().__init__(anchor)
        self.items = items


class MapNode(Node):
    __slots__ = ("entries",)

    def __init__(self, entries, anchor=None):
        super().__init__(anchor)
        # entries: list of (key_node, value_node)
        self.entries = entries


class Document:
    __slots__ = ("root", "anchors")

    def __init__(self, root, anchors):
        self.root = root
        self.anchors = anchors


class FlowUnclosed(Exception):
    """Raised internally when a flow/quoted token needs more source lines."""


# ---------------------------------------------------------------------------
# Block scalar header + folding/chomping (verified against libyaml behaviour)
# ---------------------------------------------------------------------------

def parse_block_header(header_text):
    """Parse a ``|``/``>`` header and return ``(style, chomp, indent)``.

    ``chomp`` is one of ``"clip"`` (default), ``"-"`` (strip) or ``"+"``
    (keep).  ``indent`` is an explicit indicator ``1..9`` or ``None`` for
    auto-detection.  Indicator order (chomp vs indent) is arbitrary.
    """
    s = header_text.strip()
    if "#" in s:
        # Block scalar headers never contain quotes, so '#' starts a comment.
        s = s[:s.index("#")].strip()
    if not s:
        raise YamlParseError("SYNTAX_ERROR", "missing block scalar header ('|' or '>')")
    style = s[0]
    if style not in ("|", ">"):
        raise YamlParseError("SYNTAX_ERROR", f"invalid block scalar style indicator: {s!r}")
    chomp = "clip"
    indent = None
    for ch in s[1:]:
        if "1" <= ch <= "9":
            if indent is not None:
                raise YamlParseError("SYNTAX_ERROR", "duplicate indentation indicator in block scalar header")
            indent = int(ch)
        elif ch in "-+":
            if chomp != "clip":
                raise YamlParseError("SYNTAX_ERROR", "duplicate chomping indicator in block scalar header")
            chomp = ch
        else:
            raise YamlParseError("SYNTAX_ERROR", f"invalid block scalar header indicator {ch!r} in {s!r}")
    return style, chomp, indent


def _fold_lines(de, terminated):
    """Fold de-indented block content lines (``""`` marks a blank line).

    Rules (YAML 1.2 folded scalars):
      * a single break between two base-indented non-empty lines folds to a
        space;
      * a gap containing ``e`` blank lines between base-indented lines keeps
        ``e`` newline characters (the run of ``e+1`` breaks collapses by
        one);
      * breaks adjacent to a more-indented line (de-indented text starting
        with a space) are preserved verbatim;
      * trailing break runs are emitted in full so chomping can trim/keep.
    """
    n = len(de)
    if n == 0:
        return ""
    out = []
    i = 0
    while i < n and de[i] == "":
        out.append("\n")
        i += 1
    if i >= n:
        return "\n".join(de) + ("\n" if terminated else "")
    out.append(de[i])
    last_text = de[i]
    i += 1
    while i < n:
        if de[i] == "":
            e = 0
            while i < n and de[i] == "":
                e += 1
                i += 1
            if i >= n:
                # Trailing blank run: e empty lines after the last content
                # line contribute e separators plus the final terminator.
                out.append("\n" * (e + (1 if terminated else 0)))
                break
            cur = de[i]
            if last_text.startswith(" ") or cur.startswith(" "):
                out.append("\n" * (e + 1))
            else:
                out.append("\n" * e)
            out.append(cur)
            last_text = cur
            i += 1
        else:
            cur = de[i]
            if last_text.startswith(" ") or cur.startswith(" "):
                out.append("\n")
            else:
                out.append(" ")
            out.append(cur)
            last_text = cur
            i += 1
    else:
        if terminated and de[-1] != "":
            out.append("\n")
    return "".join(out)


def render_block_scalar(style, chomp, de_lines, terminated):
    """Apply folding (``>``) or literal (``|``) rules and chomping."""
    if style == "|":
        body = "\n".join(de_lines) + ("\n" if terminated else "")
    else:
        body = _fold_lines(de_lines, terminated)
    if chomp == "-":
        return body.rstrip("\n")
    if chomp == "+":
        return body
    # clip (default): exactly one trailing newline for non-empty content.
    if any(line != "" for line in de_lines):
        return body.rstrip("\n") + "\n"
    return ""


# ---------------------------------------------------------------------------
# Flow collection / inline token parser (character level)
# ---------------------------------------------------------------------------

_FLOW_NAME_STOP = " \t\r\n,[]{}:#"


def read_flow_name(text):
    """Read an anchor/alias name starting at ``text[0]`` (no leading marker)."""
    end = 0
    while end < len(text) and text[end] not in _FLOW_NAME_STOP:
        end += 1
    return text[:end], end


class FlowParser:
    """Parse one inline/flow node from a (possibly accumulated) string."""

    def __init__(self, text, anchors):
        self.t = text
        self.i = 0
        self.n = len(text)
        self.anchors = anchors

    def fail(self, message):
        raise YamlParseError("SYNTAX_ERROR", message)

    def skip_ws(self):
        while self.i < self.n:
            c = self.t[self.i]
            if c in " \t\r\n":
                self.i += 1
            elif c == "#":
                while self.i < self.n and self.t[self.i] != "\n":
                    self.i += 1
            else:
                break

    def parse(self):
        self.skip_ws()
        node = self.parse_node()
        self.skip_ws()
        if self.i != self.n:
            snippet = self.t[self.i:self.i + 20]
            self.fail(f"unexpected trailing content in inline value: {snippet!r}")
        return node

    def parse_node(self):
        self.skip_ws()
        if self.i >= self.n:
            self.fail("unexpected end of YAML value")
        c = self.t[self.i]
        if c == "[":
            return self.parse_seq()
        if c == "{":
            return self.parse_map()
        if c == "&":
            return self.parse_anchor()
        if c == "*":
            return self.parse_alias()
        if c in "\"'":
            return self.parse_quoted()
        return self.parse_plain()

    def parse_seq(self):
        self.i += 1  # consume '['
        items = []
        self.skip_ws()
        if self.i < self.n and self.t[self.i] == "]":
            self.i += 1
            return SeqNode(items)
        while True:
            items.append(self.parse_node())
            self.skip_ws()
            if self.i >= self.n:
                raise FlowUnclosed()
            c = self.t[self.i]
            if c == ",":
                self.i += 1
                self.skip_ws()
                if self.i < self.n and self.t[self.i] == "]":
                    self.i += 1
                    return SeqNode(items)
                if self.i >= self.n:
                    raise FlowUnclosed()
            elif c == "]":
                self.i += 1
                return SeqNode(items)
            else:
                self.fail(f"expected ',' or ']' in flow sequence near {self.t[self.i:self.i + 12]!r}")

    def parse_map(self):
        self.i += 1  # consume '{'
        entries = []
        seen = set()
        self.skip_ws()
        if self.i < self.n and self.t[self.i] == "}":
            self.i += 1
            return MapNode(entries)
        while True:
            key = self.parse_key()
            self.skip_ws()
            if self.i >= self.n:
                raise FlowUnclosed()
            if self.t[self.i] != ":":
                self.fail("expected ':' after flow mapping key")
            self.i += 1
            value = self.parse_node()
            kid = key_identity(key)
            if kid in seen:
                raise YamlParseError("DUPLICATE_KEY", f"duplicate key {kid!r} in flow mapping")
            seen.add(kid)
            entries.append((key, value))
            self.skip_ws()
            if self.i >= self.n:
                raise FlowUnclosed()
            c = self.t[self.i]
            if c == ",":
                self.i += 1
                self.skip_ws()
                if self.i < self.n and self.t[self.i] == "}":
                    self.i += 1
                    return MapNode(entries)
                if self.i >= self.n:
                    raise FlowUnclosed()
            elif c == "}":
                self.i += 1
                return MapNode(entries)
            else:
                self.fail(f"expected ',' or '}}' in flow mapping near {self.t[self.i:self.i + 12]!r}")

    def parse_key(self):
        self.skip_ws()
        if self.i >= self.n:
            raise FlowUnclosed()
        if self.t[self.i] in "\"'[{&*":
            return self.parse_node()
        return self.parse_plain()

    def parse_anchor(self):
        self.i += 1  # consume '&'
        name, adv = read_flow_name(self.t[self.i:])
        if not name:
            self.fail("expected anchor name after '&'")
        self.i += adv
        node = self.parse_node()
        node.anchor = name
        self.anchors[name] = node
        return node

    def parse_alias(self):
        self.i += 1  # consume '*'
        name, adv = read_flow_name(self.t[self.i:])
        if not name:
            self.fail("expected alias name after '*'")
        self.i += adv
        return AliasNode(name)

    def parse_quoted(self):
        quote = self.t[self.i]
        self.i += 1
        buf = []
        if quote == "'":
            while self.i < self.n:
                c = self.t[self.i]
                if c == "'":
                    if self.i + 1 < self.n and self.t[self.i + 1] == "'":
                        buf.append("'")
                        self.i += 2
                        continue
                    self.i += 1
                    return ScalarNode(decode_single_quoted("".join(buf)))
                buf.append(c)
                self.i += 1
            raise FlowUnclosed()
        while self.i < self.n:
            c = self.t[self.i]
            if c == '"':
                self.i += 1
                return ScalarNode(decode_double_quoted("".join(buf)))
            if c == "\\" and self.i + 1 < self.n:
                buf.append(self.t[self.i:self.i + 2])
                self.i += 2
                continue
            buf.append(c)
            self.i += 1
        raise FlowUnclosed()

    def parse_plain(self):
        start = self.i
        while self.i < self.n:
            c = self.t[self.i]
            if c in ",]}":
                break
            if c == "#" and self.i > start and self.t[self.i - 1] in " \t":
                break
            if c == ":" and (self.i + 1 >= self.n or self.t[self.i + 1] in " \t\r\n,]}"):
                break
            self.i += 1
        raw = self.t[start:self.i].strip()
        if raw == "":
            self.fail("empty plain scalar in flow context")
        return ScalarNode(resolve_plain(raw), raw=raw)


def key_identity(node):
    """Hashable identity used for duplicate-key detection (incl. complex keys)."""
    if isinstance(node, ScalarNode):
        return ("s", node.value)
    if isinstance(node, AliasNode):
        return ("a", node.name)
    if isinstance(node, SeqNode):
        return ("q", tuple(key_identity(item) for item in node.items))
    if isinstance(node, MapNode):
        return ("m", tuple((key_identity(k), key_identity(v)) for k, v in node.entries))
    return ("?", id(node))


# ---------------------------------------------------------------------------
# Materialisation: anchors, aliases, merge keys, cycle + expansion limits
# ---------------------------------------------------------------------------

class Materializer:
    def __init__(self, anchors, max_expanded_nodes):
        self.anchors = anchors
        self.limit = max_expanded_nodes
        self.count = 0
        self.active = set()

    def materialize(self, node):
        if isinstance(node, AliasNode):
            target = self.anchors.get(node.name)
            if target is None:
                raise YamlParseError(
                    "UNDEFINED_ALIAS", f"undefined alias '*{node.name}'"
                )
            return self.materialize(target)

        self._bump()
        name = node.anchor
        if name is not None:
            if name in self.active:
                raise YamlParseError(
                    "ALIAS_CYCLE",
                    f"cyclic alias reference detected through anchor '&{name}'",
                )
            self.active.add(name)
            try:
                return self._build(node)
            finally:
                self.active.discard(name)
        return self._build(node)

    def _bump(self):
        self.count += 1
        if self.count > self.limit:
            raise YamlParseError(
                "ALIAS_EXPANSION_LIMIT",
                f"expanded node count {self.count} exceeds max_expanded_nodes={self.limit}",
            )

    def _build(self, node):
        if isinstance(node, ScalarNode):
            return node.value
        if isinstance(node, SeqNode):
            return [self.materialize(item) for item in node.items]
        if isinstance(node, MapNode):
            return self._build_map(node)
        raise YamlParseError("SYNTAX_ERROR", f"cannot materialize node {type(node).__name__}")

    def _build_map(self, node):
        result = {}
        merge_maps = []
        explicit = []
        for key_node, value_node in node.entries:
            key = self.materialize(key_node)
            if key == "<<":
                merged = self.materialize(value_node)
                if isinstance(merged, dict):
                    merge_maps.append(merged)
                elif isinstance(merged, list):
                    for item in merged:
                        if not isinstance(item, dict):
                            raise YamlParseError(
                                "INVALID_MERGE",
                                "merge key '<<' requires a mapping or a list of mappings",
                            )
                        merge_maps.append(item)
                else:
                    raise YamlParseError(
                        "INVALID_MERGE",
                        "merge key '<<' requires a mapping or a list of mappings",
                    )
            else:
                explicit.append((key, self.materialize(value_node)))

        # Earlier mappings in a merge list take precedence; apply in order
        # with setdefault semantics so the first source wins.
        for merged_map in merge_maps:
            for key, value in merged_map.items():
                if key not in result:
                    result[key] = value
        # Explicit host keys always override merged keys.
        for key, value in explicit:
            result[key] = value
        return result


class StreamParser:
    """Line oriented block parser with per-document anchor scope."""

    def __init__(self, text):
        if not isinstance(text, str):
            raise YamlSchemaError("yaml must be a string")
        # YAML normalizes all line breaks to LF before processing.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = text.split("\n")
        # A single trailing newline produces one empty final element that is
        # a split artefact rather than a physical blank line.
        if lines and lines[-1] == "":
            lines.pop()
        self.lines = lines
        self.text_ends_newline = text.endswith("\n")
        self.i = 0
        self.anchors = {}

    # -- document stream ----------------------------------------------------

    def parse_stream(self):
        documents = []
        while self.i < len(self.lines):
            self.skip_trivia()
            if self.i >= len(self.lines):
                break
            kind = self.marker_kind(self.lines[self.i].strip())
            if kind == "start":
                self.i += 1
                doc = self.parse_document()
                if doc is not None:
                    documents.append(doc)
            elif kind == "end":
                self.i += 1
            else:
                doc = self.parse_document()
                if doc is not None:
                    documents.append(doc)
        return documents

    def parse_document(self):
        # Anchors/aliases are scoped to a single document: reset on every
        # document boundary (both explicit '---' and implicit documents).
        self.anchors = {}
        self.skip_trivia()
        if self.i >= len(self.lines):
            return None
        line = self.lines[self.i]
        if self.marker_kind(line.strip()) is not None:
            return None
        root = self.parse_block_at_current()
        if root is None:
            return None
        return Document(root, self.anchors)

    # -- small line helpers -------------------------------------------------

    @staticmethod
    def marker_kind(stripped):
        if stripped == "---":
            return "start"
        if stripped == "...":
            return "end"
        if stripped.startswith("---") and (len(stripped) == 3 or stripped[3] in " \t"):
            tail = stripped[3:].strip()
            if tail == "" or tail.startswith("#"):
                return "start"
        if stripped.startswith("...") and (len(stripped) == 3 or stripped[3] in " \t"):
            tail = stripped[3:].strip()
            if tail == "" or tail.startswith("#"):
                return "end"
        return None

    def skip_trivia(self):
        while self.i < len(self.lines):
            line = self.lines[self.i]
            stripped = line.strip()
            if stripped == "" or stripped.startswith("#") or stripped.startswith("%"):
                self.i += 1
            else:
                break

    def indent_of(self, line, lineno=None):
        """Return the number of leading spaces; reject tab indentation."""
        prefix = line[:len(line) - len(line.lstrip(" \t"))]
        if "\t" in prefix:
            where = f"line {lineno}" if lineno is not None else "a line"
            raise YamlParseError(
                "TAB_INDENTATION",
                f"{where}: tab characters are forbidden for YAML block indentation",
            )
        return len(prefix)

    @staticmethod
    def is_seq_entry(body):
        return body.startswith("-") and (len(body) == 1 or body[1] in " \t")

    @staticmethod
    def find_key_separator(body):
        """Index of the ':' that separates a block mapping key from value.

        Quotes and flow brackets are respected; a separator colon must be at
        flow depth zero and be followed by whitespace or end of line.
        """
        depth = 0
        quote = None
        i = 0
        while i < len(body):
            ch = body[i]
            if quote is not None:
                if ch == quote:
                    if quote == "'" and i + 1 < len(body) and body[i + 1] == "'":
                        i += 2
                        continue
                    quote = None
                i += 1
                continue
            if ch in "\"'":
                quote = ch
            elif ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            elif ch == ":" and depth == 0:
                if i + 1 == len(body) or body[i + 1] in " \t":
                    return i
            i += 1
        return None

    def register_anchor(self, node, name):
        if name:
            node.anchor = name
            self.anchors[name] = node

    # -- block dispatch ----------------------------------------------------

    def parse_block_at_current(self):
        self.skip_trivia()
        if self.i >= len(self.lines):
            return ScalarNode(None)
        line = self.lines[self.i]
        ind = self.indent_of(line, self.i + 1)
        body = line[ind:]
        if self.marker_kind(body.strip()) is not None:
            return None
        if self.is_seq_entry(body):
            return self.parse_seq(ind)
        if self.find_key_separator(body) is not None:
            return self.parse_map(ind)
        # Bare scalar / flow / quoted / block-header root line.
        self.i += 1
        return self.parse_inline_node(body, parent_indent=ind)

    def parse_nested_block(self, parent_indent):
        """Parse the block following an empty ``key:`` / ``-`` slot."""
        self.skip_trivia()
        if self.i >= len(self.lines):
            return ScalarNode(None)
        line = self.lines[self.i]
        ind = self.indent_of(line, self.i + 1)
        body = line[ind:]
        if self.marker_kind(body.strip()) is not None:
            return ScalarNode(None)
        if ind < parent_indent:
            return ScalarNode(None)
        if ind == parent_indent:
            # YAML allows a block sequence dash to align with its parent key:
            #   key:
            #   - item
            if self.is_seq_entry(body):
                return self.parse_seq(ind)
            return ScalarNode(None)
        if self.is_seq_entry(body):
            return self.parse_seq(ind)
        if self.find_key_separator(body) is not None:
            return self.parse_map(ind)
        self.i += 1
        return self.parse_inline_node(body, parent_indent=ind)

    # -- block mapping -----------------------------------------------------

    def parse_map(self, indent, first_body=None, first_lineno=None):
        entries = []
        seen = set()
        if first_body is not None:
            self._add_map_entry(entries, seen, first_body, indent, first_lineno)
        while True:
            self.skip_trivia()
            if self.i >= len(self.lines):
                break
            line = self.lines[self.i]
            ind = self.indent_of(line, self.i + 1)
            if ind < indent:
                break
            if ind > indent:
                raise YamlParseError(
                    "INVALID_INDENTATION",
                    f"line {self.i + 1}: mapping entry is indented to column {ind}, expected {indent}",
                )
            body = line[indent:]
            if self.marker_kind(body.strip()) is not None:
                break
            if self.is_seq_entry(body):
                # A dash at this column closes the mapping; it belongs to an
                # enclosing sequence value.
                break
            if self.find_key_separator(body) is None:
                raise YamlParseError(
                    "SYNTAX_ERROR",
                    f"line {self.i + 1}: expected a 'key:' mapping entry",
                )
            lineno = self.i + 1
            self.i += 1
            self._add_map_entry(entries, seen, body, indent, lineno)
        return MapNode(entries)

    def _add_map_entry(self, entries, seen, body, indent, lineno):
        colon = self.find_key_separator(body)
        if colon is None:
            raise YamlParseError(
                "SYNTAX_ERROR", f"line {lineno}: malformed mapping entry {body.strip()!r}"
            )
        key_raw = body[:colon].strip()
        key_node = self.parse_key_token(key_raw, lineno)
        kid = key_identity(key_node)
        if kid in seen:
            raise YamlParseError(
                "DUPLICATE_KEY", f"line {lineno}: duplicate mapping key {self._key_label(kid)}"
            )
        seen.add(kid)
        rest = body[colon + 1:]
        value_node = self.parse_inline_node(rest, parent_indent=indent)
        entries.append((key_node, value_node))

    @staticmethod
    def _key_label(kid):
        try:
            return repr(kid[1]) if kid and kid[0] == "s" else repr(kid)
        except Exception:
            return "<key>"

    def parse_key_token(self, key_raw, lineno):
        if key_raw == "":
            raise YamlParseError("SYNTAX_ERROR", f"line {lineno}: empty mapping key")
        try:
            return FlowParser(key_raw, self.anchors).parse()
        except FlowUnclosed:
            raise YamlParseError(
                "SYNTAX_ERROR", f"line {lineno}: unclosed quote/bracket in mapping key"
            )

    # -- block sequence ----------------------------------------------------

    def parse_seq(self, indent):
        items = []
        while True:
            self.skip_trivia()
            if self.i >= len(self.lines):
                break
            line = self.lines[self.i]
            ind = self.indent_of(line, self.i + 1)
            if ind < indent:
                break
            if ind > indent:
                raise YamlParseError(
                    "INVALID_INDENTATION",
                    f"line {self.i + 1}: sequence item is indented to column {ind}, expected {indent}",
                )
            body = line[indent:]
            if self.marker_kind(body.strip()) is not None:
                break
            if not self.is_seq_entry(body):
                # A non-dash line at this column closes the sequence and is
                # re-read by the enclosing mapping.
                break
            after_dash = body[1:]
            if after_dash and after_dash[0] not in " \t":
                raise YamlParseError(
                    "SYNTAX_ERROR",
                    f"line {self.i + 1}: '-' sequence marker must be followed by whitespace",
                )
            spaces = len(after_dash) - len(after_dash.lstrip(" \t"))
            content_col = indent + 1 + spaces
            inline = after_dash.lstrip(" \t")
            lineno = self.i + 1
            self.i += 1
            if inline == "":
                item = self.parse_nested_block(parent_indent=indent)
            elif self.find_key_separator(inline) is not None:
                # "- key: value": the first mapping entry is on the dash
                # line; remaining entries align at the inline content column.
                item = self.parse_map(content_col, first_body=inline, first_lineno=lineno)
            else:
                # For a bare inline value (notably a block scalar header), the
                # relevant parent indent is the dash column: block content may
                # align with the inline header column (e.g. "- |\n  text").
                item = self.parse_inline_node(inline, parent_indent=indent)
            items.append(item)
        return SeqNode(items)

    # -- inline values ------------------------------------------------------

    def parse_inline_node(self, rest, parent_indent):
        """Parse the value text following a ':' or a sequence dash."""
        text = rest
        pending_anchor = None
        while True:
            head = text.lstrip(" \t")
            if head.startswith("&"):
                name, adv = read_flow_name(head[1:])
                if not name:
                    raise YamlParseError("SYNTAX_ERROR", "expected anchor name after '&'")
                pending_anchor = name
                text = head[1 + adv:]
                continue
            break

        head = text.lstrip(" \t")
        if head == "" or head.startswith("#"):
            node = self.parse_nested_block(parent_indent)
            self.register_anchor(node, pending_anchor)
            return node
        if head[0] in "|>":
            node = self.parse_block_scalar(text, parent_indent)
            self.register_anchor(node, pending_anchor)
            return node
        node = self.parse_inline_flow(text)
        self.register_anchor(node, pending_anchor)
        return node

    def parse_inline_flow(self, text):
        """Parse an inline token, accumulating physical lines while unclosed."""
        current = text
        while True:
            parser = FlowParser(current, self.anchors)
            try:
                return parser.parse()
            except FlowUnclosed:
                if self.i >= len(self.lines):
                    raise YamlParseError(
                        "SYNTAX_ERROR", "unclosed flow collection or quoted scalar"
                    )
                current = current + "\n" + self.lines[self.i]
                self.i += 1

    # -- block scalars ------------------------------------------------------

    def parse_block_scalar(self, header_text, parent_indent):
        style, chomp, explicit_indent = parse_block_header(header_text)
        if explicit_indent is not None:
            block_indent = explicit_indent
        else:
            block_indent = 0
            peek = self.i
            while peek < len(self.lines):
                candidate = self.lines[peek]
                if candidate.strip() == "":
                    peek += 1
                    continue
                cand_indent = self.indent_of(candidate, peek + 1)
                if cand_indent > parent_indent:
                    block_indent = cand_indent
                break

        de_indented = []
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.strip() == "":
                de_indented.append("")
                self.i += 1
                continue
            ind = self.indent_of(line, self.i + 1)
            if block_indent == 0 or ind < block_indent:
                break
            if line.startswith(" " * block_indent):
                de_indented.append(line[block_indent:])
            else:
                de_indented.append(line.strip())
            self.i += 1

        if self.i < len(self.lines):
            terminated = True  # last consumed line is followed by another line
        else:
            terminated = self.text_ends_newline
        value = render_block_scalar(style, chomp, de_indented, terminated)
        return ScalarNode(value)


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def parse_yaml_stream(yaml_text, max_expanded_nodes=1000):
    """Parse a YAML stream into ``{"ok", "error_code", "error", "documents"}``.

    YAML syntax/semantic errors are returned as ``ok: False`` results rather
    than raised.  Invalid caller schema (non-string YAML or bad limit) raises
    :class:`YamlSchemaError`.
    """
    if not isinstance(yaml_text, str):
        raise YamlSchemaError("yaml must be a string")
    if (
        isinstance(max_expanded_nodes, bool)
        or not isinstance(max_expanded_nodes, int)
        or max_expanded_nodes < 1
    ):
        raise YamlSchemaError("max_expanded_nodes must be an integer >= 1")
    try:
        parser = StreamParser(yaml_text)
        parsed_documents = parser.parse_stream()
        documents = []
        for doc in parsed_documents:
            materializer = Materializer(doc.anchors, max_expanded_nodes)
            documents.append(materializer.materialize(doc.root))
        return {
            "ok": True,
            "error_code": None,
            "error": None,
            "documents": documents,
        }
    except YamlParseError as exc:
        return {
            "ok": False,
            "error_code": exc.code,
            "error": exc.message,
            "documents": [],
        }


def evaluate_case(case, default_name="case"):
    if isinstance(case, dict) and isinstance(case.get("name"), str) and case.get("name"):
        name = case["name"]
    else:
        name = default_name
    try:
        if not isinstance(case, dict) or not isinstance(case.get("operations"), list):
            raise YamlSchemaError("case must be an object with an 'operations' list")
        results = []
        for op in case["operations"]:
            if not isinstance(op, dict):
                raise YamlSchemaError("operation must be an object")
            if op.get("op") != "parse_stream":
                raise YamlSchemaError(f"unsupported op: {op.get('op')!r}")
            max_nodes = op.get("max_expanded_nodes", 1000)
            res = parse_yaml_stream(op.get("yaml"), max_nodes)
            results.append({"op": "parse_stream", **res})
        return {"name": name, "valid": True, "error": None, "results": results}
    except YamlSchemaError as exc:
        return {"name": name, "valid": False, "error": str(exc), "results": []}


