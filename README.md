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
