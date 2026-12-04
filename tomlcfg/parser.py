"""Strict TOML v1.0.0 document parser and JSON-case evaluator.

The document parser is a character-level recursive descent driver built on top
of :class:`tomlcfg.lexer.TomlReader`.  Besides the plain typed output tree
(tables are dicts, arrays are lists and scalars are ``{"type", "value"}``
nodes), it keeps a parallel ownership registry that enforces TOML's table
declaration and redefinition rules:

* duplicate keys inside one table are rejected;
* explicit ``[table]`` headers cannot be repeated;
* a table implicitly created by a dotted key assignment (``a.b = 1``) cannot
  be reopened with ``[a]`` (a sub-table ``[a.c]`` is still allowed);
* a super-table implicitly created by ``[a.b]`` may later be explicitly
  declared with ``[a]``;
* an explicitly header-defined sub-table cannot be extended through dotted
  keys from its parent;
* inline tables are sealed the moment their closing ``}`` is consumed and can
  never be reopened or extended;
* ``[[a]]`` arrays of tables conflict with standard tables, inline tables,
  static arrays and scalars at the same path, and repeated headers append
  fresh elements (sub-headers target the newest element).
"""
from .lexer import TomlError, TomlReader, is_leaf_node


class _TableState:
    """Ownership metadata for one table (output dict) node."""

    __slots__ = ("out", "explicit", "dotted", "sealed", "children")

    def __init__(self, out, explicit=False, dotted=False, sealed=False):
        self.out = out
        # Created by an explicit [header] (or an AOT element).
        self.explicit = explicit
        # Created as an intermediate of a dotted key/value assignment.
        self.dotted = dotted
        # Inline table: permanently immutable after construction.
        self.sealed = sealed
        # key -> _TableState | _ArrayOfTablesState
        self.children = {}


class _ArrayOfTablesState:
    """Metadata for an ``[[name]]`` array; each element is a _TableState."""

    __slots__ = ("elements",)

    def __init__(self):
        self.elements = []


