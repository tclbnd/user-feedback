// Full-format MessagePack codec: strict decoder/validator + minimal canonical encoder.
// Implements msgpack/msgpack spec.md (all format families) and the official
// Timestamp extension type -1 (timestamp 32/64/96). Zero runtime dependencies.
import crypto from "node:crypto";

export class MsgPackError extends Error {
  constructor(msg) {
    super(msg);
    this.name = "MsgPackError";
  }
}

const INT64_MIN = -(2n ** 63n);
const INT64_MAX = 2n ** 63n - 1n;
const UINT32_MAX = 0xffffffffn;
const UINT64_MAX = 2n ** 64n - 1n;
const TS64_MAX_SEC = 2n ** 34n - 1n;
const NS_MAX = 999_999_999n;

// ---------------------------------------------------------------------------
// UTF-8 helpers (strict: no replacement characters, no lone surrogates)
// ---------------------------------------------------------------------------

function decodeUtf8(raw) {
  let out = "";
  let i = 0;
  const end = raw.length;
  while (i < end) {
    const b0 = raw[i];
    if (b0 < 0x80) {
      out += String.fromCharCode(b0);
      i += 1;
      continue;
    }
    let cp;
    let need;
    if (b0 >= 0xc2 && b0 <= 0xdf) {
      need = 1;
      cp = b0 & 0x1f;
    } else if (b0 >= 0xe0 && b0 <= 0xef) {
      need = 2;
      cp = b0 & 0x0f;
    } else if (b0 >= 0xf0 && b0 <= 0xf4) {
      need = 3;
      cp = b0 & 0x07;
    } else {
      throw new MsgPackError("Invalid UTF-8: illegal leading byte 0x" + b0.toString(16));
    }
    if (i + need >= end) {
      throw new MsgPackError("Invalid UTF-8: truncated multi-byte sequence");
    }
    for (let k = 1; k <= need; k++) {
      const bk = raw[i + k];
      if ((bk & 0xc0) !== 0x80) {
        throw new MsgPackError("Invalid UTF-8: expected continuation byte");
      }
      cp = (cp << 6) | (bk & 0x3f);
    }
    if (need === 1) {
      if (cp < 0x80) throw new MsgPackError("Invalid UTF-8: overlong 2-byte sequence");
    } else if (need === 2) {
      if (cp < 0x800) throw new MsgPackError("Invalid UTF-8: overlong 3-byte sequence");
      if (cp >= 0xd800 && cp <= 0xdfff) {
        throw new MsgPackError("Invalid UTF-8: surrogate codepoint U+D800..U+DFFF");
      }
    } else {
      if (cp < 0x10000) throw new MsgPackError("Invalid UTF-8: overlong 4-byte sequence");
      if (cp > 0x10ffff) throw new MsgPackError("Invalid UTF-8: codepoint above U+10FFFF");
    }
    if (cp <= 0xffff) {
      out += String.fromCharCode(cp);
    } else {
      const v = cp - 0x10000;
      out += String.fromCharCode(0xd800 + (v >> 10), 0xdc00 + (v & 0x3ff));
    }
    i += need + 1;
  }
  return out;
}

function encodeUtf8(str) {
  const chunks = [];
  for (let i = 0; i < str.length; i++) {
    const code = str.charCodeAt(i);
    if (code < 0x80) {
      chunks.push(Buffer.from([code]));
    } else if (code < 0x800) {
      chunks.push(Buffer.from([0xc0 | (code >> 6), 0x80 | (code & 0x3f)]));
    } else if (code >= 0xd800 && code <= 0xdbff) {
      const next = str.charCodeAt(i + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) {
        throw new MsgPackError("Cannot encode string: unpaired UTF-16 high surrogate");
      }
      const cp = 0x10000 + ((code - 0xd800) << 10) + (next - 0xdc00);
      chunks.push(Buffer.from([
        0xf0 | (cp >> 18),
        0x80 | ((cp >> 12) & 0x3f),
        0x80 | ((cp >> 6) & 0x3f),
        0x80 | (cp & 0x3f),
      ]));
      i += 1;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      throw new MsgPackError("Cannot encode string: unpaired UTF-16 low surrogate");
    } else {
      chunks.push(Buffer.from([
        0xe0 | (code >> 12),
        0x80 | ((code >> 6) & 0x3f),
        0x80 | (code & 0x3f),
      ]));
    }
  }
  return Buffer.concat(chunks);
}

