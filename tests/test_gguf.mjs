import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { GgufError, parseGguf } from "../src/gguf.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("parses basic F32/F16 fixture", () => {
  const buf = fs.readFileSync(path.join(ROOT, "fixtures", "tiny_f32.gguf"));
  const info = parseGguf(buf);
  assert.equal(info.valid, true);
  assert.equal(info.version, 3);
  assert.equal(info.architecture, "llama");
  assert.equal(info.kv_count, 3);
  assert.equal(info.tensor_count, 2);
  assert.equal(info.total_tensor_bytes, 160);
  assert.deepEqual(
    info.tensors.map((t) => [t.name, t.ggml_type, t.byte_size]),
    [
      ["token_embd.weight", "F32", 128],
      ["output_norm.weight", "F16", 32],
    ],
  );
  assert.deepEqual(info.tensors[0].preview_values, [-2, -1.875, -1.75, -1.625, -1.5, -1.375, -1.25, -1.125]);
  assert.deepEqual(info.tensors[1].preview_values, [0.5, 0.5625, 0.625, 0.6875, 0.75, 0.8125, 0.875, 0.9375]);
  for (const t of info.tensors) {
    assert.match(t.sha256_prefix, /^[0-9a-f]{16}$/);
    assert.match(t.dequant_crc32, /^[0-9a-f]{8}$/);
  }
});

test("rejects invalid magic header", () => {
  const bad = Buffer.from("NOTGGUF01234567890123456", "ascii");
  assert.throws(() => parseGguf(bad), GgufError);
});