class _DocumentParser:
    def __init__(self, text):
        self.reader = TomlReader(text)
        self.root_out = {}
        self.root_state = _TableState(self.root_out, explicit=True)
        self.cur_state = self.root_state
        self.cur_out = self.root_out

    # -- entry point ------------------------------------------------------
    def parse(self):
        reader = self.reader
        self._skip_blank_lines()
        while not reader.eof():
            reader.skip_inline_ws()
            if reader.peek() == "[":
                self._parse_header()
            else:
                self._parse_keyval()
            self._finish_statement()
            self._skip_blank_lines()
        return self.root_out

    # -- line / trivia helpers -------------------------------------------
    def _skip_blank_lines(self):
        reader = self.reader
        while True:
            reader.skip_inline_ws()
            if reader.peek() == "#":
                reader.consume_comment()
                continue
            if reader.at_line_end():
                reader.consume_newline()
                continue
            break

    def _finish_statement(self):
        """Consume trailing spaces/tabs, optional comment and the line end."""
        reader = self.reader
        reader.skip_inline_ws()
        if reader.peek() == "#":
            reader.consume_comment()
            reader.skip_inline_ws()
        if reader.eof():
            return
        if reader.at_line_end():
            reader.consume_newline()
            return
        reader.error("unexpected trailing tokens after statement")

    # -- statements -------------------------------------------------------
    def _parse_header(self):
        reader = self.reader
        reader.advance()  # '['
        is_array = reader.peek() == "["
        if is_array:
            reader.advance()  # second '['
        reader.skip_inline_ws()
        key_path = reader.parse_key_path()
        reader.skip_inline_ws()
        if reader.peek() != "]":
            reader.error("expected ']' to close table header")
        reader.advance()
        if is_array:
            if reader.peek() != "]":
                reader.error("expected ']]' to close array-of-tables header")
            reader.advance()
        if is_array:
            self._declare_array_table(key_path)
        else:
            self._declare_standard_table(key_path)

    def _parse_keyval(self):
        reader = self.reader
        key_path = reader.parse_key_path()
        reader.skip_inline_ws()
        if reader.peek() != "=":
            reader.error("expected '=' after key")
        reader.advance()
        reader.skip_inline_ws()
        value = reader.parse_value()
        self._assign_key_path(key_path, value)

    # -- shared path walking ---------------------------------------------
    def _walk_intermediate(self, state, out, segment):
        """Walk one non-final header path segment.

        Returns the ``(_TableState, dict)`` to continue in.  Array-of-tables
        segments descend into the most recently appended element.
        """
        reader = self.reader
        child = state.children.get(segment)
        if segment not in out:
            new_out = {}
            out[segment] = new_out
            new_state = _TableState(new_out)  # implicit super-table of a header
            state.children[segment] = new_state
            return new_state, new_out
        value = out[segment]
        if isinstance(child, _ArrayOfTablesState):
            return child.elements[-1], child.elements[-1].out
        if isinstance(value, list):
            reader.error(f"table path segment {segment!r} is a static array")
        if is_leaf_node(value):
            reader.error(f"table path segment {segment!r} is a scalar")
        if not isinstance(child, _TableState):
            child = _TableState(value)
            state.children[segment] = child
        if child.sealed:
            reader.error(f"inline table {segment!r} is sealed and cannot be reopened")
        return child, child.out

    # -- standard [table] headers ---------------------------------------
    def _declare_standard_table(self, key_path):
        state, out = self.root_state, self.root_out
        for index, segment in enumerate(key_path):
            last = index == len(key_path) - 1
            if not last:
                state, out = self._walk_intermediate(state, out, segment)
                continue
            self._declare_standard_final(state, out, segment)
            return

    def _declare_standard_final(self, parent_state, parent_out, segment):
        reader = self.reader
        child = parent_state.children.get(segment)
        if segment not in parent_out:
            table_out = {}
            parent_out[segment] = table_out
            table_state = _TableState(table_out, explicit=True)
            parent_state.children[segment] = table_state
            self.cur_state, self.cur_out = table_state, table_out
            return
        value = parent_out[segment]
        if isinstance(child, _ArrayOfTablesState) or isinstance(value, list):
            reader.error(f"cannot declare table [{segment}] over an array at the same path")
        if is_leaf_node(value):
            reader.error(f"cannot declare table [{segment}] over a scalar at the same path")
        if not isinstance(child, _TableState):
            reader.error(f"path {segment!r} is not a table")
        if child.sealed:
            reader.error(f"inline table {segment!r} is sealed and cannot be reopened")
        if child.explicit:
            reader.error(f"table [{segment}] is already defined")
        if child.dotted:
            reader.error(
                f"table {segment!r} was implicitly created by a dotted key "
                "and cannot be reopened with a [table] header"
            )
        # Implicit super-table created by a child header: promote to explicit.
        child.explicit = True
        self.cur_state, self.cur_out = child, child.out

    # -- array-of-tables [[...]] headers ---------------------------------
    def _declare_array_table(self, key_path):
        state, out = self.root_state, self.root_out
        for index, segment in enumerate(key_path):
            last = index == len(key_path) - 1
            if not last:
                state, out = self._walk_intermediate(state, out, segment)
                continue
            self._declare_aot_final(state, out, segment)
            return

    def _declare_aot_final(self, parent_state, parent_out, segment):
        reader = self.reader
        child = parent_state.children.get(segment)
        if isinstance(child, _ArrayOfTablesState):
            aot_state = child
            arr = parent_out[segment]
        elif segment in parent_out:
            value = parent_out[segment]
            if isinstance(child, _TableState):
                if child.sealed:
                    reader.error(f"cannot declare [[{segment}]] over a sealed inline table")
                reader.error(f"[[{segment}]] conflicts with an existing table at the same path")
            if isinstance(value, list):
                reader.error(f"[[{segment}]] conflicts with a static array at the same path")
            if is_leaf_node(value):
                reader.error(f"[[{segment}]] conflicts with a scalar at the same path")
            reader.error(f"[[{segment}]] conflicts with an existing value at the same path")
        else:
            arr = []
            parent_out[segment] = arr
            aot_state = _ArrayOfTablesState()
            parent_state.children[segment] = aot_state
        element_out = {}
        element_state = _TableState(element_out, explicit=True)
        aot_state.elements.append(element_state)
        arr.append(element_out)
        self.cur_state, self.cur_out = element_state, element_out

    # -- key/value assignments -------------------------------------------
    def _assign_key_path(self, key_path, value):
        state = self.cur_state
        out = self.cur_out
        for index, segment in enumerate(key_path):
            last = index == len(key_path) - 1
            if last:
                if segment in out:
                    raise TomlError(f"duplicate key {segment!r} in table")
                out[segment] = value
                if isinstance(value, dict) and not is_leaf_node(value):
                    # An inline table value: permanently sealed container.
                    state.children[segment] = _TableState(value, sealed=True)
                return
            state, out = self._resolve_dotted_intermediate(state, out, segment)

    def _resolve_dotted_intermediate(self, state, out, segment):
        """Resolve/create an intermediate table for a dotted key assignment."""
        reader = self.reader
        child = state.children.get(segment)
        if segment not in out:
            new_out = {}
            out[segment] = new_out
            new_state = _TableState(new_out, dotted=True)
            state.children[segment] = new_state
            return new_state, new_out
        value = out[segment]
        if isinstance(child, _ArrayOfTablesState):
            reader.error(f"dotted key path cannot traverse array of tables {segment!r}")
        if isinstance(value, list):
            reader.error(f"dotted key path cannot traverse array {segment!r}")
        if is_leaf_node(value):
            reader.error(f"dotted key path cannot traverse scalar {segment!r}")
        if not isinstance(child, _TableState):
            child = _TableState(value)
            state.children[segment] = child
        if child.sealed:
            reader.error(f"inline table {segment!r} is sealed and cannot be extended")
        if child.explicit:
            reader.error(
                f"cannot extend explicitly defined table {segment!r} via dotted keys"
            )
        return child, child.out


