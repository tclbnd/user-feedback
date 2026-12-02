import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { inspectSafetensors, SafetensorsError } from "../src/safetensors.mjs";

const root = path.resolve(import.meta.dirname, "..");
const mixedPath = path.join(root, "fixtures", "mixed_fp8.safetensors");
const tinyPath = path.join(root, "fixtures", "tiny_f32.safetensors");

// ---------------------------------------------------------------------------
// Test helpers
// ---------------------------------------------------------------------------
const DTYPE_BYTES = {
  F32: 4, F16: 2, BF16: 2, F8_E4M3: 1, F8_E5M2: 1, F64: 8,
  I8: 1, U8: 1, I16: 2, U16: 2, I32: 4, U32: 4, I64: 8, U64: 8, BOOL: 1,
};

function buildBuffer(headerObj, data) {
  const header = Buffer.from(JSON.stringify(headerObj), "utf8");
  const out = Buffer.alloc(8 + header.length + data.length);
  out.writeBigUInt64LE(BigInt(header.length), 0);
  header.copy(out, 8);
  data.copy(out, 8 + header.length);
  return out;
}

// Encode tensor values into a raw LE data buffer for one dtype.
function encodeValues(dtype, values) {
  const width = DTYPE_BYTES[dtype];
  const buf = Buffer.alloc(values.length * width);
  const dv = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  values.forEach((v, i) => {
    switch (dtype) {
      case "F32": dv.setFloat32(i * 4, v, true); break;
      case "F64": dv.setFloat64(i * 8, v, true); break;
      case "F16": dv.setUint16(i * 2, v, true); break;
      case "BF16": dv.setUint16(i * 2, v, true); break;
      case "F8_E4M3":
      case "F8_E5M2":
      case "I8":
      case "U8":
      case "BOOL": dv.setUint8(i, v); break;
      case "I16": dv.setInt16(i * 2, v, true); break;
      case "U16": dv.setUint16(i * 2, v, true); break;
      case "I32": dv.setInt32(i * 4, v, true); break;
      case "U32": dv.setUint32(i * 4, v, true); break;
      case "I64": dv.setBigInt64(i * 8, BigInt(v), true); break;
      case "U64": dv.setBigUint64(i * 8, BigInt(v), true); break;
      default: throw new Error(`unexpected dtype ${dtype}`);
    }
  });
  return buf;
}

function singleTensorHeader(dtype, shape, count, byteLen, offset = 0) {
  return { t: { dtype, shape, data_offsets: [offset, offset + byteLen] } };
}

// Independent reference CRC-32 (IEEE 802.3, poly 0xEDB88320).
function referenceCrc32(buf) {
  let crc = 0xffffffff;
  for (const byte of buf) {
    crc ^= byte;
    for (let k = 0; k < 8; k++) crc = crc & 1 ? 0xedb88320 ^ (crc >>> 1) : crc >>> 1;
  }
  return ((crc ^ 0xffffffff) >>> 0).toString(16).padStart(8, "0");
}

// LE float32 reference buffer from logical values (handles bigints for 64-bit ints).
function f32Reference(values) {
  const buf = Buffer.alloc(values.length * 4);
  values.forEach((v, i) => {
    const n = typeof v === "bigint" ? Number(v) : v;
    buf.writeFloatLE(Number.isNaN(n) ? NaN : n, i * 4);
  });
  return buf;
}

function expectError(buffer, fragment) {
  assert.throws(
    () => inspectSafetensors(buffer),
    (err) => err instanceof SafetensorsError && (fragment === undefined || err.message.includes(fragment)),
  );
}

// ---------------------------------------------------------------------------
// Fixture-level tests
// ---------------------------------------------------------------------------
test("inspects basic F32 fixture header and preview", () => {
  const buf = fs.readFileSync(tinyPath);
  const report = inspectSafetensors(buf);
  assert.equal(report.valid, true);
  assert.equal(report.tensor_count, 2);
  assert.deepEqual(report.metadata, { format: "pt" });
  assert.equal(report.tensors[0].name, "weight");
  assert.deepEqual(report.tensors[0].shape, [2, 2]);
  assert.deepEqual(report.tensors[0].preview, [0.5, -1.25, 2, -0.25]);
});

