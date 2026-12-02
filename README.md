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
