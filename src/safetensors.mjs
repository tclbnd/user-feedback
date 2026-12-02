import { createHash } from "node:crypto";

export class SafetensorsError extends Error {
  constructor(message) {
    super(message);
    this.name = "SafetensorsError";
  }
}

const MAX_HEADER_SIZE = 100_000_000;
const MAX_SAFE_BIGINT = BigInt(Number.MAX_SAFE_INTEGER);
const MIN_SAFE_BIGINT = BigInt(Number.MIN_SAFE_INTEGER);

const DTYPE_INFO = {
  F32: { bytes: 4, kind: "float" },
  F16: { bytes: 2, kind: "float" },
  BF16: { bytes: 2, kind: "float" },
  F8_E4M3: { bytes: 1, kind: "float" },
  F8_E5M2: { bytes: 1, kind: "float" },
  F64: { bytes: 8, kind: "float" },
  I8: { bytes: 1, kind: "int" },
  U8: { bytes: 1, kind: "int" },
  I16: { bytes: 2, kind: "int" },
  U16: { bytes: 2, kind: "int" },
  I32: { bytes: 4, kind: "int" },
  U32: { bytes: 4, kind: "int" },
  I64: { bytes: 8, kind: "int" },
  U64: { bytes: 8, kind: "int" },
  BOOL: { bytes: 1, kind: "bool" },
};

// ---------------------------------------------------------------------------
// Strict UTF-8 validation (Unicode 15 / WHATWG: rejects overlong encodings,
// surrogate code points and code points above U+10FFFF).
// ---------------------------------------------------------------------------
function assertValidUtf8(bytes) {
  let i = 0;
  const len = bytes.length;
  while (i < len) {
    const b0 = bytes[i];
    if (b0 <= 0x7f) {
      i += 1;
      continue;
    }
    let need;
    let firstMin = 0x80;
    let firstMax = 0xbf;
    if (b0 >= 0xc2 && b0 <= 0xdf) {
      need = 1;
    } else if (b0 === 0xe0) {
      need = 2;
      firstMin = 0xa0;
    } else if (b0 >= 0xe1 && b0 <= 0xec) {
      need = 2;
    } else if (b0 === 0xed) {
      need = 2;
      firstMax = 0x9f; // forbid U+D800..U+DFFF
    } else if (b0 >= 0xee && b0 <= 0xef) {
      need = 2;
    } else if (b0 === 0xf0) {
      need = 3;
      firstMin = 0x90;
    } else if (b0 >= 0xf1 && b0 <= 0xf3) {
      need = 3;
    } else if (b0 === 0xf4) {
      need = 3;
      firstMax = 0x8f; // forbid code points > U+10FFFF
    } else {
      throw new SafetensorsError(`Header is not valid UTF-8 (bad lead byte 0x${b0.toString(16)} at offset ${i})`);
    }
    if (i + need >= len) {
      throw new SafetensorsError(`Header is not valid UTF-8 (truncated sequence at offset ${i})`);
    }
    const b1 = bytes[i + 1];
    if (b1 < firstMin || b1 > firstMax) {
      throw new SafetensorsError(`Header is not valid UTF-8 (bad continuation byte at offset ${i + 1})`);
    }
    for (let k = 2; k <= need; k++) {
      const b = bytes[i + k];
      if (b < 0x80 || b > 0xbf) {
        throw new SafetensorsError(`Header is not valid UTF-8 (bad continuation byte at offset ${i + k})`);
      }
    }
    i += need + 1;
  }
}

