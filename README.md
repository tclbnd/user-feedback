# prompttpl

Zero-dependency Python 3.9 multi-role LLM prompt template renderer, schema contract validator, and untrusted-slot role-escape guardrail engine.

## Layout

- `prompttpl/__init__.py`, `prompttpl/parser.py`, `prompttpl/renderer.py`: Exports `TemplateError`, `parse_template`, `analyze_dependencies`, `validate_variables`, `sanitize_untrusted`, `render_messages`, `inspect_template`, `evaluate_case`.
- `prompttpl_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_prompt.json`, `strict_prompt.json`); `tests/test_prompttpl.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B prompttpl_check.py fixtures/basic_prompt.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are structurally valid, `1` if any fails structural validation or JSON reading, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (non-empty `list`):
  - `render`: `{"op": "render", "template": {...}, "variables": {...}}`.
  - `inspect`: `{"op": "inspect", "template": {...}, "variables"?: {...}}`.

`template` object:
- `messages` (non-empty `list[dict]`): each item requires `role` in `{"system", "user", "assistant"}` (case-sensitive) and `content` (`str`).
- `schema` (optional `dict`, default `{}`): maps valid variable names (`^[A-Za-z_][A-Za-z0-9_]*$`) to spec objects:
  - `type`: `"string"` | `"integer"` | `"number"` | `"boolean"` | `"array"` | `"object"` | `"any"` (default `"any"`).
  - `required`: `bool` (default `false`).
  - `nullable`: `bool` (default `false`).
  - `default`: optional fallback value (must itself satisfy `type`/`nullable` when provided).
  - `untrusted`: `bool` (default `false`).
  - `delimiter`: optional tag name matching `^[A-Za-z][A-Za-z0-9_-]{0,31}$` (default `"user_input"`).
- `strict_vars` (optional `bool`, default `false`).

Structural errors (non-dict case, empty/non-list `operations`, unknown `op`, invalid `role`, empty `messages`, invalid `schema` types/delimiters, non-bool flags, non-dict `variables`, non-string variable keys) raise `TemplateError` and return `valid: false` with exit code `1`.

## Template, Validation & Guardrail Rules

- **Tag syntax**: Tags are enclosed in `{{ ... }}` (outer whitespace trimmed). Stray `{{` or `}}`, empty `{{}}`, invalid paths, or bad filter syntax produce `SYNTAX_ERROR`.
- **Variables & scope**:
  - Expressions are dot paths `[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*` or loop meta variables `@index` (0-based int), `@first` (bool), `@last` (bool).
  - Inside `{{#each items}}...{{/each}}`, `this` (and `this.field`) refers to the current item, `@index`/`@first`/`@last` refer to loop metadata, and other identifiers always resolve from top-level `variables`. Missing segments resolve to sentinel `MISSING` (distinct from `null`).
- **Filter pipelines**: `{{ expr | filter1 | filter2(...) }}` evaluates left-to-right. Pipe splitting respects double-quoted string literals (supporting `\"` and `\\` escapes). Supported filters:
  - `default("text")`: replaces `MISSING`, `None`, or empty string `""` with `"text"` (single double-quoted string argument required).
  - `trim`: stringifies (`MISSING`/`None` -> `""`) and strips outer whitespace.
  - `upper` / `lower`: stringifies and converts case.
  - `truncate(N)`: requires non-negative integer `N`; if `len(s) <= N`, returns `s`; else if `N > 3`, returns `s[:N-3] + "..."`; else returns `s[:N]`.
  - `json`: serializes value using `json.dumps(val, ensure_ascii=False, sort_keys=True, separators=(",", ":"))` (`MISSING` -> `"null"`).
  - Unknown filters produce `UNKNOWN_FILTER`; malformed filter arguments produce `SYNTAX_ERROR`.
  - Default stringification after filters: `MISSING`/`None` -> `""`, `bool` -> `"true"`/`"false"`, `int`/`float` -> `str(val)`, `str` -> `val`, `list`/`dict` -> canonical compact JSON.
- **Control blocks**:
  - `{{#if path}}...{{else}}...{{/if}}` (`{{else}}` optional, at most once per `#if`): truthy iff path resolves to a value other than `MISSING`, `None`, `False`, `0`, `0.0`, `""`, `[]`, `{}`.
  - `{{#each path}}...{{/each}}`: `MISSING` or `None` iterates 0 times; non-list raises runtime operation error `NOT_ITERABLE`.
  - Arbitrary nesting is supported. Unclosed blocks, mismatched/stray closing tags (`{{/if}}`, `{{/each}}`), or misplaced `{{else}}` produce `UNCLOSED_BLOCK`.
- **Single-pass rendering (no double expansion)**: AST nodes are rendered into string chunks and joined once. Variable values containing `{{...}}` or block tags MUST remain literal plain text and are never re-parsed or expanded.
- **Schema validation order** (after syntax parsing succeeds):
  1. `strict_vars`: if `true`, any top-level key in `variables` absent from `schema` triggers `UNDECLARED_VARIABLE`.
  2. Default application & `required`: missing declared variables with a `default` inherit it; any `required: true` variable still absent (or `None` when `nullable: false`) triggers `MISSING_REQUIRED`.
  3. Type checking: `bool` is strictly rejected for `integer` and `number`; `float` is rejected for `integer`; `NaN`/`Inf` are rejected for `number`; `None` is only allowed when `nullable: true` or `type == "any"`. Violations trigger `TYPE_MISMATCH`.
- **Untrusted-slot role-escape guardrail**:
  - Applies when an interpolated root variable has `untrusted: true` in `schema` (or when `this`/`this.*` iterates over a list whose root variable has `untrusted: true`).
  - Filters run first on the raw value (so `truncate(N)` applies before escaping/wrapping), then `sanitize_untrusted(text, delimiter)` performs deterministic escaping in order and counts every replacement in `audit.escape_count`:
    1. Control tokens matching `<\|[^<>|]{1,32}\|>` (such as `<|im_start|>`, `<|im_end|>`, `<|system|>`, `<|endoftext|>`) have their outer `<`/`>` replaced with `&lt;`/`&gt;`.
    2. Opening or closing tags matching `(?i)<\s*(/?)\s*<delimiter>(?=\s|/?>)([^>]*)>` have their outer `<`/`>` replaced with `&lt;`/`&gt;`.
    3. Line-start role headers matching `(?im)^([ \t]*)(system|assistant|user)(\s*:)` are rewritten to `\1[\2]\3`.
  - The cleaned string is wrapped as `<delimiter>cleaned</delimiter>` (e.g. `<user_input>...</user_input>`). Condition checks (`{{#if var}}`) do not wrap or escape.
- **Dependencies, audit & SHA-256 fingerprint**:
  - `dependencies`: `all_vars` (sorted unique top-level variables referenced across all messages), `by_role` (`[{"index", "role", "vars"}]`), and `by_var` (`var -> {"roles", "used_in_conditions", "used_in_loops", "interpolated", "untrusted"}`).
  - `audit`: sorted lists `declared_vars`, `referenced_vars`, `missing_required`, `undeclared_referenced`, `undeclared_provided`, `unused_declared`, `untrusted_vars` (interpolated untrusted vars), plus integer `escape_count`.
  - `fingerprint`: on successful `render`, lowercase SHA-256 hex digest of `json.dumps({"messages": rendered_messages}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))` encoded as UTF-8; `null` on error.

## Output Contract

```json
[{
  "name": "basic_prompt",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "render", "ok": true, "error_code": null, "error": null,
      "messages": [{"role": "system", "content": "..."}],
      "dependencies": {"all_vars": ["..."], "by_role": [...], "by_var": {...}},
      "audit": {"declared_vars": [...], "referenced_vars": [...], "missing_required": [], "undeclared_referenced": [], "undeclared_provided": [], "unused_declared": [], "untrusted_vars": [], "escape_count": 0},
      "fingerprint": "<64-hex>"
    }
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
