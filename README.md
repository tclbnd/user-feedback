# cboragent

Zero-dependency Python 3.9 CBOR (RFC 8949) decoder, §4.2 Core Deterministic Encoding validator, and canonical re-encoder for Agent state snapshots.

## Layout

- `cboragent/__init__.py`, `cboragent/codec.py`: Exports `verify_cbor(data)`, `encode_deterministic(item)`, `evaluate_case(case)`, and `CborError`.
- `cbor_verify.py`: CLI; `fixtures/`: JSON snapshot cases; `tests/test_cboragent.py`: `unittest` suite.

## CLI

```bash
python3 -B cbor_verify.py <case.json> [case2.json ...]
```

Each JSON file is an object with `cbor_hex` (hex bytes) and optional `name` (defaults to stem). Prints a JSON array to `stdout`. Exits `0` if every case is `well_formed` and `deterministic`, `1` if any fails, `2` if no args.

## Contract

`verify_cbor(data)` decodes CBOR Major Types `0..7` (including IEEE 754 binary16/32/64 floats, tags, indefinite-length items, and strict UTF-8 text strings), validates **RFC 8949 §4.2 Core Deterministic Encoding** (shortest integer/length/tag arguments, no indefinite-length items, shortest lossless IEEE 754 float keeping `-0.0` distinct from `+0.0`, canonical NaN `0xf97e00`, unique map keys, and **bytewise lexicographic** map-key order per §4.2.1 — not length-first), and emits deterministic canonical bytes when no duplicate map keys exist. Integers (MT 0/1) and floats (MT 7) remain distinct types.

Valid report:

```json
{
  "name": "basic_state",
  "well_formed": true,
  "deterministic": true,
  "error": null,
  "violations": [],
  "input_bytes": 19,
  "canonical_bytes": 19,
  "canonical_hex": "a26161016162820203",
  "canonical_sha256": "...",
  "summary": {"root_type": "map", "item_count": 7, "max_depth": 2, "tags": []}
}
```

- `violations`: list of `{"code", "message"}` using codes `NON_MINIMAL_ARG`, `INDEFINITE_LENGTH`, `NON_MINIMAL_FLOAT`, `NON_CANONICAL_NAN`, `UNSORTED_MAP_KEYS`, `DUPLICATE_MAP_KEY`.
- Malformed CBOR (truncation, trailing bytes, reserved AI `28..30`, invalid `0xFF`/simple `<32`, invalid UTF-8, odd indefinite map) returns `well_formed: false`, `deterministic: false`, non-empty `error`, `canonical_hex: null`, `canonical_sha256: null`, `summary: null`.
- Well-formed input with `DUPLICATE_MAP_KEY` returns `canonical_bytes: 0`, `canonical_hex: null`, `canonical_sha256: null`.
