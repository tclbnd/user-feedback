# ggufloader

Zero-dependency Node.js (ESM) GGUF v2/v3 inspector, validator, and weight dequantizer (`ggml/docs/gguf.md` & `ggml/src/ggml-quants.c`).

## Layout

- `src/gguf.mjs`: Exports `parseGguf(buffer)` and `GgufError`.
- `bin/inspect-gguf.mjs`: CLI inspecting `.gguf` files.
- `fixtures/`: Binary `.gguf` samples.
- `tests/test_gguf.mjs`: `node:test` suite.

## CLI

```bash
node bin/inspect-gguf.mjs <model.gguf> [model2.gguf ...]
```

Prints a JSON array (argument order) to `stdout`. Exits `0` if all valid, `1` if any fails, `2` if no args.

## Contract

`parseGguf(buffer)` follows GGUF v2/v3 (`ggml/docs/gguf.md` & `ggml/src/ggml-quants.c`) for metadata decoding, `ggml_type` sizing, alignment, tensor layout checks, and `float32` dequantization (float/integer tensors convert directly to `float32`; quantized tensors dequantize per `ggml-quants.c`). Malformed headers, unsupported versions, bad UTF-8, duplicate keys/names, invalid definitions, bad/overlapping layouts, or truncated inputs throw `GgufError`.

Valid report:

```json
{
  "file": "fixtures/tiny_f32.gguf",
  "valid": true,
  "version": 3,
  "architecture": "llama",
  "alignment": 32,
  "data_offset": 256,
  "kv_count": 3,
  "metadata": { "general.architecture": { "type": "STRING", "value": "llama" } },
  "tensor_count": 2,
  "tensors": [
    {
      "name": "token_embd.weight",
      "dimensions": [8, 4],
      "ggml_type": "F32",
      "element_count": 32,
      "byte_size": 128,
      "offset": 0,
      "abs_offset": 256,
      "sha256_prefix": "f0c64c2ca2c3b09d",
      "preview_values": [-2, -1.875, -1.75, -1.625, -1.5, -1.375, -1.25, -1.125],
      "dequant_crc32": "c75da5a1"
    }
  ],
  "total_tensor_bytes": 160
}
```

- `architecture`: `general.architecture` string, or `null`.
- `metadata`: `{ [key]: { type, value } }` (uppercase GGUF names). 64-bit ints use JS numbers when safe, else decimal strings; arrays with `length > 16` summarize as `{ length, sample }` (first 4).
- `tensors`: uppercase `ggml_type` (no `GGML_TYPE_`); `offset` relative to `data_offset`; `abs_offset` in file; `sha256_prefix` is first 16 hex chars of raw slice SHA-256.
- `preview_values`: first up to 8 dequantized `float32` values rounded to 4 decimals (`-0` -> `0`).
- `dequant_crc32`: 8-char lowercase hex IEEE 802.3 CRC-32 of all dequantized weights as little-endian `float32` (`-0` -> `+0`).
- Invalid report: `{ "file": "...", "valid": false, "error": "<message>" }`.
