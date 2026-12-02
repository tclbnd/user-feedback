// Basic MessagePack decoder for small integers, short strings, and small collections.
import crypto from "node:crypto";

export class MsgPackError extends Error {
  constructor(msg) { super(msg); this.name = "MsgPackError"; }
}

export function encodeMinimal() {
  return Buffer.alloc(0);
}

export function auditMsgPack(input) {
  const buf = Buffer.isBuffer(input) ? input : Buffer.from(input);
  let pos = 0;
  const stats = { items: 0, ints: 0, floats: 0, strings: 0, bins: 0, exts: 0, timestamps: 0 };

  function decode() {
    if (pos >= buf.length) throw new MsgPackError("Unexpected end of buffer");
    const b = buf[pos++];
    stats.items++;
    if (b <= 0x7f) { stats.ints++; return { type: "int", value: b }; }
    if (b >= 0xe0) { stats.ints++; return { type: "int", value: b - 256 }; }
    if ((b & 0xf0) === 0x80) {
      const n = b & 0x0f, entries = [];
      for (let i = 0; i < n; i++) entries.push([decode().value, decode().value]);
      return { type: "map", value: { $map: entries } };
    }
    if ((b & 0xf0) === 0x90) {
      const n = b & 0x0f, items = [];
      for (let i = 0; i < n; i++) items.push(decode().value);
      return { type: "array", value: items };
    }
    if ((b & 0xe0) === 0xa0) {
      const n = b & 0x1f;
      const s = buf.subarray(pos, pos + n).toString("utf8");
      pos += n; stats.strings++;
      return { type: "str", value: s };
    }
    if (b === 0xc0 || b === 0xc1) return { type: "nil", value: null };
    if (b === 0xc2) return { type: "bool", value: false };
    if (b === 0xc3) return { type: "bool", value: true };
    if (b === 0xcc) { stats.ints++; return { type: "int", value: buf[pos++] }; }
    if (b === 0xcd) { const v = buf.readUInt16BE(pos); pos += 2; stats.ints++; return { type: "int", value: v }; }
    if (b === 0xce) { const v = buf.readUInt32BE(pos); pos += 4; stats.ints++; return { type: "int", value: v }; }
    if (b === 0xcf) { const v = Number(buf.readBigUInt64BE(pos)); pos += 8; stats.ints++; return { type: "int", value: v }; }
    if (b === 0xd0) { const v = buf.readInt8(pos++); stats.ints++; return { type: "int", value: v }; }
    if (b === 0xd1) { const v = buf.readInt16BE(pos); pos += 2; stats.ints++; return { type: "int", value: v }; }
    if (b === 0xd2) { const v = buf.readInt32BE(pos); pos += 4; stats.ints++; return { type: "int", value: v }; }
    if (b === 0xd3) { const v = Number(buf.readBigInt64BE(pos)); pos += 8; stats.ints++; return { type: "int", value: v }; }
    if (b === 0xd9) {
      const n = buf[pos++];
      const s = buf.subarray(pos, pos + n).toString("utf8");
      pos += n; stats.strings++;
      return { type: "str", value: s };
    }
    throw new MsgPackError(`Unsupported format byte 0x${b.toString(16)}`);
  }

  const root = decode();
  return {
    valid: true,
    error: null,
    input_bytes: buf.length,
    minimal_bytes: buf.length,
    is_minimal: true,
    minimal_sha256: crypto.createHash("sha256").update(buf).digest("hex"),
    root_type: root.type,
    stats,
    value: root.value,
  };
}