def parse_toml(text):
    """Parse TOML ``text`` and return the typed tree (dicts/lists/nodes)."""
    if not isinstance(text, str):
        raise TomlError("toml input must be a string")
    # A bare CR (not part of CRLF) is rejected anywhere in the document.
    for i, ch in enumerate(text):
        if ch == "\r" and (i + 1 >= len(text) or text[i + 1] != "\n"):
            raise TomlError("bare carriage return is not allowed; use LF or CRLF")
    return _DocumentParser(text).parse()


def _is_valid_path(path):
    if not isinstance(path, list) or not path:
        return False
    for segment in path:
        if isinstance(segment, str):
            continue
        if isinstance(segment, bool) or not isinstance(segment, int) or segment < 0:
            return False
    return True


def _lookup(doc, path):
    node = doc
    for segment in path:
        if isinstance(segment, str):
            # Scalar leaf nodes are {"type", "value"} and are not tables.
            if isinstance(node, dict) and not is_leaf_node(node) and segment in node:
                node = node[segment]
            else:
                return False, None
        elif isinstance(segment, int) and not isinstance(segment, bool):
            if isinstance(node, list) and 0 <= segment < len(node):
                node = node[segment]
            else:
                return False, None
        else:
            return False, None
    return True, node


def evaluate_case(case, default_name="case"):
    """Evaluate one JSON case object and return the CLI report structure."""
    report_name = default_name
    try:
        if not isinstance(case, dict):
            raise TomlError("case must be a JSON object")
        if "name" in case:
            if not isinstance(case["name"], str):
                raise TomlError("case 'name' must be a string")
            report_name = case["name"]
        operations = case.get("operations")
        if not isinstance(operations, list):
            raise TomlError("case must contain an 'operations' list")
        results = []
        for op in operations:
            if not isinstance(op, dict):
                raise TomlError("each operation must be an object")
            kind = op.get("op")
            if kind == "parse":
                toml_text = op.get("toml")
                if not isinstance(toml_text, str):
                    raise TomlError("parse operation requires a string 'toml' field")
                try:
                    results.append({"op": "parse", "ok": True, "data": parse_toml(toml_text)})
                except TomlError:
                    results.append({"op": "parse", "ok": False, "data": None})
            elif kind == "get":
                toml_text = op.get("toml")
                if not isinstance(toml_text, str):
                    raise TomlError("get operation requires a string 'toml' field")
                path = op.get("path")
                if not _is_valid_path(path):
                    raise TomlError(
                        "get operation requires a non-empty path of strings and "
                        "non-negative non-boolean integers"
                    )
                try:
                    found, value = _lookup(parse_toml(toml_text), path)
                    results.append({"op": "get", "ok": True, "found": found, "value": value})
                except TomlError:
                    results.append({"op": "get", "ok": False, "found": False, "value": None})
            else:
                raise TomlError(f"unsupported operation: {kind!r}")
        return {"name": report_name, "valid": True, "error": None, "results": results}
    except TomlError as exc:
        return {"name": report_name, "valid": False, "error": str(exc), "results": []}

