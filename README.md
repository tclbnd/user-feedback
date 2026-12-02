# scimpatch

Zero-dependency Node.js (ESM) SCIM 2.0 filter evaluator and atomic `PatchOp` engine following RFC 7644 (§3.4.2.2, §3.5.2, §3.12).

## Layout

- `src/scim.mjs`: Exports `parseFilter`, `evaluateFilter`, `parsePath`, `applyPatch`, `evaluateCase`, `ScimError`.
- `bin/scim-apply.mjs`: CLI; `fixtures/`: JSON cases; `tests/test_scim.mjs`: `node:test` suite.

## CLI & Input JSON

```bash
node bin/scim-apply.mjs fixtures/basic_replace.json [more_cases.json ...]
```

Each JSON object takes optional `name` (default: stem), `resource` (SCIM object), optional `schema` (case-insensitive attr path -> `{"mutability"?, "required"?, "caseExact"?, "multiValued"?}`), optional `patch` (RFC 7644 `PatchOp`), and optional `filters` (filter strings evaluated on the resulting resource).
Prints a JSON array to `stdout`; exits `0` if all valid, `1` if any fails, `2` if no args.

## Protocol Contract

- **Filter parser/evaluator (RFC 7644 §3.4.2.2)**: recursive-descent parser over a tokenizer; precedence `not (...)` > `and` > `or`, with parentheses, case-insensitive attribute names/operators, and `valuePath` filters (`attr[valFilter]` / `attr[valFilter].subAttr`, including nested valuePaths). Operators `eq`/`ne`/`co`/`sw`/`ew`/`pr`/`gt`/`ge`/`lt`/`le` accept strings, numbers, booleans and `null`; string comparisons are case-insensitive unless the schema marks the attribute `caseExact: true`; `gt/ge/lt/le` order numbers and ISO-8601 DateTimes and raise `invalidFilter` on booleans/null or mismatched types. `ne` is the negation of `eq` (so it is true for absent attributes). Schema URN-prefixed paths (`urn:ietf:...:2.0:User:attr`, including digit-led URN version segments) resolve into the extension object keyed by the URN.
- **Path parser (RFC 7644 §3.5.2)**: `parsePath` returns `{uri, attr, subAttr, filter, tailSubAttr}` and accepts plain attributes, `attr.subAttr`, schema-URI-prefixed paths, and valuePaths with optional tail sub-attributes; malformed paths raise `invalidPath`, malformed embedded filters raise `invalidFilter`.
- **PatchOp**: requires `urn:ietf:params:scim:api:messages:2.0:PatchOp` in `schemas` and a non-empty `Operations` array of `add`/`replace`/`remove`. Every batch runs on a deep clone — any error leaves the caller's `resource` byte-for-byte untouched and reports an `scimType` of `invalidSyntax`, `invalidPath`, `invalidFilter`, `invalidValue`, `noTarget`, `tooMany` or `mutability`.
- **add**: singular missing attribute is created; a populated singular is replaced; multi-valued arrays append with deep-equality de-duplication; complex values merge sub-attributes; `add` through a valuePath updates the matched items; non-object no-path values raise `invalidValue`.
- **replace**: full attribute replacement, deep-merge for object-vs-object values (including no-path batches), sub-attribute replacement, and valuePath targeting. A valuePath matching zero items raises `noTarget`; a valuePath without a tail sub-attribute matching more than one item raises `tooMany`.
- **remove**: always requires a `path` (otherwise `noTarget`); removes plain attributes, sub-attributes, valuePath-matched array items (an emptied array is unassigned) or valuePath tail sub-attributes; zero matches or absent targets raise `noTarget`.
- **Mutability (RFC 7644 §3.12, §2.4)**: `id` and `meta` are always `readOnly`. Schema-declared `readOnly` attributes reject add/replace/remove; populated `immutable` attributes reject replacement/removal (an initial add is allowed, and an unpopulated immutable attribute may be removed); removing a populated `required` attribute fails. All violations surface as `mutability`.
- **Bookkeeping**: setting `primary: true` clears the flag only on sibling entries sharing the same `type` (RFC 7644 §2.4); writing an extension URN attribute registers that URN in `schemas`, and removing the last extension attribute unregisters it and deletes the empty extension object.

## Output Contract

```json
[{
  "name": "basic_replace", "valid": true, "scimType": null, "error": null,
  "resource": { "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"], "id": "u1", "displayName": "Ada" },
  "filter_results": []
}]
```

- On failure: `valid: false`, `scimType`, non-empty `error`, untouched `resource`, `filter_results: []`.
