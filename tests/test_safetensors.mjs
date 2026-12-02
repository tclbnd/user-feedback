import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { inspectSafetensors } from "../src/safetensors.mjs";

const root = path.resolve(import.meta.dirname, "..");

test("inspects basic F32 fixture header and preview", () => {
  const buf = fs.readFileSync(path.join(root, "fixtures", "tiny_f32.safetensors"));
  const report = inspectSafetensors(buf);
  assert.equal(report.valid, true);
  assert.equal(report.tensor_count, 2);
  assert.deepEqual(report.metadata, { format: "pt" });
  assert.equal(report.tensors[0].name, "weight");
  assert.deepEqual(report.tensors[0].shape, [2, 2]);
  assert.deepEqual(report.tensors[0].preview, [0.5, -1.25, 2, -0.25]);
});

test("CLI exits with code 2 when no files are provided", () => {
  assert.throws(
    () => execFileSync(process.execPath, [path.join(root, "bin", "sf-inspect.mjs")], { stdio: "pipe" }),
    (err) => err.status === 2,
  );
});
