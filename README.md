# probdetail

Zero-dependency Python 3.9 RFC 9457 / RFC 7807 Problem Details for HTTP APIs validator, RFC 3986 URI resolver, extension guard, catalog localizer, and batch merger.

## Layout

- `probdetail/__init__.py`, `probdetail/uri_pointer.py`, `probdetail/problem.py`: Exports `ProblemError`, `STANDARD_MEMBERS`, `http_status_phrase`, `resolve_uri_reference`, `validate_json_pointer`, `select_locale`, `render_template`, `build_problem_headers`, `validate_problem`, `render_problem`, `merge_problems`, `evaluate_case`.
- `prob_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_problem.json`, `strict_rfc9457.json`); `tests/test_probdetail.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B prob_check.py fixtures/basic_problem.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases are valid, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `base_uri` (optional absolute URI `str` without fragment, inherited by operations unless overridden).
- `catalog` (optional `dict` mapping error type URI to `{"default_status"?: int, "default_locale": str, "locales": {tag: {"title": str, "detail"?: str}}}`, inherited by `render` operations unless overridden).
- `operations` (`list`):
  - `validate`: `{"op": "validate", "problem": dict, "base_uri"?: str, "extra_headers"?: dict}`.
  - `render`: `{"op": "render", "type"?: str, "status"?: int, "instance"?: str, "accept_language"?: str, "params"?: dict, "extensions"?: dict, "base_uri"?: str, "catalog"?: dict, "extra_headers"?: dict}`.
  - `merge`: `{"op": "merge", "problems": list[dict], "base_uri"?: str, "summary_type"?: str, "summary_title"?: str, "summary_status"?: int, "instance"?: str, "extra_headers"?: dict, "sub_headers"?: list[dict]}`.

Invalid cases return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## RFC 9457 & Related Rules Summary

- **Five standard members**:
  - `type`: Optional. When omitted, defaults to `"about:blank"`. When provided, must be a non-empty valid RFC 3986 URI-reference `str` (reject `null`, non-string, whitespace, control characters, non-ASCII, invalid `%XX` sequences, multiple `#`, or illegal characters `< > " { } | \ ^ \``). Relative references require `base_uri` and are resolved via RFC 3986 §5 (including dot-segment removal). Scheme and host are lowercased, percent-hex digits uppercased, and default ports (`http:80`, `https:443`) stripped. `ABOUT:blank` normalizes to `"about:blank"`.
  - `status`: Optional (when provided, must be a real `int`, rejecting `bool`, `float`, and numeric strings like `"404"`), strictly in `100..599`.
  - `title`: Optional non-empty `str` (non-whitespace). When normalized `type == "about:blank"`, `title` is omitted, and valid `status` is present, auto-populate the standard HTTP reason phrase (`413 -> "Content Too Large"`, `422 -> "Unprocessable Content"`, other standard codes from `http.HTTPStatus`, unknown 100–599 codes -> `f"HTTP {status}"`). RFC 9110 renames of `413`/`414`/`416`/`422` are applied regardless of the host Python version's legacy `http.HTTPStatus` wording.
  - `detail`: Optional `str` (must not be `null` or non-string when present).
  - `instance`: Optional non-empty valid RFC 3986 URI-reference `str`, resolved and normalized against `base_uri` with the same rules as `type`.
- **Extension members & override protection**:
  - Standard member names (`type`, `title`, `status`, `detail`, `instance`) must appear strictly in lowercase; case-variant keys such as `Status` or `TYPE` in `problem` or any case-insensitive collision with standard names inside `render.extensions` raise `ProblemError`.
  - Extension keys must match `^[A-Za-z][A-Za-z0-9_]*$`.
  - **`errors` extension**: When present, must be a non-empty `list` of `dict` objects. Each item must have non-empty `detail` (`str`) and at least one of `pointer` or `parameter`. `pointer` must satisfy RFC 6901 JSON Pointer syntax (`""` or starting with `/`, where every `~` is followed strictly by `0` or `1`). `parameter` must be a non-empty `str` with no whitespace or control characters. Optional `code` must be a non-empty `str`; optional `type`/`instance` must be valid URI-references (normalized with `base_uri`).
