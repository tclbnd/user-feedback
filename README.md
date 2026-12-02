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

- Filters: `eq`/`ne`/`co`/`sw`/`ew`/`pr`/`gt`/`ge`/`lt`/`le`, `not (...)` > `and` > `or`, `(...)`, `valuePath` (`attr[valFilter]`), case-insensitive names/ops, default case-insensitive strings (unless `caseExact: true`), DateTime ordering, Schema URN prefixes. Ordering ops on boolean/null fail with `invalidFilter`.
- `PatchOp`: requires `urn:ietf:params:scim:api:messages:2.0:PatchOp` in `schemas` and non-empty `Operations` (`add`/`replace`/`remove`). Atomic execution: any error leaves `resource` untouched and sets `scimType` (`invalidSyntax`, `invalidPath`, `invalidFilter`, `invalidValue`, `noTarget`, `tooMany`, `mutability`).
- `id` and `meta` are always `readOnly`. Modifying `readOnly`, modifying/removing populated `immutable`, or removing `required` attributes fails with `mutability`.
- `remove` requires `path` (`noTarget`); `valuePath` with 0 matches fails (`noTarget`); `replace` on a `valuePath` without `subAttr` matching >1 items fails (`tooMany`); `remove` on a `valuePath` removes matches (unassigning emptied arrays) or sub-attributes. Setting `primary: true` clears siblings; extension URN writes register the URN in `schemas`; `add` deduplicates multi-valued arrays.

## Output Contract

```json
[{
  "name": "basic_replace", "valid": true, "scimType": null, "error": null,
  "resource": { "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"], "id": "u1", "displayName": "Ada" },
  "filter_results": []
}]
```

- On failure: `valid: false`, `scimType`, non-empty `error`, untouched `resource`, `filter_results: []`.
