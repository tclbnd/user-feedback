import crypto from "node:crypto";
import zlib from "node:zlib";

export class GgufError extends Error {
  constructor(message) {
    super(message);
    this.name = "GgufError";
  }
}

const DEFAULT_ALIGNMENT = 32;

const BASIC_KV_TYPES = {
  4: "UINT32",
  8: "STRING",
};

const BASIC_GGML_TYPES = {
  0: { name: "F32", elemSize: 4 },
  1: { name: "F16", elemSize: 2 },
};

function fp16ToF32(h) {
  const sign = (h >>> 15) & 1;
  const exp = (h >>> 10) & 0x1f;
  const mant = h & 0x3ff;
  let val;
  if (exp === 0) {
    val = mant === 0 ? 0 : mant * 2 ** -24;
  } else if (exp === 31) {
    val = mant === 0 ? Infinity : NaN;
  } else {
    val = (1 + mant / 1024) * 2 ** (exp - 15);
  }
  return Math.fround(sign ? -val : val);
}

function decodeBasicWeights(typeId, slice, elemCount) {
  const view = new DataView(slice.buffer, slice.byteOffset, slice.byteLength);
  const out = new Float32Array(elemCount);
  if (typeId === 0) {
    for (let i = 0; i < elemCount; i++) out[i] = view.getFloat32(i * 4, true);
    return out;
  }
  for (let i = 0; i < elemCount; i++) out[i] = fp16ToF32(view.getUint16(i * 2, true));
  return out;
}

function summarizeWeights(values) {
  const rawBytes = new Uint8Array(values.length * 4);
  const outView = new DataView(rawBytes.buffer);
  const preview = [];
  for (let i = 0; i < values.length; i++) {
    const f = Math.fround(values[i]);
    const norm = f === 0 ? 0 : f;
    outView.setFloat32(i * 4, norm, true);
    if (i < 8) {
      const r = Number(norm.toFixed(4));
      preview.push(r === 0 ? 0 : r);
    }
  }
  const crc = (zlib.crc32(rawBytes) >>> 0).toString(16).padStart(8, "0");
  return { preview_values: preview, dequant_crc32: crc };
}

function toBytes(input) {
  if (input instanceof Uint8Array) return input;
  if (input instanceof ArrayBuffer) return new Uint8Array(input);
  if (ArrayBuffer.isView(input)) return new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
  throw new GgufError("Input must be a Buffer, Uint8Array, or ArrayBuffer");
}

class BinaryReader {
  constructor(bytes) {
    this.bytes = bytes;
    this.view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    this.pos = 0;
  }

  u32() {
    const val = this.view.getUint32(this.pos, true);
    this.pos += 4;
    return val;
  }

  u64() {
    const val = this.view.getBigUint64(this.pos, true);
    this.pos += 8;
    return Number(val);
  }

  string() {
    const len = this.u64();
    const slice = this.bytes.subarray(this.pos, this.pos + len);
    this.pos += len;
    return Buffer.from(slice).toString("utf8");
  }
}

export function parseGguf(input) {
  const bytes = toBytes(input);
  if (bytes.byteLength < 24) {
    throw new GgufError("File too small for GGUF header");
  }
  if (bytes[0] !== 0x47 || bytes[1] !== 0x47 || bytes[2] !== 0x55 || bytes[3] !== 0x46) {
    throw new GgufError("Invalid GGUF magic header");
  }

  const reader = new BinaryReader(bytes);
  reader.pos = 4;

  const version = reader.u32();
  if (version < 1) {
    throw new GgufError(`Unsupported GGUF version: ${version}`);
  }
  const tensorCount = reader.u64();
  const kvCount = reader.u64();

  const metadata = {};
  for (let i = 0; i < kvCount; i++) {
    const key = reader.string();
    const typeId = reader.u32();
    const typeName = BASIC_KV_TYPES[typeId];
    if (!typeName) {
      throw new GgufError(`Unsupported metadata value type: ${typeId}`);
    }
    const value = typeId === 4 ? reader.u32() : reader.string();
    metadata[key] = { type: typeName, value };
  }

  const rawTensors = [];
  for (let i = 0; i < tensorCount; i++) {
    const name = reader.string();
    const nDims = reader.u32();
    const dimensions = [];
    let elementCount = 1;
    for (let d = 0; d < nDims; d++) {
      const dim = reader.u64();
      dimensions.push(dim);
      elementCount *= dim;
    }
    const typeId = reader.u32();
    const typeInfo = BASIC_GGML_TYPES[typeId];
    if (!typeInfo) {
      throw new GgufError(`Unsupported ggml_type: ${typeId}`);
    }
    const byteSize = elementCount * typeInfo.elemSize;
    const offset = reader.u64();
    rawTensors.push({
      name,
      dimensions,
      typeId,
      typeName: typeInfo.name,
      elementCount,
      byteSize,
      offset,
    });
  }

  const dataOffset = reader.pos;
  const tensors = [];
  let totalTensorBytes = 0;

  for (const t of rawTensors) {
    const absOffset = dataOffset + t.offset;
    const slice = bytes.subarray(absOffset, absOffset + t.byteSize);
    const sha256Prefix = crypto.createHash("sha256").update(slice).digest("hex").slice(0, 16);
    const deq = summarizeWeights(decodeBasicWeights(t.typeId, slice, t.elementCount));
    totalTensorBytes += t.byteSize;
    tensors.push({
      name: t.name,
      dimensions: t.dimensions,
      ggml_type: t.typeName,
      element_count: t.elementCount,
      byte_size: t.byteSize,
      offset: t.offset,
      abs_offset: absOffset,
      sha256_prefix: sha256Prefix,
      preview_values: deq.preview_values,
      dequant_crc32: deq.dequant_crc32,
    });
  }

  const archEntry = metadata["general.architecture"];
  const architecture = archEntry && archEntry.type === "STRING" ? archEntry.value : null;

  return {
    valid: true,
    version,
    architecture,
    alignment: DEFAULT_ALIGNMENT,
    data_offset: dataOffset,
    kv_count: kvCount,
    metadata,
    tensor_count: tensorCount,
    tensors,
    total_tensor_bytes: totalTensorBytes,
  };
}
