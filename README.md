# jpathq

Zero-dependency Python 3.9 RFC 9535 JSONPath compiler, query evaluator, filter engine with `Nothing` semantics and built-in function type checking, and Normalized Path formatter.

## Layout

- `jpathq/__init__.py`, `jpathq/parser.py`, `jpathq/evaluator.py`: Exports `JSONPathError`, `NOTHING`, `parse_jsonpath`, `compile_jsonpath`, `query_jsonpath`, `format_normalized_path`, `evaluate_case`.
- `jpath_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_queries.json`, `strict_rfc9535.json`); `tests/test_jpathq.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B jpath_check.py fixtures/basic_queries.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `document` (optional default JSON value inherited by `query` operations unless overridden).
- `operations` (`list`):
  - `query`: `{"op": "query", "query": str, "document"?: any}`. Compiles and evaluates `query` against `document`; returns `{"op": "query", "query": str, "count": int, "matches": [{"path": str, "value": any}, ...]}`. Invalid `query` fails the case (`valid: false`, exit code `1`).
  - `compile`: `{"op": "compile", "query": str}`. Validates syntax and function type signatures without raising case failure; returns `{"op": "compile", "query": str, "valid_query": bool}`.

Invalid case schemas, missing `document` on `query`, unknown `op`, or invalid `query` in a `query` operation return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## RFC 9535 Rules Summary

- **Query syntax & whitespace (§2.1, §2.5)**:
  - Must start with `$` with no leading or trailing whitespace. Allowed internal whitespace `S` is strictly `SP`, `HTAB`, `LF`, `CR`.
  - Child segments: `.name`, `.*`, or bracketed union `[sel1, sel2, ...]` (non-empty, no trailing comma). No whitespace is allowed immediately after `.` or `..`.
  - Descendant segments: `..name`, `..*`, or `..[sel1, ...]`.
  - String literals (`'...'` or `"..."`): unescaped `U+0000..U+001F` forbidden; `\'` allowed only in single-quoted strings, `\"` allowed only in double-quoted strings; `\\`, `\/`, `\b`, `\f`, `\n`, `\r`, `\t`, and `\uXXXX` (combining valid UTF-16 surrogate pairs, rejecting lone surrogates) supported.
- **Index & slice selectors (§2.3.3, §2.3.4)**:
  - Index and slice integer bounds must match `0` or `-?[1-9][0-9]*` within `[-(2**53)+1, (2**53)-1]`: leading zeros (`[01]`, `[-01]`), negative zero (`[-0]`), and leading `+` (`[+1]`) are syntax errors.
  - Index applies only to arrays (negative index `len + i`; out-of-bounds yields empty).
  - Slice `[start:end:step]` applies only to arrays (never strings):
    - `step == 0` yields empty list `[]`.
    - `step > 0` (default `1`): default `start = 0`, `end = len`, normalized and clamped to `[0, len]`.
    - `step < 0`: default `start = len - 1`, `end = -len - 1`, normalized and clamped to `[-1, len - 1]`, iterating downward while `i > lower`.
- **Union & descendant traversal order (§2.3.6, §2.5.2.2)**:
  - Union `[s1, s2, ...]` evaluates selectors left-to-right for each input node, preserving order and duplicates.
  - Descendant `..` visits nodes in strict pre-order DFS: apply inner selectors to the node itself first, then recurse into array elements (`0..n-1`) or object members (in input JSON key insertion order).
- **Filter selector `[?expr]` & three-valued `Nothing` logic (§2.3.5, §2.4)**:
  - Boolean precedence: `!` (unary) > `&&` > `||`, with parentheses `(...)`.
  - Existence test (`test-expr`): a `filter-query` (`@...`/`$...`) is `LogicalTrue` iff it selects at least one node (even if that node's value is `false`, `0`, `""`, `null`, or `[]`). Bare JSON literals (`[?1]`, `[?true]`) and `ValueType` functions (`[?length(@.a)]`) are invalid as `test-expr`.
  - Comparisons (`==`, `!=`, `<`, `<=`, `>`, `>=`): operands must be `comparable` (literal, `singular-query`, or `ValueType` function call); non-singular queries (`@.*`, `@[*]`, `@..a`) and `LogicalType` functions (`match(...)`) are compile-time errors in comparisons.
  - Strict type & `Nothing` semantics:
    - `bool` never equals `int`/`float` (`true == 1` is `false`, `[true] == [1]` is `false`). `int` and `float` compare numerically (`1 == 1.0` is `true`). Arrays/objects compare deeply with the same strict rules.
    - `Nothing == Nothing` is `true`; `Nothing == null` and `Nothing == <value>` are `false`. `a != b` is `not (a == b)`.
    - `<` holds only between two non-`bool` numbers or two strings (Unicode code-point order); otherwise `false`.
    - `a <= b` is `(a < b) or (a == b)` (so `Nothing <= Nothing`, `null <= null`, `[1] <= [1]` are `true`). `a > b` is `b < a`; `a >= b` is `(b < a) or (a == b)`.
  - Built-in functions & compile-time type signatures:
    - `length(ValueType) -> ValueType`: Unicode code-point length of `str`, element count of `list`, member count of `dict`; `Nothing` for numbers, `bool`, `null`, `Nothing`.
    - `count(NodesType) -> ValueType`: integer node count of a query argument.
    - `match(ValueType, ValueType) -> LogicalType`: I-Regexp full-string match (`.` excludes `\n` and `\r`; non-`str` args or invalid I-Regexp return `LogicalFalse`).
    - `search(ValueType, ValueType) -> LogicalType`: I-Regexp substring match (same non-`str` / invalid-regexp rules).
    - `value(NodesType) -> ValueType`: returns the sole node value iff the query selects exactly 1 node, else `Nothing`.
    - Unknown functions, wrong arity, or mismatched argument/return types raise `JSONPathError` at compile time.
- **Normalized Path (§2.7)**:
  - Root is `$`; array elements use non-negative integer brackets `$[0]`; object members always use single-quoted brackets `$['name']` escaping `'`, `\`, `\b`, `\f`, `\n`, `\r`, `\t`, and remaining control chars `U+0000..U+001F` as lowercase `\u00xx` (leaving `"` and `/` unescaped).

## Output Contract

```json
[{
  "name": "basic_queries",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "query",
      "query": "$.store.books[0].title",
      "count": 1,
      "matches": [{"path": "$['store']['books'][0]['title']", "value": "Alpha"}]
    }
  ]
}]
```