// ---------------------------------------------------------------------------
// Minimal wire-format primitives
// ---------------------------------------------------------------------------

function intMinimal(value) {
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value)) {
      throw new MsgPackError("Integer is not a safe JS integer; use BigInt or an $int decimal string");
    }
    value = BigInt(value);
  } else if (typeof value === "string") {
    if (!/^[+-]?\d+$/.test(value.trim())) {
      throw new MsgPackError("Invalid integer decimal string: " + value);
    }
    value = BigInt(value);
  }
  if (typeof value !== "bigint") {
    throw new MsgPackError("Expected integer (number, bigint, or decimal string)");
  }
  if (value < INT64_MIN || value > UINT64_MAX) {
    throw new MsgPackError("Integer outside the signed/unsigned 64-bit range");
  }
  if (value >= 0n) {
    if (value <= 0x7fn) return Buffer.from([Number(value)]);
    if (value <= 0xffn) return Buffer.from([0xcc, Number(value)]);
    if (value <= 0xffffn) {
      const b = Buffer.alloc(3); b[0] = 0xcd; b.writeUInt16BE(Number(value), 1); return b;
    }
    if (value <= UINT32_MAX) {
      const b = Buffer.alloc(5); b[0] = 0xce; b.writeUInt32BE(Number(value), 1); return b;
    }
    const b = Buffer.alloc(9); b[0] = 0xcf; b.writeBigUInt64BE(value, 1); return b;
  }
  if (value >= -32n) return Buffer.from([Number(value & 0xffn)]);
  if (value >= -0x80n) {
    const b = Buffer.alloc(2); b[0] = 0xd0; b.writeInt8(Number(value), 1); return b;
  }
  if (value >= -0x8000n) {
    const b = Buffer.alloc(3); b[0] = 0xd1; b.writeInt16BE(Number(value), 1); return b;
  }
  if (value >= -0x80000000n) {
    const b = Buffer.alloc(5); b[0] = 0xd2; b.writeInt32BE(Number(value), 1); return b;
  }
  const b = Buffer.alloc(9); b[0] = 0xd3; b.writeBigInt64BE(value, 1); return b;
}

function strMinimal(str) {
  const bytes = encodeUtf8(str);
  const n = bytes.length;
  if (n > 0xffffffff) throw new MsgPackError("String exceeds 2^32-1 bytes");
  if (n <= 31) return Buffer.concat([Buffer.from([0xa0 | n]), bytes]);
  if (n <= 0xff) return Buffer.concat([Buffer.from([0xd9, n]), bytes]);
  if (n <= 0xffff) {
    const h = Buffer.alloc(3); h[0] = 0xda; h.writeUInt16BE(n, 1);
    return Buffer.concat([h, bytes]);
  }
  const h = Buffer.alloc(5); h[0] = 0xdb; h.writeUInt32BE(n, 1);
  return Buffer.concat([h, bytes]);
}

function binMinimal(bytes) {
  const n = bytes.length;
  if (n > 0xffffffff) throw new MsgPackError("Binary exceeds 2^32-1 bytes");
  if (n <= 0xff) return Buffer.concat([Buffer.from([0xc4, n]), bytes]);
  if (n <= 0xffff) {
    const h = Buffer.alloc(3); h[0] = 0xc5; h.writeUInt16BE(n, 1);
    return Buffer.concat([h, bytes]);
  }
  const h = Buffer.alloc(5); h[0] = 0xc6; h.writeUInt32BE(n, 1);
  return Buffer.concat([h, bytes]);
}

function collectionHeader(kind, count) {
  const fix = kind === "array" ? 0x90 : 0x80;
  const w16 = kind === "array" ? 0xdc : 0xde;
  const w32 = kind === "array" ? 0xdd : 0xdf;
  if (count > 0xffffffff) throw new MsgPackError(kind + " exceeds 2^32-1 elements");
  if (count <= 15) return Buffer.from([fix | count]);
  if (count <= 0xffff) {
    const h = Buffer.alloc(3); h[0] = w16; h.writeUInt16BE(count, 1); return h;
  }
  const h = Buffer.alloc(5); h[0] = w32; h.writeUInt32BE(count, 1); return h;
}