test("mixed fixture: full report layout, ordering and all dtypes", () => {
  const report = inspectSafetensors(fs.readFileSync(mixedPath));
  assert.equal(report.valid, true);
  assert.equal(report.header_size, 488);
  assert.equal(report.data_size, 52);
  assert.deepEqual(report.metadata, { format: "pt", quant: "fp8-mixed" });
  assert.equal(report.tensor_count, 7);
  assert.deepEqual(report.tensors.map((t) => t.name), [
    "fp8_e4m3", "fp8_e5m2", "half_w", "bf16_w", "empty_w", "flags", "ids",
  ]);
  // Gap-free contiguous offsets, empty tensor keeping its zero-length slot.
  assert.deepEqual(report.tensors.map((t) => t.data_offsets), [
    [0, 8], [8, 16], [16, 24], [24, 32], [32, 32], [32, 36], [36, 52],
  ]);
});

test("F8_E4M3 OCP decoding incl. NaN and signed zero", () => {
  const t = inspectSafetensors(fs.readFileSync(mixedPath)).tensors.find((x) => x.name === "fp8_e4m3");
  assert.equal(t.dtype, "F8_E4M3");
  assert.equal(t.byte_size, 8);
  assert.deepEqual(t.preview, [0, "-0", 2 ** -9, 2 ** -6, 1, 448, -448, "NaN"]);
});

test("F8_E5M2 OCP decoding incl. infinities and NaN", () => {
  const t = inspectSafetensors(fs.readFileSync(mixedPath)).tensors.find((x) => x.name === "fp8_e5m2");
  assert.deepEqual(t.preview, [0, "-0", 2 ** -16, 57344, "Infinity", "-Infinity", "NaN", -1]);
});

test("F16 IEEE 754 binary16 decoding", () => {
  const t = inspectSafetensors(fs.readFileSync(mixedPath)).tensors.find((x) => x.name === "half_w");
  assert.deepEqual(t.preview, [1, "-0", 2 ** -24, "Infinity"]);
});

test("BF16 decoding", () => {
  const t = inspectSafetensors(fs.readFileSync(mixedPath)).tensors.find((x) => x.name === "bf16_w");
  assert.deepEqual(t.preview, [1, -0.5, "-0", "NaN"]);
});

test("BOOL validation and decoding", () => {
  const t = inspectSafetensors(fs.readFileSync(mixedPath)).tensors.find((x) => x.name === "flags");
  assert.deepEqual(t.preview, [false, true, false, true]);
});

test("I64 safe numbers and decimal string beyond 2^53", () => {
  const t = inspectSafetensors(fs.readFileSync(mixedPath)).tensors.find((x) => x.name === "ids");
  assert.equal(t.preview[0], 42);
  assert.equal(t.preview[1], "9007199254740993");
  assert.equal(typeof t.preview[1], "string");
});

test("empty tensor yields empty preview and zero CRC", () => {
  const t = inspectSafetensors(fs.readFileSync(mixedPath)).tensors.find((x) => x.name === "empty_w");
  assert.equal(t.element_count, 0);
  assert.equal(t.byte_size, 0);
  assert.deepEqual(t.preview, []);
  assert.equal(t.f32_crc32, "00000000");
  assert.equal(t.sha256_prefix, "e3b0c44298fc1c14"); // sha256 of empty slice
});

test("f32_crc32 matches independent reference for every fixture tensor", () => {
  const logical = {
    fp8_e4m3: [0, -0, 2 ** -9, 2 ** -6, 1, 448, -448, NaN],
    fp8_e5m2: [0, -0, 2 ** -16, 57344, Infinity, -Infinity, NaN, -1],
    half_w: [1, -0, 2 ** -24, Infinity],
    bf16_w: [1, -0.5, -0, NaN],
    empty_w: [],
    flags: [0, 1, 0, 1],
    ids: [42, 9007199254740993n],
    weight: [0.5, -1.25, 2, -0.25],
    bias: [0, 1.5],
  };
  for (const file of [mixedPath, tinyPath]) {
    for (const t of inspectSafetensors(fs.readFileSync(file)).tensors) {
      assert.equal(t.f32_crc32, referenceCrc32(f32Reference(logical[t.name])), `crc of ${t.name}`);
      assert.match(t.f32_crc32, /^[0-9a-f]{8}$/);
    }
  }
});

