# schema2020

Zero-dependency Python 3.9 JSON Schema Draft 2020-12 validator for LLM structured outputs (Core & Validation specs).

## Layout

- `schema2020/__init__.py`, `schema2020/validator.py`: Exports `validate_instance`, `evaluate_case`, `SchemaError`.
- `schema_check.py`: CLI; `fixtures/`: JSON cases; `tests/test_schema2020.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B schema_check.py fixtures/basic_tool_call.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if every schema is valid and all instances pass, `1` on a schema/structure error or any invalid instance, `2` if no args.

Case object fields:
- `name` (optional, default stem), `schema` (Draft 2020-12 object or boolean), `registry` (optional `{uri: schema}` external resources), `instances` (`[{"id": str, "data": <json>}]`).

Supported Draft 2020-12 keywords:
- Core & refs: boolean schemas, `$id`, `$defs`, `$anchor`, `$dynamicAnchor`, `$ref` (coexisting with sibling keywords), `$dynamicRef` (outermost dynamic scope lookup), cyclic reference guard.
- Applicators & unevaluated: `allOf`, `anyOf`, `oneOf`, `not`, `if`/`then`/`else`, `dependentSchemas`, `prefixItems`, `items`, `contains` (`minContains`/`maxContains`), `properties`, `patternProperties`, `additionalProperties`, `propertyNames`, `unevaluatedProperties`, `unevaluatedItems` (annotations propagate from passing branches only).
- Validation: `type` (strict JSON types: booleans are not numbers/integers; whole floats like `1.0` are integers), `enum`, `const`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `multipleOf`, `minLength`, `maxLength`, `pattern`, `minItems`, `maxItems`, `uniqueItems` (strict JSON equality), `minProperties`, `maxProperties`, `required`, `dependentRequired`.

## Output Contract

```json
[{
  "name": "basic_tool_call", "schema_valid": true, "error": null, "total": 2, "valid_count": 1,
  "results": [
    {"id": "ok", "valid": true, "evaluated_properties": ["args", "tool"], "evaluated_items": null, "error": null},
    {"id": "bad", "valid": false, "evaluated_properties": null, "evaluated_items": null, "error": "<msg>"}
  ]
}]
```

- When `valid` is true: `evaluated_properties` is sorted evaluated keys for top-level objects (else `null`); `evaluated_items` is `true` or sorted evaluated indices for top-level arrays (else `null`).
- Invalid schema / cyclic `$ref`: `{"name": "...", "schema_valid": false, "error": "<msg>", "total": 0, "valid_count": 0, "results": []}`.