// ---------------------------------------------------------------------------
// Strict recursive-descent JSON parser: full JSON grammar, no trailing data,
// duplicate keys rejected at every object level, lone surrogates rejected.
// ---------------------------------------------------------------------------
function parseStrictJSON(text) {
  let p = 0;
  const len = text.length;

  function skipWs() {
    while (p < len) {
      const c = text.charCodeAt(p);
      if (c === 0x20 || c === 0x09 || c === 0x0a || c === 0x0d) p += 1;
      else break;
    }
  }

  function parseValue() {
    skipWs();
    if (p >= len) throw new SafetensorsError("Invalid JSON: unexpected end of header");
    const c = text[p];
    if (c === "{") return parseObject();
    if (c === "[") return parseArray();
    if (c === '"') return parseString();
    if (c === "t") return parseLiteral("true", true);
    if (c === "f") return parseLiteral("false", false);
    if (c === "n") return parseLiteral("null", null);
    if (c === "-" || (c >= "0" && c <= "9")) return parseNumber();
    throw new SafetensorsError(`Invalid JSON token at offset ${p}`);
  }

  function parseLiteral(keyword, value) {
    if (text.startsWith(keyword, p)) {
      p += keyword.length;
      return value;
    }
    throw new SafetensorsError(`Invalid JSON literal at offset ${p}`);
  }

  function parseObject() {
    const out = {};
    const seen = new Set();
    p += 1; // {
    skipWs();
    if (text[p] === "}") {
      p += 1;
      return out;
    }
    while (true) {
      skipWs();
      if (text[p] !== '"') throw new SafetensorsError(`Invalid JSON object: expected string key at offset ${p}`);
      const key = parseString();
      if (seen.has(key)) throw new SafetensorsError(`Duplicate JSON object key "${key}" at offset ${p}`);
      seen.add(key);
      skipWs();
      if (text[p] !== ":") throw new SafetensorsError(`Invalid JSON object: expected ":" at offset ${p}`);
      p += 1;
      out[key] = parseValue();
      skipWs();
      const c = text[p];
      if (c === ",") {
        p += 1;
        continue;
      }
      if (c === "}") {
        p += 1;
        return out;
      }
      throw new SafetensorsError(`Invalid JSON object: expected "," or "}" at offset ${p}`);
    }
  }

  function parseArray() {
    const out = [];
    p += 1; // [
    skipWs();
    if (text[p] === "]") {
      p += 1;
      return out;
    }
    while (true) {
      out.push(parseValue());
      skipWs();
      const c = text[p];
      if (c === ",") {
        p += 1;
        continue;
      }
      if (c === "]") {
        p += 1;
        return out;
      }
      throw new SafetensorsError(`Invalid JSON array: expected "," or "]" at offset ${p}`);
    }
  }

  function parseHex4() {
    if (p + 4 > len) throw new SafetensorsError("Invalid JSON string: truncated unicode escape");
    let code = 0;
    for (let k = 0; k < 4; k++) {
      const h = text[p + k];
      let d;
      if (h >= "0" && h <= "9") d = h.charCodeAt(0) - 48;
      else if (h >= "a" && h <= "f") d = h.charCodeAt(0) - 87;
      else if (h >= "A" && h <= "F") d = h.charCodeAt(0) - 55;
      else throw new SafetensorsError(`Invalid JSON unicode escape at offset ${p}`);
      code = (code << 4) | d;
    }
    p += 4;
    return code;
  }

  function parseString() {
    p += 1; // opening quote
    const chunks = [];
    while (p < len) {
      const c = text[p];
      if (c === '"') {
        p += 1;
        return chunks.join("");
      }
      if (c === "\\") {
        p += 1;
        const e = text[p];
        switch (e) {
          case '"': chunks.push('"'); p += 1; break;
          case "\\": chunks.push("\\"); p += 1; break;
          case "/": chunks.push("/"); p += 1; break;
          case "b": chunks.push("\b"); p += 1; break;
          case "f": chunks.push("\f"); p += 1; break;
          case "n": chunks.push("\n"); p += 1; break;
          case "r": chunks.push("\r"); p += 1; break;
          case "t": chunks.push("\t"); p += 1; break;
          case "u": {
            p += 1;
            const code = parseHex4();
            if (code >= 0xd800 && code <= 0xdbff) {
              if (text[p] !== "\\" || text[p + 1] !== "u") {
                throw new SafetensorsError("Invalid JSON string: unpaired high surrogate");
              }
              p += 2;
              const low = parseHex4();
              if (low < 0xdc00 || low > 0xdfff) {
                throw new SafetensorsError("Invalid JSON string: bad low surrogate");
              }
              chunks.push(String.fromCodePoint(((code - 0xd800) << 10) + (low - 0xdc00) + 0x10000));
            } else if (code >= 0xdc00 && code <= 0xdfff) {
              throw new SafetensorsError("Invalid JSON string: unpaired low surrogate");
            } else {
              chunks.push(String.fromCodePoint(code));
            }
            break;
          }
          default:
            throw new SafetensorsError(`Invalid JSON string escape at offset ${p}`);
        }
      } else {
        const code = c.charCodeAt(0);
        if (code < 0x20) throw new SafetensorsError(`Invalid JSON string: unescaped control character at offset ${p}`);
        chunks.push(c);
        p += 1;
      }
    }
    throw new SafetensorsError("Invalid JSON string: unterminated");
  }

  function parseNumber() {
    const start = p;
    const re = /-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/y;
    re.lastIndex = p;
    const m = re.exec(text);
    if (!m || m.index !== p) throw new SafetensorsError(`Invalid JSON number at offset ${p}`);
    p = re.lastIndex;
    return Number(text.slice(start, p));
  }

  const root = parseValue();
  skipWs();
  if (p !== len) throw new SafetensorsError(`Trailing data after JSON header at offset ${p}`);
  return root;
}