function extMinimal(type, data) {
  if (!Number.isInteger(type) || type < -128 || type > 127) {
    throw new MsgPackError("Ext type must be a signed 8-bit integer");
  }
  const n = data.length;
  if (n > 0xffffffff) throw new MsgPackError("Ext payload exceeds 2^32-1 bytes");
  const typeByte = Buffer.from([type & 0xff]);
  if (n === 1) return Buffer.concat([Buffer.from([0xd4]), typeByte, data]);
  if (n === 2) return Buffer.concat([Buffer.from([0xd5]), typeByte, data]);
  if (n === 4) return Buffer.concat([Buffer.from([0xd6]), typeByte, data]);
  if (n === 8) return Buffer.concat([Buffer.from([0xd7]), typeByte, data]);
  if (n === 16) return Buffer.concat([Buffer.from([0xd8]), typeByte, data]);
  if (n <= 0xff) return Buffer.concat([Buffer.from([0xc7, n]), typeByte, data]);
  if (n <= 0xffff) {
    const h = Buffer.alloc(3); h[0] = 0xc8; h.writeUInt16BE(n, 1);
    return Buffer.concat([h, typeByte, data]);
  }
  const h = Buffer.alloc(5); h[0] = 0xc9; h.writeUInt32BE(n, 1);
  return Buffer.concat([h, typeByte, data]);
}

function timestampMinimal(sec, ns) {
  if (typeof sec === "number") {
    if (!Number.isSafeInteger(sec)) throw new MsgPackError("Timestamp seconds not a safe integer");
    sec = BigInt(sec);
  }
  if (typeof ns === "number") {
    if (!Number.isSafeInteger(ns)) throw new MsgPackError("Timestamp nanoseconds not an integer");
    ns = BigInt(ns);
  }
  if (typeof sec !== "bigint" || typeof ns !== "bigint") {
    throw new MsgPackError("Timestamp seconds/nanoseconds must be integers");
  }
  if (ns < 0n || ns > NS_MAX) {
    throw new MsgPackError("Timestamp nanoseconds must be in [0, 999999999]");
  }
  if (ns === 0n && sec >= 0n && sec <= UINT32_MAX) {
    const b = Buffer.alloc(6);
    b[0] = 0xd6; b[1] = 0xff;
    b.writeUInt32BE(Number(sec), 2);
    return b;
  }
  if (sec >= INT64_MIN && sec <= TS64_MAX_SEC) {
    // timestamp 64 packs ns in the top 30 bits and the *low 34 bits* of seconds
    // in the bottom 34. Masking seconds avoids BigInt sign-extension on
    // negative values; if the value cannot be represented this way it must
    // fall through to timestamp 96.
    const sec34 = sec & 0x3ffffffffn;
    const packed = (ns << 34n) | sec34;
    if (packed <= UINT64_MAX) {
      const b = Buffer.alloc(10);
      b[0] = 0xd7; b[1] = 0xff;
      b.writeBigUInt64BE(packed, 2);
      return b;
    }
  }
  if (sec >= INT64_MIN && sec <= INT64_MAX) {
    const b = Buffer.alloc(15);
    b[0] = 0xc7; b[1] = 0x0c; b[2] = 0xff;
    b.writeUInt32BE(Number(ns), 3);
    b.writeBigInt64BE(sec, 7);
    return b;
  }
  throw new MsgPackError("Timestamp seconds outside signed 64-bit range");
}

// Encode an internal decoded node (keeps float width and timestamp metadata).
function encodeNode(node) {
  switch (node.kind) {
    case "nil":
      return Buffer.from([0xc0]);
    case "bool":
      return Buffer.from([node.value ? 0xc3 : 0xc2]);
    case "int":
      return intMinimal(node.value);
    case "float": {
      if (node.width === 32) {
        const b = Buffer.alloc(5); b[0] = 0xca; b.writeFloatBE(node.value, 1); return b;
      }
      const b = Buffer.alloc(9); b[0] = 0xcb; b.writeDoubleBE(node.value, 1); return b;
    }
    case "str":
      return strMinimal(node.value);
    case "bin":
      return binMinimal(node.value);
    case "array":
      return Buffer.concat([
        collectionHeader("array", node.value.length),
        ...node.value.map(encodeNode),
      ]);
    case "map":
      return Buffer.concat([
        collectionHeader("map", node.value.length),
        ...node.value.flatMap(([k, v]) => [encodeNode(k), encodeNode(v)]),
      ]);
    case "ext":
      return extMinimal(node.type, node.value);
    case "timestamp":
      return timestampMinimal(node.seconds, node.nanoseconds);
    default:
      throw new MsgPackError("Unknown internal node kind: " + node.kind);
  }
}

