# uritempl

Zero-dependency Python 3.9 RFC 6570 URI Template (Level 1–4) parser, validator, and expansion engine.

## Layout

- `uritempl/__init__.py`, `uritempl/engine.py`: Exports `UriTemplate`, `TemplateError`, `expand`, `evaluate_case`.
  Internally: a scanner that splits literals from expressions (`_parse_template`), an
  expression/varspec parser with strict validation (`_parse_expression`, `_parse_varspec`),
  a per-expression level classifier (`_expression_level`), and the operator-driven
  expansion core (`_expand_scalar` / `_expand_list` / `_expand_map`).
- `uri_expand.py`: CLI entry point; `fixtures/`: JSON cases; `tests/test_uritempl.py`: `unittest` suite.

## Tests

```bash
python3 -B -m unittest discover -s tests -v
```

The suite covers every expansion example in RFC 6570 §3.2 (all eight operators,
lists/maps with and without explode, prefix truncation including Unicode code points),
encoding edge cases (mixed-case-free uppercase UTF-8 output, stray `%`, preserved
`%HH` and reserved characters), undefined-vs-empty semantics, level classification,
and rejection of malformed templates (nested braces, reserved operators, bad
var-names, bad prefix lengths, prefix+explode combos) plus CLI exit codes `0`/`1`/`2`.

## CLI & Input JSON

```bash
python3 -B uri_expand.py fixtures/basic_routes.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `variables` (optional `dict`, defaults to `{}`): shared template variable bindings. Values may be `null` (undefined), scalar (`str`, `bool` as `"true"`/`"false"`, finite `int`/`float` as decimal `str`), flat `list` of scalars/`null`, or flat `dict` of `str -> scalar|null`. Nested lists/dicts are rejected.
- `operations` (`list`):
  - `expand`: `{"op": "expand", "template": str, "variables"?: dict}`. Shallow-merges operation `variables` over case `variables` (explicit `null` undefines a variable).
  - `inspect`: `{"op": "inspect", "template": str}`. Parses and validates template syntax without expanding.
  - `expand_batch`: `{"op": "expand_batch", "template": str, "items": [dict]}`. Validates template syntax and expands it for each item shallow-merged over case `variables`.

## RFC 6570 Rules Summary

- **Operators**: default `""`, `+`, `#`, `.`, `/`, `;`, `?`, `&` per RFC 6570 Appendix A (`first`, `sep`, `named`, `ifemp`, `allow`). Reserved operators `=`, `,`, `!`, `@`, `|` and malformed expressions/variable names are rejected.
- **Levels (§1.2)**: Level 1 = pure literals or single-variable simple `{var}`; Level 2 = single-variable `+`/`#`; Level 3 = multi-variable lists or `.`/`/`/`;`/`?`/`&`; Level 4 = any `:max-length` (`1..9999`, no leading zero, Unicode code-point truncation before encoding, scalars only) or `*` explode modifier.
- **Undefined vs empty**: `null`, `[]`, all-`null` lists, `{}`, and all-`null` objects are undefined (omitted with no operator marker); `""` is defined and follows `named`/`ifemp` rules.
- **Encoding**: `unreserved` (`A-Za-z0-9-._~`) is never encoded; `U` encodes all non-`unreserved` bytes as uppercase `%XX`; `U+R` (`+`, `#`) and literals preserve `unreserved`, `reserved`, and valid `%HH`, encoding all other characters and stray `%` as uppercase UTF-8 `%XX`.

## Output Contract

```json
[{
  "name": "basic_routes",
  "valid": true,
  "error": null,
  "results": [
    {"op": "expand", "uri": "https://api.example.com/v1/users/alice", "level": 1, "variables": ["user"]},
    {"op": "inspect", "level": 1, "variables": ["user"], "expressions": [{"operator": "", "varspecs": [{"name": "user", "prefix": null, "explode": false}]}]},
    {"op": "expand_batch", "uris": ["https://api.example.com/v1/users/alice"], "level": 1, "variables": ["user"]}
  ]
}]
```

Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