// ---------------------------------------------------------------------------
// Low-precision float decoders. Every finite OCP FP8 / F16 / BF16 value is
// exactly representable in float32, so Math.fround pins the result.
// ---------------------------------------------------------------------------
function decodeF16(u16) {
  const sign = u16 & 0x8000 ? -1 : 1;
  const exp = (u16 >> 10) & 0x1f;
  const frac = u16 & 0x3ff;
  if (exp === 0) {
    if (frac === 0) return sign < 0 ? -0 : 0;
    return sign * Math.fround(2 ** -14 * (frac / 1024));
  }
  if (exp === 31) return frac === 0 ? sign * Infinity : NaN;
  return sign * Math.fround(2 ** (exp - 15) * (1 + frac / 1024));
}

function decodeBF16(u16, view) {
  view.setUint32(0, (u16 << 16) >>> 0, true);
  return view.getFloat32(0, true);
}

// OCP FP8 E4M3FN: bias 7, no infinities; only 0x7F/0xFF encode NaN.
function decodeF8E4M3(u8) {
  const sign = u8 & 0x80 ? -1 : 1;
  const exp = (u8 >> 3) & 0x0f;
  const mant = u8 & 0x07;
  if (exp === 0) {
    if (mant === 0) return sign < 0 ? -0 : 0;
    return sign * Math.fround(2 ** -6 * (mant / 8));
  }
  if (exp === 15 && mant === 7) return NaN;
  return sign * Math.fround(2 ** (exp - 7) * (1 + mant / 8));
}

// OCP FP8 E5M2: bias 15, IEEE-style reserved exponent (31): inf / NaN.
function decodeF8E5M2(u8) {
  const sign = u8 & 0x80 ? -1 : 1;
  const exp = (u8 >> 2) & 0x1f;
  const mant = u8 & 0x03;
  if (exp === 0) {
    if (mant === 0) return sign < 0 ? -0 : 0;
    return sign * Math.fround(2 ** -14 * (mant / 4));
  }
  if (exp === 31) return mant === 0 ? sign * Infinity : NaN;
  return sign * Math.fround(2 ** (exp - 15) * (1 + mant / 4));
}

// ---------------------------------------------------------------------------
// IEEE 802.3 CRC-32 (reflected poly 0xEDB88320, init/xorout 0xFFFFFFFF).
// ---------------------------------------------------------------------------
const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

class Crc32 {
  constructor() {
    this.crc = 0xffffffff;
  }
  updateByte(b) {
    this.crc = CRC_TABLE[(this.crc ^ b) & 0xff] ^ (this.crc >>> 8);
  }
  updateView(view, length) {
    for (let i = 0; i < length; i++) this.updateByte(view.getUint8(i));
  }
  hex() {
    return ((this.crc ^ 0xffffffff) >>> 0).toString(16).padStart(8, "0");
  }
}

function previewFloat(x) {
  if (Number.isNaN(x)) return "NaN";
  if (x === Infinity) return "Infinity";
  if (x === -Infinity) return "-Infinity";
  if (Object.is(x, -0)) return "-0";
  return x;
}