// ---------------------------------------------------------------------------
// Public canonical encoder for the documented JSON-safe value representation
// ---------------------------------------------------------------------------

export function encodeMinimal(value) {
  return encodeNode(fromView(value));
}

function fromView(value) {
  if (value === null) return { kind: "nil" };
  if (value === undefined) throw new MsgPackError("undefined cannot be encoded");
  if (typeof value === "boolean") return { kind: "bool", value };
  if (typeof value === "bigint") return { kind: "int", value };
  if (typeof value === "number") {
    if (Number.isSafeInteger(value)) return { kind: "int", value: BigInt(value) };
    return { kind: "float", value, width: 64 }; // NaN / Infinity / non-integer -> float64
  }
  if (typeof value === "string") return { kind: "str", value };
  if (Buffer.isBuffer(value) || value instanceof Uint8Array) {
    return { kind: "bin", value: Buffer.isBuffer(value) ? value : Buffer.from(value) };
  }
  if (Array.isArray(value)) return { kind: "array", value: value.map(fromView) };
  if (typeof value === "object") {
    const keys = Object.keys(value);
    if (keys.length === 1) {
      const key = keys[0];
      if (key === "$int") return { kind: "int", value: toBigInt(value.$int) };
      if (key === "$float") {
        const f = value.$float;
        if (f === "NaN") return { kind: "float", value: NaN, width: 64 };
        if (f === "Infinity") return { kind: "float", value: Infinity, width: 64 };
        if (f === "-Infinity") return { kind: "float", value: -Infinity, width: 64 };
        throw new MsgPackError("Invalid $float token: " + f);
      }
      if (key === "$bin") {
        if (!/^[0-9a-fA-F]*$/.test(value.$bin) || value.$bin.length % 2 !== 0) {
          throw new MsgPackError("$bin requires an even-length hex string");
        }
        return { kind: "bin", value: Buffer.from(value.$bin, "hex") };
      }
      if (key === "$timestamp") {
        const t = value.$timestamp;
        return {
          kind: "timestamp",
          seconds: toBigInt(t.seconds),
          nanoseconds: toBigInt(t.nanoseconds),
        };
      }
    }
    if (keys.length === 2 && "$ext" in value && "hex" in value) {
      if (!/^[0-9a-fA-F]*$/.test(value.hex) || value.hex.length % 2 !== 0) {
        throw new MsgPackError("Ext hex must be an even-length hex string");
      }
      return { kind: "ext", type: value.$ext, value: Buffer.from(value.hex, "hex") };
    }
    if ("$map" in value && Array.isArray(value.$map)) {
      return { kind: "map", value: value.$map.map(([k, v]) => [fromView(k), fromView(v)]) };
    }
    throw new MsgPackError("Unrecognized value representation: " + JSON.stringify(keys));
  }
  throw new MsgPackError("Cannot encode value of type " + typeof value);
}

// Accept bigint, safe-integer number, decimal string, or a {"$int": "..."} view.
function toBigInt(v) {
  if (typeof v === "bigint") return v;
  if (typeof v === "number") {
    if (!Number.isSafeInteger(v)) throw new MsgPackError("Expected an integer value");
    return BigInt(v);
  }
  if (typeof v === "string") {
    if (!/^[+-]?\d+$/.test(v.trim())) {
      throw new MsgPackError("Invalid integer decimal string: " + v);
    }
    return BigInt(v);
  }
  if (v !== null && typeof v === "object" && Object.keys(v).length === 1 && "$int" in v) {
    return toBigInt(v.$int);
  }
  throw new MsgPackError("Expected integer, got " + String(v));
}

// ---------------------------------------------------------------------------
// Strict decoder / validator
// ---------------------------------------------------------------------------

