# onnxgraph

Zero-dependency Python 3.9 ONNX (`.onnx`) Protobuf wire parser, graph topology validator, and external-weight auditor (`onnx/onnx.proto3`).

## Layout

- `onnxgraph/__init__.py`, `onnxgraph/auditor.py`: Exports `audit_model(path)` and `OnnxError`.
- `onnx_audit.py`: CLI; `fixtures/`: `.onnx` models & blobs; `tests/test_onnxgraph.py`: `unittest` suite.

## CLI

```bash
python3 -B onnx_audit.py <model.onnx> [model2.onnx ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all valid, `1` if any fails, `2` if no args.

## Contract

`audit_model(path)` parses binary `ModelProto`, `GraphProto`, `NodeProto`, `TensorProto`, `ValueInfoProto`, and `OperatorSetIdProto` per `onnx.proto3`, validates tensor storage (`raw_data`, packed/unpacked typed fields, `EXTERNAL`) across ONNX numeric types (`FLOAT`, `FLOAT16`, `BFLOAT16`, `INT64`, `INT32`, `UINT8`, `INT8`, etc.), checks DAG topology and SSA uniqueness (allowing `""` optional inputs/outputs), verifies `ir_version` and `opset_import`, and audits external weight paths and byte bounds relative to the model directory.

Valid report:

```json
{
  "file": "fixtures/basic_linear.onnx", "valid": true, "error": null,
  "ir_version": 8, "producer_name": "onnx-exporter",
  "opset_imports": [{"domain": "", "version": 17}], "graph_name": "basic_linear",
  "inputs": ["x"], "outputs": ["y"], "node_count": 2,
  "initializers": [{
    "name": "W", "data_type": "FLOAT", "dims": [2, 2],
    "element_count": 4, "byte_size": 16, "storage": "raw_data",
    "sha256_prefix": "0123456789abcdef"
  }],
  "external_weights": [], "issues": []
}
```

- `initializers`: graph order; `sha256_prefix` is first 16 lowercase hex chars of SHA-256 over canonical little-endian tensor bytes (`null` if invalid/unreadable).
- `external_weights`: `{name, location, offset, length, expected_bytes, safe, sha256_prefix}` for `EXTERNAL` tensors.
- `issues`: `{"code", "message"}` using `INVALID_IR_VERSION`, `INVALID_OPSET`, `DUPLICATE_INITIALIZER`, `INVALID_TENSOR`, `DUPLICATE_OUTPUT`, `UNDEFINED_INPUT`, `GRAPH_CYCLE`, `EXTERNAL_DATA_UNSAFE`, `EXTERNAL_DATA_BOUNDS`.
- Wire decode errors set `valid: false`, non-empty `error`, empty lists; audit violations set `valid: false`, `error: null`, non-empty `issues`.

## Validation rules (per `onnx/onnx.proto3`)

- **Optional references**: an empty string `""` in `NodeProto.input`/`output` is the ONNX encoding of an omitted optional value and is never treated as an undefined reference or duplicate output.
- **Tensor storage**: `TensorProto` is decoded from `raw_data` (field 9) and from the packed *and* unpacked typed fields `float_data` (4), `int32_data` (5), `int64_data` (7), `double_data` (10), `uint64_data` (11); packed dims (field 1, length-delimited varints) and unpacked dims are both accepted. The full numeric `DataType` table is supported, including `FLOAT16` (10) and `BFLOAT16` (16) patterns carried in `int32_data` (narrowed to canonical 2-byte LE) and `UINT8`/`INT8`/`BOOL` (2/3/9). `storage` reports the source field (`raw_data`, `float_data`, `int32_data`, `int64_data`, `double_data`, `uint64_data`, `string_data`, `external`, `invalid`).
- **Topology/SSA**: all producer names (graph inputs, initializers, node outputs) are collected before reference checking, so node order does not cause false `UNDEFINED_INPUT`; repeated producers / repeated output slots / repeated graph outputs raise `DUPLICATE_OUTPUT`; repeated initializer names raise `DUPLICATE_INITIALIZER`; a data-dependency DFS raises `GRAPH_CYCLE` (self-loops included).
- **Versions**: `ir_version` must be in `[1, 16]` and every `opset_import.version` in `[1, 32]` (generous windows covering the shipped IR 8/9 and opset 17/19 fixtures; `0` and sentinel values such as `999` are rejected as `INVALID_IR_VERSION` / `INVALID_OPSET`); a missing `opset_import` is `INVALID_OPSET`.
- **External weights**: `data_location = EXTERNAL` tensors resolve metadata from spec `external_data` (field 16 `ExternalData`: `location`=1, `offset`=2 varint, `length`=3 varint) and from the key/value field-13 encoding used by `fixtures/audit_ext_opt.onnx`. `location` must be a relative path that stays inside the model directory after normalization (absolute, drive-qualified, UNC, `..` escape and symlink escape all yield `EXTERNAL_DATA_UNSAFE`); `[offset, offset+length)` must fit the backing blob and cover the tensor's canonical byte size, otherwise `EXTERNAL_DATA_BOUNDS`. `safe` is true only when path, bounds and readability all pass; `sha256_prefix` hashes the canonical tensor bytes actually read.

## Tests

```bash
python3 -B -m unittest discover -s tests     # 58 unit tests, zero dependencies
python3 -B tests/test_onnxgraph.py            # also runnable as a script
```

The suite builds binary protobuf models with an in-test wire builder and covers every issue code, both packed/unpacked encodings, all requested dtype families, cycle/duplicate detection, version rejection, and external traversal/bounds cases (including the exact `fixtures/audit_ext_opt.onnx` CLI repro).