test("sha256_prefix is first 16 lowercase hex chars of raw slice", () => {
  const t = inspectSafetensors(fs.readFileSync(mixedPath)).tensors.find((x) => x.name === "fp8_e4m3");
  const expected = createHash("sha256")
    .update(fs.readFileSync(mixedPath).subarray(8 + 488, 8 + 488 + 8))
    .digest("hex")
    .slice(0, 16);
  assert.equal(t.sha256_prefix, expected);
});

// ---------------------------------------------------------------------------
// Per-dtype decoder tests on synthetic tensors
// ---------------------------------------------------------------------------
test("F64 decode and float32 rounding in preview/CRC", () => {
  const values = [0, -0, 1.1, Number.MAX_SAFE_INTEGER];
  const data = encodeValues("F64", values);
  const report = inspectSafetensors(buildBuffer(singleTensorHeader("F64", [4], 4, data.length), data));
  assert.deepEqual(report.tensors[0].preview, [0, "-0", 1.1, Number.MAX_SAFE_INTEGER]);
  assert.equal(report.tensors[0].f32_crc32, referenceCrc32(f32Reference(values)));
});

test("integer dtypes decode with correct signedness", () => {
  const cases = [
    ["I8", [0, 1, -1, 127, -128]],
    ["U8", [0, 1, 255, 128]],
    ["I16", [0, -1, 32767, -32768]],
    ["U16", [0, 65535, 32768]],
    ["I32", [0, -1, 2147483647, -2147483648]],
    ["U32", [0, 4294967295, 2147483648]],
  ];
  for (const [dtype, values] of cases) {
    const data = encodeValues(dtype, values);
    const report = inspectSafetensors(buildBuffer(singleTensorHeader(dtype, [values.length], values.length, data.length), data));
    assert.deepEqual(report.tensors[0].preview, values, dtype);
    assert.equal(report.tensors[0].f32_crc32, referenceCrc32(f32Reference(values)), `${dtype} crc`);
  }
});

test("I64/U64 unsafe values surface as decimal strings and CRC still numeric", () => {
  const i64Vals = [-(2n ** 63n), 2n ** 63n - 1n];
  const u64Vals = [2n ** 64n - 1n, 2n ** 53n + 5n];
  const i64Data = encodeValues("I64", i64Vals);
  const u64Data = encodeValues("U64", u64Vals);
  const header = {
    a: { dtype: "I64", shape: [2], data_offsets: [0, 16] },
    b: { dtype: "U64", shape: [2], data_offsets: [16, 32] },
  };
  const report = inspectSafetensors(buildBuffer(header, Buffer.concat([i64Data, u64Data])));
  assert.deepEqual(report.tensors.find((t) => t.name === "a").preview, i64Vals.map(String));
  assert.deepEqual(report.tensors.find((t) => t.name === "b").preview, u64Vals.map(String));
  assert.equal(report.tensors.find((t) => t.name === "a").f32_crc32, referenceCrc32(f32Reference(i64Vals)));
  assert.equal(report.tensors.find((t) => t.name === "b").f32_crc32, referenceCrc32(f32Reference(u64Vals)));
});

test("U64 safe range values stay numbers", () => {
  const values = [0, 1, 2 ** 53 - 1];
  const data = encodeValues("U64", values);
  const report = inspectSafetensors(buildBuffer(singleTensorHeader("U64", [3], 3, data.length), data));
  assert.deepEqual(report.tensors[0].preview, values);
});

test("BOOL encoded as float32 0/1 in CRC", () => {
  const values = [1, 0, 1, 1, 0];
  const data = encodeValues("BOOL", values);
  const report = inspectSafetensors(buildBuffer(singleTensorHeader("BOOL", [5], 5, data.length), data));
  assert.deepEqual(report.tensors[0].preview, [true, false, true, true, false]);
  assert.equal(report.tensors[0].f32_crc32, referenceCrc32(f32Reference(values)));
});