export function auditMsgPack(input) {
  const buf = Buffer.isBuffer(input) ? input : Buffer.from(input);
  let pos = 0;
  const stats = {
    items: 0, ints: 0, floats: 0, strings: 0, bins: 0, exts: 0, timestamps: 0,
  };

  function need(n) {
    if (pos + n > buf.length) {
      throw new MsgPackError("Truncated payload: needed " + n + " byte(s) at offset " + pos);
    }
  }
  function take(n) {
    need(n);
    const slice = buf.subarray(pos, pos + n);
    pos += n;
    return slice;
  }
  function u8() { return take(1)[0]; }
  function u16() { return take(2).readUInt16BE(0); }
  function u32() { return take(4).readUInt32BE(0); }
  function readLength(width) {
    return width === 1 ? u8() : width === 2 ? u16() : u32();
  }

  function decodeExt(type, len) {
    const data = Buffer.from(take(len));
    if (type === -1) {
      stats.timestamps++;
      let seconds;
      let nanoseconds;
      let bits;
      if (len === 4) {
        bits = 32;
        seconds = BigInt(data.readUInt32BE(0));
        nanoseconds = 0n;
      } else if (len === 8) {
        bits = 64;
        const v64 = data.readBigUInt64BE(0);
        nanoseconds = v64 >> 34n;
        seconds = v64 & 0x3ffffffffn;
      } else if (len === 12) {
        bits = 96;
        nanoseconds = BigInt(data.readUInt32BE(0));
        seconds = data.readBigInt64BE(4);
      } else {
        throw new MsgPackError("Timestamp ext (-1) has invalid data length " + len + " (expected 4, 8, or 12)");
      }
      if (nanoseconds > NS_MAX) {
        throw new MsgPackError("Timestamp nanoseconds " + nanoseconds + " exceed 999999999");
      }
      return { kind: "timestamp", seconds, nanoseconds, bits };
    }
    stats.exts++;
    return { kind: "ext", type, value: data };
  }

  function decodeStr(n) {
    const raw = take(n);
    const text = decodeUtf8(raw);
    stats.strings++;
    return { kind: "str", value: text };
  }

  function decodeArray(n) {
    const items = new Array(n);
    for (let i = 0; i < n; i++) items[i] = decode();
    return { kind: "array", value: items };
  }

  function decodeMap(n) {
    const entries = new Array(n);
    const seen = new Set();
    for (let i = 0; i < n; i++) {
      const key = decode();
      const value = decode();
      // Duplicates are compared on minimal canonical key bytes, so keys that
      // differ only by non-minimal wire encoding are still rejected.
      const keyBytes = encodeNode(key);
      const digest = keyBytes.toString("binary");
      if (seen.has(digest)) {
        throw new MsgPackError("Duplicate map key at entry " + i + " (canonical bytes " + keyBytes.toString("hex") + ")");
      }
      seen.add(digest);
      entries[i] = [key, value];
    }
    return { kind: "map", value: entries };
  }

  function decode() {
    if (pos >= buf.length) throw new MsgPackError("Unexpected end of buffer");
    const b = u8();
    stats.items += 1;

    // Positive / negative fixint
    if (b <= 0x7f) { stats.ints++; return { kind: "int", value: BigInt(b) }; }
    if (b >= 0xe0) { stats.ints++; return { kind: "int", value: BigInt(b - 256) }; }

    // fixmap / fixarray / fixstr
    if ((b & 0xf0) === 0x80) return decodeMap(b & 0x0f);
    if ((b & 0xf0) === 0x90) return decodeArray(b & 0x0f);
    if ((b & 0xe0) === 0xa0) return decodeStr(b & 0x1f);

    switch (b) {
      case 0xc0:
        return { kind: "nil" };
      case 0xc1:
        throw new MsgPackError("Reserved format byte 0xC1 is never used in MessagePack");
      case 0xc2:
        return { kind: "bool", value: false };
      case 0xc3:
        return { kind: "bool", value: true };

      // Binaries
      case 0xc4:
      case 0xc5:
      case 0xc6: {
        const n = readLength(b === 0xc4 ? 1 : b === 0xc5 ? 2 : 4);
        stats.bins++;
        return { kind: "bin", value: Buffer.from(take(n)) };
      }

      // Extensions
      case 0xc7:
      case 0xc8:
      case 0xc9: {
        const n = readLength(b === 0xc7 ? 1 : b === 0xc8 ? 2 : 4);
        const type = take(1).readInt8(0);
        return decodeExt(type, n);
      }
      case 0xd4:
        return decodeExt(take(1).readInt8(0), 1);
      case 0xd5:
        return decodeExt(take(1).readInt8(0), 2);
      case 0xd6:
        return decodeExt(take(1).readInt8(0), 4);
      case 0xd7:
        return decodeExt(take(1).readInt8(0), 8);
      case 0xd8:
        return decodeExt(take(1).readInt8(0), 16);

      // Floats
      case 0xca: {
        stats.floats++;
        return { kind: "float", value: take(4).readFloatBE(0), width: 32 };
      }
      case 0xcb: {
        stats.floats++;
        return { kind: "float", value: take(8).readDoubleBE(0), width: 64 };
      }

      // Unsigned integers (BigInt throughout: no precision loss above 2^53)
      case 0xcc: stats.ints++; return { kind: "int", value: BigInt(u8()) };
      case 0xcd: stats.ints++; return { kind: "int", value: BigInt(u16()) };
      case 0xce: stats.ints++; return { kind: "int", value: BigInt(u32()) };
      case 0xcf: stats.ints++; return { kind: "int", value: take(8).readBigUInt64BE(0) };

      // Signed integers
      case 0xd0: stats.ints++; return { kind: "int", value: BigInt(take(1).readInt8(0)) };
      case 0xd1: stats.ints++; return { kind: "int", value: BigInt(take(2).readInt16BE(0)) };
      case 0xd2: stats.ints++; return { kind: "int", value: BigInt(take(4).readInt32BE(0)) };
      case 0xd3: stats.ints++; return { kind: "int", value: take(8).readBigInt64BE(0) };

      // Strings
      case 0xd9:
        return decodeStr(u8());
      case 0xda:
        return decodeStr(u16());
      case 0xdb:
        return decodeStr(u32());

      // Arrays
      case 0xdc:
        return decodeArray(u16());
      case 0xdd:
        return decodeArray(u32());

      // Maps
      case 0xde:
        return decodeMap(u16());
      case 0xdf:
        return decodeMap(u32());

      default:
        throw new MsgPackError("Unknown format byte 0x" + b.toString(16));
    }
  }

  const root = decode();
  if (pos !== buf.length) {
    throw new MsgPackError("Trailing " + (buf.length - pos) + " byte(s) after top-level value");
  }

  const minimal = encodeNode(root);
  return {
    valid: true,
    error: null,
    input_bytes: buf.length,
    minimal_bytes: minimal.length,
    is_minimal: minimal.equals(buf),
    minimal_sha256: crypto.createHash("sha256").update(minimal).digest("hex"),
    root_type: root.kind === "timestamp" ? "ext" : root.kind,
    stats,
    value: toView(root),
  };
}

