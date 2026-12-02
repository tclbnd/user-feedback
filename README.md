# sfweights

Zero-dependency Node.js (ESM) Safetensors binary inspector, layout validator, and low-precision weight decoder (HuggingFace Safetensors, IEEE 754 binary16/bfloat16, OCP FP8 E4M3/E5M2).

## Layout

- `src/safetensors.mjs`: Exports `inspectSafetensors(buffer, options)` and `SafetensorsError`.
- `bin/sf-inspect.mjs`: CLI inspecting `.safetensors` files.
- `fixtures/`: Binary `.safetensors` samples; `tests/test_safetensors.mjs`: `node:test` suite.

## CLI

```bash
node bin/sf-inspect.mjs [--preview N] <file.safetensors> [file2.safetensors ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all valid, `1` if any fails, `2` on invalid args. Default `N` is `8`.

## Contract

`inspectSafetensors(buffer, { previewLimit = 8 })` validates the 8-byte LE `u64` header size (`1..100_000_000`, in-bounds), strict UTF-8 JSON object header (no duplicate keys at any level, no trailing garbage, `__metadata__` values all strings), supported dtypes (`F32`, `F16`, `BF16`, `F8_E4M3`, `F8_E5M2`, `F64`, `I8`, `U8`, `I16`, `U16`, `I32`, `U32`, `I64`, `U64`, `BOOL`), valid `shape`/`data_offsets`, exact byte size (`prod(shape) * dtype_bytes`, allowing empty tensors and 0-D scalars), and gap-free non-overlapping full coverage of the data buffer (no truncation or extra trailing bytes). Violations throw `SafetensorsError`.

Valid report:

```json
{
  "file": "fixtures/tiny_f32.safetensors", "valid": true,
  "header_size": 88, "data_size": 16, "metadata": { "format": "pt" },
  "tensor_count": 1,
  "tensors": [{
    "name": "bias", "dtype": "F32", "shape": [4], "element_count": 4,
    "data_offsets": [0, 16], "byte_size": 16, "sha256_prefix": "0123456789abcdef",
    "preview": [0.5, -1.25, 0, 2], "f32_crc32": "a1b2c3d4"
  }]
}
```

- `metadata`: `__metadata__` map or `{}`; `tensors`: sorted by `(data_offsets[0], data_offsets[1], name)`.
- `sha256_prefix`: first 16 lowercase hex chars of raw tensor slice SHA-256.
- `preview`: first `previewLimit` decoded elements. Floats output exact `float32` numbers (`"-0"`, `"NaN"`, `"Infinity"`, `"-Infinity"` as strings); `I64`/`U64` use JS numbers when safe else decimal strings; `BOOL` requires `0`/`1` bytes and outputs `false`/`true`.
- `f32_crc32`: 8-char lowercase hex IEEE 802.3 CRC-32 of all elements as LE `float32` (canonical qNaN `0x7fc00000`, preserving `-0` as `0x80000000`; `BOOL` as `0.0`/`1.0`; empty -> `"00000000"`).
- Invalid report: `{ "file": "...", "valid": false, "error": "<message>" }`.
