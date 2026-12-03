# gqlguard

Zero-dependency Python 3.9 GraphQL document lexer/parser, fragment expansion with cycle detection, directive pruning, and depth/complexity rate-limiting engine.

## Layout

- `gqlguard/__init__.py`, `gqlguard/parser.py`, `gqlguard/analyzer.py`: Exports `GuardError`, `GraphQLSyntaxError`, `tokenize`, `parse_document`, `analyze_query`, `evaluate_case`.
- `gql_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_queries.json`, `strict_guard.json`); `tests/test_gqlguard.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B gql_check.py fixtures/basic_queries.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `parse`: `{"op": "parse", "document": str}`. Lexes and parses the GraphQL document, returning operation headers, fragment headers, and normalized field arguments (`extracted_args`). Syntax errors yield `ok: false` inside the result item.
  - `analyze`: `{"op": "analyze", "document": str, "operation_name"?: str | null, "variables"?: dict, "policy"?: dict}`. Runs full parsing, static validation, directive pruning, depth/complexity calculation, and rate-limit enforcement.

`policy` fields (all optional, strictly typed; `bool` is never accepted as `int`):
- `max_depth`: `int >= 1` or `null` (default `null`, unlimited).
- `max_complexity`: `int >= 1` or `null` (default `null`, unlimited).
- `ignore_introspection`: `bool` (default `true`). When `true`, fields whose name starts with `__` (e.g. `__typename`, `__schema`) contribute `0` depth and `0` complexity (including their subtrees).
- `field_costs`: `dict[str, int]` with values `>= 0` (default `{}`). Keys may be `"TypeName.fieldName"` or `"fieldName"`.
- `multiplier_args`: `list[str]` of non-empty argument names (default `["first", "last", "limit"]`).

Schema violations (non-object case, non-list `operations`, unknown `op`, non-string `document`, invalid `variables` or `policy` types/bounds) return `valid: false` with exit code `1`.

## GraphQL & Rate-Limit Rules

- **Lexical grammar**:
  - Whitespace (` `, `\t`, `\r`, `\n`, BOM `\ufeff`), commas `,` (insignificant punctuation), and `#` line comments (until `\n`, `\r`, or EOF) are ignored as separators.
  - Punctuators: `! $ & ( ) ... : = @ [ ] { | }` (single `.` or `..` is a syntax error).
  - Names: `[_A-Za-z][_0-9A-Za-z]*`.
  - Numbers: `IntValue` (`-?(0|[1-9][0-9]*)`, no leading zeros or `+`), `FloatValue` (`IntValue` plus `.[0-9]+` and/or `[eE][+-]?[0-9]+`; `.5` and `1.` are invalid; digits cannot be immediately followed by name start characters).
  - Strings `"..."`: no unescaped line breaks; supports escapes `\"`, `\\`, `\/`, `\b`, `\f`, `\n`, `\r`, `\t`, `\uXXXX` (including surrogate pairs).
  - Block strings `"""..."""`: supports `\"""` escape (emits `"""`), normalizes `\r\n`/`\r` to `\n`, computes minimum leading space/tab count across non-blank lines starting at line 2, strips that common indent from lines 2+, trims leading and trailing blank lines, and joins with `\n`.
- **Syntax grammar**:
  - `Document` requires 1+ definitions (`OperationDefinition` or `FragmentDefinition`).
  - `OperationDefinition`: shorthand `{ SelectionSet }` (`type="query"`, `name=null`) or `(query|mutation|subscription) Name? VariableDefinitions? Directives? SelectionSet`. Duplicate variable names in one operation are syntax errors.
  - `SelectionSet` must be non-empty (`{}` is a syntax error). Selections support fields (`(alias :)? name args? directives? selectionSet?`), fragment spreads (`... Name directives?`, `Name != "on"`), and inline fragments (`... (on Type)? directives? selectionSet`).
  - `FragmentDefinition`: `fragment Name on Type directives? selectionSet` (`Name != "on"`).
  - Values: `$var` (forbidden inside variable default values), `int`, `float`, `string`, `bool` (`true`/`false`), `null`, `enum`, `list`, `object` (duplicate keys in an object or argument list are syntax errors).
- **Operation selection & fragment validation**:
  - Document must contain at least one operation (`NO_OPERATION`).
  - Operation names must be unique (`DUPLICATE_OPERATION`); an anonymous operation is only allowed when it is the sole operation (`ANONYMOUS_NOT_ALONE`).
  - If `operation_name` is `null`/omitted and multiple operations exist, emit `OPERATION_NAME_REQUIRED`. If `operation_name` does not match any operation, emit `UNKNOWN_OPERATION`.
  - Duplicate fragment names emit `DUPLICATE_FRAGMENT`. Any spread referencing a missing fragment emits `UNDEFINED_FRAGMENT`. Direct or indirect fragment cycles (e.g. `A -> A`, `A -> B -> A`) emit `FRAGMENT_CYCLE` even when guarded by `@skip(if: true)`.
  - Any fragment defined in the document that is not reachable from any operation in the document is listed (sorted) in `unused_fragments` and emits `UNUSED_FRAGMENT`.
- **Directive pruning (`@skip` / `@include`)**:
  - Evaluated statically on the selected operation's fields, fragment spreads, and inline fragments.
  - Both directives require a single `if` argument resolving (from literal, `variables`, or variable default) to a `bool`; duplicate `@skip`/`@include` on the same node, unknown extra arguments, or non-bool/missing values emit `INVALID_DIRECTIVE_ARG`.
  - A node is retained iff `(not skip) and include`. Pruned nodes and their entire subtrees are excluded from `resolved_fields`, `used_fragments`, `depth`, and `complexity`.
- **Depth & complexity calculation**:
  - Named fragment spreads and inline fragments are transparent containers: they do not increment depth.
  - Root retained non-ignored fields have depth `1`, their retained non-ignored children have depth `2`, and so on. If all retained fields are ignored (or pruned), `depth` is `0`.
  - `resolved_fields` lists dot-joined response paths (`alias` if present else field `name`) in expansion order for every retained field. When `ignore_introspection` is `true`, a field starting with `__` is recorded in `resolved_fields` and its subtree is skipped (contributing `0` depth and `0` complexity).
  - For each retained field: if `ignore_introspection` is `true` and `name.startswith("__")`, cost is `0` (including subtree). Otherwise `base = field_costs.get(f"{parent_type}.{name}", field_costs.get(name, 1))` where `parent_type` is `"Query"`/`"Mutation"`/`"Subscription"` at operation root, the `Type` condition inside a named/inline fragment, or `null` under a nested field without type condition.
  - Multipliers: for each argument whose name is in `multiplier_args`, resolve `$var` via `variables` and variable defaults. Unprovided or `null` values contribute factor `1`; any other value must be a non-negative `int` (not `bool`), else emit `INVALID_MULTIPLIER`. Let `mult` be the product of all active factors (default `1`). Field cost is `base + mult * child_cost` (where `child_cost = 0` for leaf fields).
  - Exceeding `max_depth` appends `MAX_DEPTH_EXCEEDED`; exceeding `max_complexity` appends `MAX_COMPLEXITY_EXCEEDED`. `allowed` is `true` iff `errors` is empty.

## Output Contract

```json
[{
  "name": "basic_queries",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "analyze",
      "allowed": true,
      "errors": [],
      "operation": {"type": "query", "name": "GetUser"},
      "depth": 2,
      "complexity": 3,
      "resolved_fields": ["user", "user.id", "user.name"],
      "used_fragments": [],
      "unused_fragments": []
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
