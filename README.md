# funcbind

Zero-dependency Python 3.9 agent tool-call argument binding, server-injected context isolation, payload depth/byte limiting, and sensitive-field audit redaction engine.

## Layout

- `funcbind/__init__.py`, `funcbind/binder.py`, `funcbind/redact.py`: Exports `BindSchemaError`, `measure_payload`, `redact_payload`, `bind_tool_call`, `evaluate_batch`, `evaluate_case`.
- `funcbind_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_bind.json`, `strict_bind.json`); `tests/test_funcbind.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B funcbind_check.py fixtures/basic_bind.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given. All CLI output is strict standard JSON (`allow_nan=False`).

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (non-empty `list`):
  - `bind`: `{"op": "bind", "tool": ToolSpec, "raw_args": dict, "runtime_context"?: dict, "injection_policy"?: "reject" | "strip"}`. Default `injection_policy` is `"reject"`.
  - `batch_bind`: `{"op": "batch_bind", "tools": list[ToolSpec], "calls": list[{"call_id": str, "tool_name": str, "raw_args": dict, "runtime_context"?: dict, "injection_policy"?: str}]}`. Tool names in `tools` must be non-empty and unique. If a call references an unregistered `tool_name`, that call returns `ok: false` with error code `UNKNOWN_TOOL` without aborting the case.

Schema validation errors (non-dict case, empty `operations`, unknown `op`, invalid `injection_policy`, duplicate tool or parameter names, unsupported parameter `type`, `bool` or `< 1` for `max_depth`/`max_bytes`, `injected: true` combined with `default`, `default` violating its own param spec, invalid `redact_paths` rule, empty `enum`, non-dict `raw_args`/`runtime_context`) return `valid: false` with exit code `1`.

## ToolSpec & Binding Rules

- **ToolSpec**: `{"name": str, "params": list[ParamSpec], "allow_extra"?: bool (default false), "redact_paths"?: list[str | RedactRule], "max_depth"?: int (default 8), "max_bytes"?: int (default 65536)}`.
- **ParamSpec**:
  - `name` (unique non-empty `str`), `type` (`"string"`, `"integer"`, `"number"`, `"boolean"`, `"array"`, `"object"`, `"any"`).
  - `required` (`bool`; defaults to `true` when `injected: true`, otherwise `false`), `nullable` (`bool`, default `false`).
  - `default` (optional, forbidden when `injected: true`; must conform to the parameter's own type/nullable/enum/nested rules; deep-copied into bound output so mutable defaults never alias).
  - `injected` (`bool`, default `false`), `context_key` (optional non-empty `str`, defaults to `name`; allowed only when `injected: true`).
  - `enum` (optional non-empty `list`; matched with strict type equality so `True != 1` and `False != 0`).
  - `items` (optional nested schema dict for `array`), `properties` (optional mapping of field name to nested schema dict for `object`), `allow_extra` (optional `bool` for nested `object`, inherits parent tool's `allow_extra`).
- **Strict Types & Finite Numbers**:
  - `boolean` accepts only `bool`.
  - `integer` accepts only `int` excluding `bool` (rejects `float`, including `1.0`).
  - `number` accepts `int` or `float` excluding `bool`, and strictly rejects `NaN`, `Infinity`, and `-Infinity` (`NON_FINITE_NUMBER`).
  - `array`, `object`, and `any` recursively reject any nested non-finite float (`NON_FINITE_NUMBER`).
  - Nested `object` with `properties` enforces child `required`, fills child `default`, validates child types, and blocks undeclared child keys unless that object has `allow_extra: true`.
  - Nested `array` with `items` validates every element and reports dotted index paths (e.g. `tags.1` or `items.0.count`).
- **Server-Injected Context Isolation**:
  - Parameters with `injected: true` must come exclusively from `runtime_context[context_key]`.
  - If `raw_args` contains any key matching an `injected` parameter's `name` (even with value `null`), record an alert `{"code": "INJECTED_PARAM_OVERRIDE", "param": name, "policy": injection_policy}` (sorted by `param`):
    - Under `"reject"` (default): fail the call (`ok: false`) and emit error `{"code": "INJECTED_PARAM_OVERRIDE", "path": name, ...}`.
    - Under `"strip"`: drop the spoofed key from `raw_args`, keep the entry in `security_alerts`, and continue binding using `runtime_context[context_key]`.
  - If an `injected` parameter's `context_key` is missing from `runtime_context`: emit `MISSING_INJECTED_CONTEXT` when `required: true`; omit the parameter cleanly when `required: false`. Present injected values undergo full type/nullable/enum/nested validation.
- **Extra Parameters**: Non-injected keys in `raw_args` not declared in `params` are rejected with `UNKNOWN_PARAM` when `allow_extra: false`, or copied verbatim into `bound_args` when `allow_extra: true` (still subject to non-finite float, limit, and redaction checks).
- **Depth & UTF-8 Byte Limits**:
  - Depth definition: scalars (`str`/`int`/`float`/`bool`/`null`) have depth `0`; empty `[]`/`{}` have depth `1`; non-empty containers have `1 + max(depth(child))`.
  - Byte size is the UTF-8 byte length of compact JSON (`json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")`), or `null` if non-finite floats prevent serialization.
  - Check `raw_args` against `max_depth` (`MAX_DEPTH_EXCEEDED`) and `max_bytes` (`MAX_BYTES_EXCEEDED`); after binding succeeds, check final `bound_args` against `max_depth` and `max_bytes` as well. `metrics` reports final `bound_args` depth/bytes when binding produced a candidate payload, otherwise `raw_args` depth/bytes.
- **Audit Redaction (`audit_args`)**:
  - `redact_paths` entries may be a dotted path string (shorthand for `{"path": p, "mode": "mask", "mask": "***"}`) or an object `{"path": str, "mode"?: "mask" | "keep_last", "keep_last"?: int (default 4, >= 0), "mask"?: str (default "***")}`.
  - Path segments are separated by `.` (empty segments are invalid schema). Segment `*` matches all elements of a `list` or all keys of a `dict`; multiple wildcards and nested dotted segments are supported (e.g. `credentials.token`, `headers.*.authorization`, `batches.*.items.*.secret`). Missing paths or type-mismatched intermediates are skipped cleanly.
  - Redaction runs on a deep copy of `bound_args` and never mutates `bound_args`.
  - Rules apply in declaration order; once a concrete path (e.g. `headers.0.authorization`) is redacted, later rules do not overwrite it.
  - If the targeted value is `null`, keep `null` unchanged and omit it from `redacted_paths`. Otherwise: `"mask"` replaces the value with `mask`; `"keep_last"` replaces a `str` of length `> keep_last` (with `keep_last > 0`) with `mask + value[-keep_last:]`, and replaces shorter strings (`len <= keep_last`, `keep_last == 0`) or non-string values with `mask` so short secrets never leak.
  - `redacted_paths` lists all concretely modified paths in ascending lexicographical order.

## Output Contract

```json
[{
  "name": "basic_bind",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "bind",
      "tool_name": "search_docs",
      "ok": true,
      "errors": [],
      "security_alerts": [],
      "bound_args": {"query": "quota", "limit": 10, "tenant_id": "t-01"},
      "audit_args": {"query": "quota", "limit": 10, "tenant_id": "t-01"},
      "redacted_paths": [],
      "metrics": {"depth": 1, "bytes": 46}
    }
  ]
}]
```

Failed bind call: `ok: false`, `bound_args: null`, `audit_args: null`, `redacted_paths: []`, `errors` sorted by `(path, code)`.
Invalid case: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