test("0-D scalar tensor accepted", () => {
  const data = encodeValues("F32", [3.5]);
  const report = inspectSafetensors(buildBuffer(singleTensorHeader("F32", [], 1, data.length), data));
  assert.deepEqual(report.tensors[0].shape, []);
  assert.equal(report.tensors[0].element_count, 1);
  assert.deepEqual(report.tensors[0].preview, [3.5]);
});

test("FP8 boundary bit patterns decode per OCP spec", () => {
  // E4M3: max finite 0x7E=448, NaN 0x7F, subnormal min 0x01=2^-9, -NaN 0xFF
  const e4m3 = encodeValues("F8_E4M3", [0x7e, 0x7f, 0x01, 0xff, 0x80]);
  const r1 = inspectSafetensors(buildBuffer(singleTensorHeader("F8_E4M3", [5], 5, 5), e4m3));
  assert.deepEqual(r1.tensors[0].preview, [448, "NaN", 2 ** -9, "NaN", "-0"]);
  // E5M2: max finite 0x7B, +inf 0x7C, -inf 0xFC, NaN 0x7D, subnormal min 0x01
  const e5m2 = encodeValues("F8_E5M2", [0x7b, 0x7c, 0xfc, 0x7d, 0x01]);
  const r2 = inspectSafetensors(buildBuffer(singleTensorHeader("F8_E5M2", [5], 5, 5), e5m2));
  assert.deepEqual(r2.tensors[0].preview, [57344, "Infinity", "-Infinity", "NaN", 2 ** -16]);
});

test("F16 and BF16 special patterns", () => {
  const f16 = encodeValues("F16", [0x3c00, 0xbc00, 0x7c00, 0xfc00, 0x7e00, 0x0001]);
  const r1 = inspectSafetensors(buildBuffer(singleTensorHeader("F16", [6], 6, f16.length), f16));
  assert.deepEqual(r1.tensors[0].preview, [1, -1, "Infinity", "-Infinity", "NaN", 2 ** -24]);
  const bf16 = encodeValues("BF16", [0x3f80, 0xbf80, 0x7fc0, 0xffc0, 0x8000, 0x007f]);
  const r2 = inspectSafetensors(buildBuffer(singleTensorHeader("BF16", [6], 6, bf16.length), bf16));
  // 0x007f is the largest BF16 subnormal: 127 * 2^-133.
  assert.deepEqual(r2.tensors[0].preview, [1, -1, "NaN", "NaN", "-0", 127 * 2 ** -133]);
});

test("previewLimit truncates and zero disables preview", () => {
  const data = encodeValues("F32", [1, 2, 3, 4, 5]);
  const header = singleTensorHeader("F32", [5], 5, data.length);
  assert.equal(inspectSafetensors(buildBuffer(header, data), { previewLimit: 2 }).tensors[0].preview.length, 2);
  assert.deepEqual(inspectSafetensors(buildBuffer(header, data), { previewLimit: 0 }).tensors[0].preview, []);
});

// ---------------------------------------------------------------------------
// Validation failures
// ---------------------------------------------------------------------------
test("rejects input shorter than 8 bytes", () => {
  expectError(Buffer.from([1, 2, 3]), "shorter than 8");
});

test("rejects header size zero and above cap", () => {
  const zero = Buffer.alloc(16);
  expectError(zero, "outside allowed range");
  const big = Buffer.alloc(16);
  big.writeBigUInt64LE(BigInt(100_000_001), 0);
  expectError(big, "outside allowed range");
  // Exactly at the cap is within range, but buffer is too short -> bounds error.
  const atCap = Buffer.alloc(16);
  atCap.writeBigUInt64LE(BigInt(100_000_000), 0);
  expectError(atCap, "extends past end");
});

test("rejects truncated header and truncated data", () => {
  const data = encodeValues("F32", [1]);
  const full = buildBuffer(singleTensorHeader("F32", [1], 1, 4), data);
  const headerLen = Number(full.readBigUInt64LE(0));
  // Cutting into the header trips the in-bounds header check.
  expectError(full.subarray(0, 8 + headerLen - 3), "extends past end");
  // Header intact but last data byte missing trips the data bounds check.
  expectError(full.subarray(0, full.length - 1), "extend past end of data");
});