// Encode a JS number as canonical LE float32 bits for f32_crc32.
function f32Bits(view, x) {
  if (Number.isNaN(x)) return 0x7fc00000; // canonical qNaN
  view.setFloat32(0, x, true); // -0 naturally yields 0x80000000
  return view.getUint32(0, true);
}

function makeReaders() {
  const bf16Scratch = new DataView(new ArrayBuffer(4));
  return {
    F32: (dv, i) => dv.getFloat32(i * 4, true),
    F64: (dv, i) => dv.getFloat64(i * 8, true),
    F16: (dv, i) => decodeF16(dv.getUint16(i * 2, true)),
    BF16: (dv, i) => decodeBF16(dv.getUint16(i * 2, true), bf16Scratch),
    F8_E4M3: (dv, i) => decodeF8E4M3(dv.getUint8(i)),
    F8_E5M2: (dv, i) => decodeF8E5M2(dv.getUint8(i)),
    I8: (dv, i) => dv.getInt8(i),
    U8: (dv, i) => dv.getUint8(i),
    I16: (dv, i) => dv.getInt16(i * 2, true),
    U16: (dv, i) => dv.getUint16(i * 2, true),
    I32: (dv, i) => dv.getInt32(i * 4, true),
    U32: (dv, i) => dv.getUint32(i * 4, true),
    I64: (dv, i) => {
      const big = dv.getBigInt64(i * 8, true);
      return big >= MIN_SAFE_BIGINT && big <= MAX_SAFE_BIGINT ? Number(big) : big;
    },
    U64: (dv, i) => {
      const big = dv.getBigUint64(i * 8, true);
      return big <= MAX_SAFE_BIGINT ? Number(big) : big;
    },
    BOOL: (dv, i, name) => {
      const b = dv.getUint8(i);
      if (b !== 0 && b !== 1) {
        throw new SafetensorsError(`BOOL tensor "${name}" contains invalid byte value ${b} at element ${i}`);
      }
      return b === 1;
    },
  };
}

