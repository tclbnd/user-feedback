# ometric

Zero-dependency Python 3.9 OpenMetrics 1.0 text exposition parser and metric family semantic validator.

## CLI & Input JSON

```bash
python3 -B ometric_check.py fixtures/basic_openmetrics.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout` (strict JSON with `allow_nan=False`); exits `0` if all cases have valid schemas, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `parse`: `{"op": "parse", "text": str}`. Parses and validates an OpenMetrics 1.0 exposition payload. Format/semantic violations do NOT fail case schema; they return `{"op": "parse", "ok": false, "error_code": str, "error": str, "families": []}`.

Schema violations (non-dict case, non-list `operations`, unknown `op`, non-string `text`) return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## OpenMetrics 1.0 Rules Summary

- Accepts OpenMetrics 1.0 text exposition, including `TYPE`, `HELP` and `UNIT` metadata and a final `# EOF`.
- Family types: `counter`, `gauge`, `histogram`, `summary`, `stateset`, `info`, `gaugehistogram`, `unknown`.
- Samples have a metric name, optional labels, numeric value and optional finite timestamp.
- Applies family semantics for counters, histograms, statesets and info metrics.

### Enforced grammar and framing

- Every line must end with LF (CR/CRLF is `INVALID_LINE_ENDING`) and the payload must end with a trailing newline; the last non-empty line must be exactly `# EOF`, with anything after it reported as `TRAILING_AFTER_EOF` and a missing marker as `MISSING_EOF`.
- Metric names follow `[A-Za-z_:][A-Za-z0-9_:]*`; label names follow `[A-Za-z_][A-Za-z0-9_]*` (no colons). Blank lines are permitted; generic comments and unknown directives are rejected as `SYNTAX_ERROR`.
- Label sets are fully parsed: `\\`, `\"` and `\n` are the only accepted escapes (anything else is `INVALID_ESCAPE`), control characters are rejected, duplicate labels raise `DUPLICATE_LABEL`, and dangling commas / unterminated sets raise `SYNTAX_ERROR`. `# HELP` text uses the same escape rules.
- Values accept integers, `.5`/`1.` decimals and scientific notation, plus the special tokens `NaN`, `Inf`, `+Inf` and `-Inf`. Timestamps are non-negative millisecond integer digits (`INVALID_TIMESTAMP` otherwise) and must be strictly increasing for the same time series (sample name plus label set, label order ignored), otherwise `OUT_OF_ORDER_TIMESTAMP`.

### Enforced metadata and family semantics

- Each of `# TYPE`, `# HELP`, `# UNIT` may appear at most once per family (`DUPLICATE_METADATA`) and must precede any sample of that family (`METADATA_AFTER_SAMPLE`).
- `# UNIT` text must match the `[A-Za-z0-9_:-]+` ABNF and the family name must end in `_<unit>`; every sample's base name (after stripping type suffixes) must carry the same unit suffix, otherwise `UNIT_SUFFIX_MISMATCH`.
- Type-specific name suffixes are enforced (`INVALID_SUFFIX`): counters use `_total`/`_created` (Prometheus-style families declared with `_total` are tolerated), histograms use `_bucket`/`_sum`/`_count`/`_created`, gaugehistograms use `_bucket`/`_gsum`/`_gcount`/`_created`, summaries use `_sum`/`_count`/`_created` plus base-name points carrying a `quantile` label, and info uses `_info`.
- Counter `_total` values must not be negative (`NEGATIVE_COUNTER`; `NaN` is allowed). Stateset samples must carry the family-named label and be exactly `0` or `1` (`INVALID_STATESET`); info values must be exactly `1` (`INVALID_INFO`).
- Histogram and gaugehistogram buckets must carry `le` (and non-bucket series must not); each label group needs a terminal `le="+Inf"` bucket (`MISSING_INF_BUCKET`), duplicate `le` values raise `DUPLICATE_BUCKET`, histogram bucket counts must be monotonically non-decreasing (`NON_MONOTONIC_BUCKET`), and the `_count`/`_gcount` value must equal the `+Inf` bucket count (`HISTOGRAM_COUNT_MISMATCH`, two NaNs count as equal). Gaugehistograms intentionally do not require monotonic buckets.

## Output Contract

- Report: `{"name":str,"valid":bool,"error":str|null,"results":[Result]}`; results follow operation order.
- Result: `{"op":"parse","ok":bool,"error_code":str|null,"error":str|null,"families":[Family]}`.
- Family: `{"name":str,"type":str,"help":str,"unit":str,"samples":[Sample]}`. Missing metadata uses type `"unknown"` and empty help/unit.
- Sample: `{"name":str,"labels":dict[str,str],"value":float|str,"timestamp":float|null}`. Missing labels and timestamp use `{}` and `null`.
- Families, samples and label keys retain encounter order. Nonfinite values use `"NaN"`, `"+Inf"` and `"-Inf"` in strict JSON.

## Error Codes

- Exposition: `INVALID_LINE_ENDING`, `MISSING_EOF`, `TRAILING_AFTER_EOF`, `SYNTAX_ERROR`, `INVALID_ESCAPE`.
- Metadata: `UNIT_SUFFIX_MISMATCH`, `DUPLICATE_METADATA`, `METADATA_AFTER_SAMPLE`.
- Samples: `DUPLICATE_LABEL`, `INVALID_TIMESTAMP`, `OUT_OF_ORDER_TIMESTAMP`, `INVALID_SUFFIX`, `NEGATIVE_COUNTER`.
- Families: `DUPLICATE_BUCKET`, `MISSING_INF_BUCKET`, `NON_MONOTONIC_BUCKET`, `HISTOGRAM_COUNT_MISMATCH`, `INVALID_STATESET`, `INVALID_INFO`.