test("rejects trailing bytes after tensor data", () => {
  const data = Buffer.concat([encodeValues("F32", [1]), Buffer.from([0xff])]);
  expectError(buildBuffer(singleTensorHeader("F32", [1], 1, 4), data), "Trailing");
});

test("rejects gaps and overlapping tensors", () => {
  const data = encodeValues("F32", [1, 2, 3]);
  const gap = buildBuffer({ t: { dtype: "F32", shape: [1], data_offsets: [4, 8] } }, data);
  expectError(gap, "Gap");
  const overlap = buildBuffer({
    a: { dtype: "F32", shape: [2], data_offsets: [0, 8] },
    b: { dtype: "F32", shape: [2], data_offsets: [4, 12] },
  }, data);
  expectError(overlap, "overlaps");
});

test("rejects byte span not matching shape * dtype width", () => {
  const data = encodeValues("F16", [1, 2, 3]);
  expectError(
    buildBuffer({ t: { dtype: "F16", shape: [4], data_offsets: [0, 6] } }, data),
    "does not match",
  );
});

test("rejects unsupported dtype", () => {
  expectError(
    buildBuffer({ t: { dtype: "F4", shape: [1], data_offsets: [0, 1] } }, Buffer.alloc(1)),
    'Unsupported dtype "F4"',
  );
  expectError(
    buildBuffer({ t: { shape: [1], data_offsets: [0, 1] } }, Buffer.alloc(1)),
    'missing a string "dtype"',
  );
});

test("rejects invalid shape and data_offsets", () => {
  expectError(
    buildBuffer({ t: { dtype: "F32", shape: [-1], data_offsets: [0, 0] } }, Buffer.alloc(0)),
    "non-negative",
  );
  expectError(
    buildBuffer({ t: { dtype: "F32", shape: [1], data_offsets: [2, 1] } }, Buffer.alloc(4)),
    "invalid data_offsets",
  );
  expectError(
    buildBuffer({ t: { dtype: "F32", shape: [1], data_offsets: [0, 5] } }, Buffer.alloc(4)),
    "extend past end of data",
  );
});

test("rejects non-object header root", () => {
  const header = Buffer.from("[1,2]", "utf8");
  const buf = Buffer.alloc(8 + header.length);
  buf.writeBigUInt64LE(BigInt(header.length), 0);
  header.copy(buf, 8);
  expectError(buf, "must be a JSON object");
});

test("rejects malformed JSON and trailing garbage", () => {
  const bad = Buffer.from('{"t":}', "utf8");
  const buf1 = Buffer.alloc(8 + bad.length);
  buf1.writeBigUInt64LE(BigInt(bad.length), 0);
  bad.copy(buf1, 8);
  expectError(buf1, "Invalid JSON");

  const trailing = Buffer.from('{"a":1} junk', "utf8");
  const buf2 = Buffer.alloc(8 + trailing.length);
  buf2.writeBigUInt64LE(BigInt(trailing.length), 0);
  trailing.copy(buf2, 8);
  expectError(buf2, "Trailing data");
});

test("rejects duplicate JSON keys at top level and nested", () => {
  const dup = Buffer.from('{"a":{"dtype":"F32","shape":[],"data_offsets":[0,0]},"a":1}', "utf8");
  const buf1 = Buffer.alloc(8 + dup.length);
  buf1.writeBigUInt64LE(BigInt(dup.length), 0);
  dup.copy(buf1, 8);
  expectError(buf1, "Duplicate");

  const nested = Buffer.from('{"__metadata__":{"k":"x","k":"y"}}', "utf8");
  const buf2 = Buffer.alloc(8 + nested.length);
  buf2.writeBigUInt64LE(BigInt(nested.length), 0);
  nested.copy(buf2, 8);
  expectError(buf2, "Duplicate");
});