export function inspectSafetensors(input, options = {}) {
  const buf = Buffer.isBuffer(input) ? input : Buffer.from(input);
  const previewLimit = options.previewLimit ?? 8;
  const readers = makeReaders();

  if (buf.length < 8) {
    throw new SafetensorsError("Input shorter than 8 bytes");
  }

  // -- Header length: u64 LE, strictly 1..100_000_000 and fully in-bounds.
  const headerSizeBig = buf.readBigUInt64LE(0);
  if (headerSizeBig < 1n || headerSizeBig > BigInt(MAX_HEADER_SIZE)) {
    throw new SafetensorsError(`Header size ${headerSizeBig} outside allowed range 1..${MAX_HEADER_SIZE}`);
  }
  if (8n + headerSizeBig > BigInt(buf.length)) {
    throw new SafetensorsError("Header length extends past end of buffer");
  }
  const headerSize = Number(headerSizeBig);
  const headerBytes = buf.subarray(8, 8 + headerSize);

  // -- Strict UTF-8 then strict JSON (object root, no duplicate keys / garbage).
  assertValidUtf8(headerBytes);
  const parsed = parseStrictJSON(headerBytes.toString("utf8"));
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new SafetensorsError("Safetensors header must be a JSON object");
  }

  // -- __metadata__: object whose values are all strings.
  let metadata = {};
  if (Object.prototype.hasOwnProperty.call(parsed, "__metadata__")) {
    const md = parsed.__metadata__;
    if (md === null || typeof md !== "object" || Array.isArray(md)) {
      throw new SafetensorsError('"__metadata__" must be a JSON object');
    }
    for (const [key, value] of Object.entries(md)) {
      if (typeof value !== "string") {
        throw new SafetensorsError(`"__metadata__" value for key "${key}" must be a string`);
      }
    }
    metadata = md;
  }

  const dataBuf = buf.subarray(8 + headerSize);
  const dataLen = dataBuf.length;
  const entries = [];

  // -- Per-tensor structural validation.
  for (const [name, info] of Object.entries(parsed)) {
    if (name === "__metadata__") continue;
    if (info === null || typeof info !== "object" || Array.isArray(info)) {
      throw new SafetensorsError(`Tensor "${name}" descriptor must be a JSON object`);
    }
    const { dtype, shape, data_offsets: offsets } = info;
    if (typeof dtype !== "string" || !Object.prototype.hasOwnProperty.call(DTYPE_INFO, dtype)) {
      throw new SafetensorsError(
        typeof dtype === "string"
          ? `Unsupported dtype "${dtype}" for tensor "${name}"`
          : `Tensor "${name}" is missing a string "dtype" field`,
      );
    }
    if (!Array.isArray(shape)) {
      throw new SafetensorsError(`Tensor "${name}" shape must be an array`);
    }
    let elementCount = 1;
    for (const dim of shape) {
      if (!Number.isSafeInteger(dim) || dim < 0) {
        throw new SafetensorsError(`Tensor "${name}" shape dimensions must be non-negative integers`);
      }
      elementCount *= dim;
      if (!Number.isSafeInteger(elementCount)) {
        throw new SafetensorsError(`Tensor "${name}" element count exceeds safe integer range`);
      }
    }
    if (!Array.isArray(offsets) || offsets.length !== 2) {
      throw new SafetensorsError(`Tensor "${name}" data_offsets must be a two-element array`);
    }
    const [begin, end] = offsets;
    if (!Number.isSafeInteger(begin) || !Number.isSafeInteger(end) || begin < 0 || end < 0 || begin > end) {
      throw new SafetensorsError(`Tensor "${name}" has invalid data_offsets ${JSON.stringify(offsets)}`);
    }
    if (end > dataLen) {
      throw new SafetensorsError(`Tensor "${name}" data_offsets extend past end of data buffer`);
    }
    const byteSize = DTYPE_INFO[dtype].bytes * elementCount;
    if (end - begin !== byteSize) {
      throw new SafetensorsError(
        `Tensor "${name}" byte span ${end - begin} does not match shape/dtype size ${byteSize}`,
      );
    }
    entries.push({ name, dtype, shape, elementCount, begin, end });
  }

  // -- Gap-free, non-overlapping full coverage of the data buffer.
  entries.sort((a, b) => a.begin - b.begin || a.end - b.end || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  let cursor = 0;
  for (const entry of entries) {
    if (entry.begin !== cursor) {
      throw new SafetensorsError(
        entry.begin < cursor
          ? `Tensor "${entry.name}" overlaps preceding tensor data`
          : `Gap of ${entry.begin - cursor} byte(s) before tensor "${entry.name}"`,
      );
    }
    cursor = entry.end;
  }
  if (cursor !== dataLen) {
    throw new SafetensorsError(`Trailing ${dataLen - cursor} byte(s) after tensor data`);
  }

  // -- Decode, hash and checksum each tensor.
  const f32Scratch = new DataView(new ArrayBuffer(4));
  const tensors = entries.map((entry) => {
    const { name, dtype, shape, elementCount, begin, end } = entry;
    const slice = dataBuf.subarray(begin, end);
    const dv = new DataView(slice.buffer, slice.byteOffset, slice.byteLength);
    const reader = readers[dtype];
    const kind = DTYPE_INFO[dtype].kind;

    const preview = [];
    for (let i = 0; i < Math.min(elementCount, previewLimit); i++) {
      const value = reader(dv, i, name);
      if (kind === "float") preview.push(previewFloat(value));
      else if (kind === "bool") preview.push(value);
      else preview.push(typeof value === "bigint" ? value.toString() : value);
    }

    const crc = new Crc32();
    const word = new DataView(new ArrayBuffer(4));
    for (let i = 0; i < elementCount; i++) {
      const value = reader(dv, i, name);
      const bits = f32Bits(
        word,
        kind === "bool" ? (value ? 1 : 0) : kind === "int" ? Number(value) : value,
      );
      word.setUint32(0, bits, true);
      crc.updateView(word, 4);
    }

    return {
      name,
      dtype,
      shape,
      element_count: elementCount,
      data_offsets: [begin, end],
      byte_size: slice.length,
      sha256_prefix: createHash("sha256").update(slice).digest("hex").slice(0, 16),
      preview,
      f32_crc32: crc.hex(),
    };
  });

  return {
    valid: true,
    header_size: headerSize,
    data_size: dataLen,
    metadata,
    tensor_count: tensors.length,
    tensors,
  };
}