- **Catalog & `Accept-Language` localization (`render`)**:
  - Catalog keys are normalized against `base_uri` (duplicate normalized keys raise `ProblemError`). `default_locale` must exist in `locales`; each locale entry requires non-empty `title` (`str`) and optional `detail` (`str`).
  - `type` defaults to `"about:blank"`. For `"about:blank"` not present in catalog, `status` is required and `title` uses the standard HTTP reason phrase (with `resolved_language: "en"`). Otherwise `type` must exist in catalog.
  - `Accept-Language` negotiation follows RFC 9110 §12.4.2 (`qvalue` matches `0`, `0.[0-9]{0,3}`, `1`, or `1.0{0,3}`; invalid entries skipped) and RFC 4647 BCP 47 subtag-boundary matching (`R == "*"`, `L == R`, or `L.startswith(R + "-")`, case-insensitive; no partial subtag match like `zh-Ha` against `zh-Hans`). Specificity is the matched subtag count (`0` for `*`); highest specificity wins (max `q` on ties), so `q=0` overrides shorter ranges and `*`. Among locales with `q > 0`, select highest `(q, specificity, -index)`; if none qualify or header is absent/blank, fall back to `default_locale`.
  - **Safe template rendering**: Placeholders strictly match `{name}` where `name` matches `^[A-Za-z_][A-Za-z0-9_]*$`. `{{` and `}}` escape literal braces. Attribute access (`{a.b}`), indexing (`{a[0]}`), format specs (`{x:10}`), stray `{`/`}`, missing or `null` params, and non-scalar (`dict`/`list`) param values raise `ProblemError`. Booleans render as `"true"`/`"false"`. Single-pass scanning ensures substituted values containing `{other}` are never expanded again.
- **Response headers**:
  - Header names are normalized to Title-Kebab-Case (invalid HTTP token names raise `ProblemError`) and sorted alphabetically in output.
  - `Content-Type` is always forced to `"application/problem+json"`, overriding any incoming value.
  - Case-insensitive duplicate header keys and comma-separated values are merged and deduplicated in order (`Vary` tokens are case-insensitively deduplicated and normalized to Title-Kebab-Case). `render` always sets `Content-Language` to `resolved_language` and ensures `"Accept-Language"` appears in `Vary`.
- **Batch merging (`merge`)**:
  - Requires non-empty `problems` list; each sub-problem is validated and normalized first.
  - `summary_type` defaults to `"urn:problem:batch"` (normalized with `base_uri`); `summary_title` defaults to `"Multiple Problems Occurred"`.
  - When `summary_status` is omitted: if all present sub-problem statuses share one code, reuse it; else if any is `>= 500`, use `500`; otherwise use `400`.
  - Sub-problem `errors` items are flattened; a sub-problem without `errors` contributes `{"pointer": "", "detail": sub.detail or sub.title or sub.type, "type": sub.type}`. Merged `errors` are deduplicated in order by `(pointer, parameter, detail, code, type)`. Output problem includes `problem_count` and `detail: f"{len(errors)} error(s) across {len(problems)} problem(s)"`. Any `sub_headers` and `extra_headers` are merged and deduplicated with `Content-Type` locked to `"application/problem+json"`.

## Output Contract

```json
[{
  "name": "basic_problem",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "validate",
      "problem": {"type": "about:blank", "title": "Not Found", "status": 404},
      "headers": {"Content-Type": "application/problem+json"}
    },
    {
      "op": "render",
      "resolved_language": "en",
      "problem": {"type": "https://api.example.com/errors/out-of-credit", "title": "Insufficient credit", "status": 403, "detail": "Balance 30 is below cost 50."},
      "headers": {"Content-Language": "en", "Content-Type": "application/problem+json", "Vary": "Accept-Language"}
    }
  ]
}]
```