test("rejects invalid UTF-8: overlong, surrogate and truncated sequences", () => {
  const samples = [
    Buffer.from([0xc0, 0x80]), // overlong NUL
    Buffer.from([0xed, 0xa0, 0x80]), // U+D800 surrogate
    Buffer.from([0xf4, 0x90, 0x80, 0x80]), // > U+10FFFF
    Buffer.from([0xe4, 0xb8]), // truncated sequence
    Buffer.from([0xff]), // stray continuation/lead
  ];
  for (const sample of samples) {
    const buf = Buffer.alloc(8 + sample.length);
    buf.writeBigUInt64LE(BigInt(sample.length), 0);
    sample.copy(buf, 8);
    expectError(buf, "UTF-8");
  }
});

test("rejects bad __metadata__", () => {
  const notObj = Buffer.from('{"__metadata__":[]}', "utf8");
  const buf1 = Buffer.alloc(8 + notObj.length);
  buf1.writeBigUInt64LE(BigInt(notObj.length), 0);
  notObj.copy(buf1, 8);
  expectError(buf1, "must be a JSON object");

  const badVal = Buffer.from('{"__metadata__":{"k":1}}', "utf8");
  const buf2 = Buffer.alloc(8 + badVal.length);
  buf2.writeBigUInt64LE(BigInt(badVal.length), 0);
  badVal.copy(buf2, 8);
  expectError(buf2, "must be a string");
});

test("missing __metadata__ yields empty object", () => {
  const data = encodeValues("U8", [7]);
  const report = inspectSafetensors(buildBuffer(singleTensorHeader("U8", [1], 1, 1), data));
  assert.deepEqual(report.metadata, {});
});

test("rejects BOOL bytes other than 0/1", () => {
  const data = Buffer.from([0, 2]);
  expectError(buildBuffer(singleTensorHeader("BOOL", [2], 2, 2), data), "invalid byte value 2");
});

test("accepts Uint8Array input as well as Buffer", () => {
  const buf = fs.readFileSync(tinyPath);
  const report = inspectSafetensors(new Uint8Array(buf));
  assert.equal(report.valid, true);
  assert.equal(report.tensor_count, 2);
});

test("zero-data file with empty tensor set is valid", () => {
  const report = inspectSafetensors(buildBuffer({}, Buffer.alloc(0)));
  assert.equal(report.tensor_count, 0);
  assert.equal(report.data_size, 0);
  assert.deepEqual(report.tensors, []);
});

// ---------------------------------------------------------------------------
// CLI tests
// ---------------------------------------------------------------------------
test("CLI exits with code 2 when no files are provided", () => {
  assert.throws(
    () => execFileSync(process.execPath, [path.join(root, "bin", "sf-inspect.mjs")], { stdio: "pipe" }),
    (err) => err.status === 2,
  );
});

test("CLI exits 0 and emits valid JSON array for both fixtures", () => {
  const out = execFileSync(process.execPath, [
    path.join(root, "bin", "sf-inspect.mjs"),
    tinyPath,
    mixedPath,
  ], { encoding: "utf8" });
  const reports = JSON.parse(out);
  assert.equal(reports.length, 2);
  assert.equal(reports[0].valid, true);
  assert.equal(reports[0].file, tinyPath);
  assert.equal(reports[1].valid, true);
  assert.equal(reports[1].tensor_count, 7);
});

test("CLI honors --preview and exits 1 on invalid file", () => {
  const out = execFileSync(process.execPath, [
    path.join(root, "bin", "sf-inspect.mjs"),
    "--preview", "1",
    mixedPath,
  ], { encoding: "utf8" });
  const report = JSON.parse(out)[0];
  assert.equal(report.tensors[0].preview.length, 1);

  const tmpDir = fs.mkdtempSync(path.join(process.env.TMPDIR || "/tmp", "sfw-"));
  const badPath = path.join(tmpDir, "bad.safetensors");
  fs.writeFileSync(badPath, Buffer.from([0, 0, 0, 0, 0, 0, 0, 0]));
  assert.throws(
    () => execFileSync(process.execPath, [path.join(root, "bin", "sf-inspect.mjs"), badPath], { stdio: "pipe" }),
    (err) => err.status === 1 && JSON.parse(err.stdout.toString())[0].valid === false,
  );
});