// ---------------------------------------------------------------------------
// Internal node -> documented JSON-safe view
// ---------------------------------------------------------------------------

function bigintToView(v) {
  if (v >= BigInt(Number.MIN_SAFE_INTEGER) && v <= BigInt(Number.MAX_SAFE_INTEGER)) {
    return Number(v);
  }
  return { $int: v.toString() };
}

function toView(node) {
  switch (node.kind) {
    case "nil":
      return null;
    case "bool":
      return node.value;
    case "int":
      return bigintToView(node.value);
    case "float":
      if (Number.isFinite(node.value)) return node.value === 0 ? 0 : node.value;
      if (Number.isNaN(node.value)) return { $float: "NaN" };
      return { $float: node.value > 0 ? "Infinity" : "-Infinity" };
    case "str":
      return node.value;
    case "bin":
      return { $bin: node.value.toString("hex") };
    case "array":
      return node.value.map(toView);
    case "map":
      return { $map: node.value.map(([k, v]) => [toView(k), toView(v)]) };
    case "ext":
      return { $ext: node.type, hex: node.value.toString("hex") };
    case "timestamp":
      return {
        $timestamp: {
          seconds: bigintToView(node.seconds),
          nanoseconds: Number(node.nanoseconds),
          bits: node.bits,
        },
      };
    default:
      throw new MsgPackError("Unknown node kind: " + node.kind);
  }
}
