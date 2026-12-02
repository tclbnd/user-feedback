import crypto from "node:crypto";

export class AmqpError extends Error {
  constructor(message) {
    super(message);
    this.name = "AmqpError";
  }
}

const FRAME_END = 0xce;
const PROTOCOL_HEADER = Buffer.from("AMQP", "ascii");
const PROTOCOL_VERSION = Buffer.from([0x00, 0x00, 0x09, 0x01]);
const MAX_SAFE = Number.MAX_SAFE_INTEGER;

// AMQP 0-9-1 frame types
const METHOD = 1;
const HEADER = 2;
const BODY = 3;
const HEARTBEAT = 8;

// Basic content class (id 60) properties, in wire order. Each property flag
// occupies one bit starting at the MSB of the first 16-bit flags word; the
// LSB of every word is the continuation-bit (AMQP 0-9-1 2.3.2 / 3.2.1).
const BASIC_PROPERTIES = [
  { name: "content_type", kind: "shortstr" },
  { name: "content_encoding", kind: "shortstr" },
  { name: "headers", kind: "table" },
  { name: "delivery_mode", kind: "octet" },
  { name: "priority", kind: "octet" },
  { name: "correlation_id", kind: "shortstr" },
  { name: "reply_to", kind: "shortstr" },
  { name: "expiration", kind: "shortstr" },
  { name: "message_id", kind: "shortstr" },
  { name: "timestamp", kind: "timestamp" },
  { name: "type", kind: "shortstr" },
  { name: "user_id", kind: "shortstr" },
  { name: "app_id", kind: "shortstr" },
  { name: "cluster_id", kind: "shortstr" },
];

function sha16(buf) {
  return crypto.createHash("sha256").update(buf).digest("hex").slice(0, 16);
}

function bigToNumber(big) {
  return big >= BigInt(-MAX_SAFE) && big <= BigInt(MAX_SAFE)
    ? Number(big)
    : big.toString();
}

// Exact fixed-point rendering of AMQP decimals (scale + signed 32-bit value).
function formatDecimal(value, scale) {
  const negative = value < 0;
  let digits = String(Math.abs(value));
  if (scale === 0) {
    return negative ? `-${digits}` : digits;
  }
  if (digits.length <= scale) {
    digits = "0".repeat(scale + 1 - digits.length) + digits;
  }
  const out = `${digits.slice(0, digits.length - scale)}.${digits.slice(-scale)}`;
  return negative ? `-${out}` : out;
}

class Reader {
  constructor(buf, start, end) {
    this.buf = buf;
    this.pos = start;
    this.end = end;
  }

  need(n) {
    if (this.pos + n > this.end) {
      throw new AmqpError("Truncated field inside frame payload");
    }
  }

  u8() {
    this.need(1);
    return this.buf[this.pos++];
  }

  s8() {
    this.need(1);
    return this.buf.readInt8(this.pos++);
  }

  u16() {
    this.need(2);
    const v = this.buf.readUInt16BE(this.pos);
    this.pos += 2;
    return v;
  }

  s16() {
    this.need(2);
    const v = this.buf.readInt16BE(this.pos);
    this.pos += 2;
    return v;
  }

  u32() {
    this.need(4);
    const v = this.buf.readUInt32BE(this.pos);
    this.pos += 4;
    return v;
  }

  s32() {
    this.need(4);
    const v = this.buf.readInt32BE(this.pos);
    this.pos += 4;
    return v;
  }

  s64() {
    this.need(8);
    const v = this.buf.readBigInt64BE(this.pos);
    this.pos += 8;
    return bigToNumber(v);
  }

  u64() {
    this.need(8);
    const v = this.buf.readBigUInt64BE(this.pos);
    this.pos += 8;
    return bigToNumber(v);
  }

  f32() {
    this.need(4);
    const v = this.buf.readFloatBE(this.pos);
    this.pos += 4;
    return Object.is(v, -0) ? 0 : v;
  }

  f64() {
    this.need(8);
    const v = this.buf.readDoubleBE(this.pos);
    this.pos += 8;
    return Object.is(v, -0) ? 0 : v;
  }

  take(n) {
    this.need(n);
    const v = this.buf.subarray(this.pos, this.pos + n);
    this.pos += n;
    return v;
  }

  shortStr() {
    const len = this.u8();
    return this.take(len).toString("utf8");
  }

  longStr() {
    const len = this.u32();
    return this.take(len);
  }
}

// Field-table value dispatch. Tags follow AMQP 0-9-1 4.2.5.5 plus the
// RabbitMQ errata: 's' is a signed 16-bit short, 't' a boolean, plus the
// unsigned/byte-array extension tags B, U, u, i, l, x.
function readFieldValue(reader, tag) {
  switch (tag) {
    case 0x74: // t: boolean (RabbitMQ)
      return reader.u8() !== 0;
    case 0x62: // b: signed 8-bit
      return reader.s8();
    case 0x42: // B: unsigned 8-bit (RabbitMQ)
      return reader.u8();
    case 0x55: // U: signed 16-bit (RabbitMQ)
      return reader.s16();
    case 0x75: // u: unsigned 16-bit (RabbitMQ)
      return reader.u16();
    case 0x73: // s: signed 16-bit per RabbitMQ field-table errata
      return reader.s16();
    case 0x49: // I: signed 32-bit
      return reader.s32();
    case 0x69: // i: unsigned 32-bit (RabbitMQ)
      return reader.u32();
    case 0x4c: // L: signed 64-bit
      return reader.s64();
    case 0x6c: // l: unsigned 64-bit (RabbitMQ)
      return reader.u64();
    case 0x66: // f: 32-bit float
      return reader.f32();
    case 0x64: // d: 64-bit double
      return reader.f64();
    case 0x44: { // D: decimal (scale octet + signed 32-bit value)
      const scale = reader.u8();
      const value = reader.s32();
      return formatDecimal(value, scale);
    }
    case 0x53: // S: long string
      return reader.longStr().toString("utf8");
    case 0x41: { // A: nested array
      const size = reader.u32();
      const sub = new Reader(reader.buf, reader.pos, reader.pos + size);
      reader.pos += size;
      const items = [];
      while (sub.pos < sub.end) {
        items.push(readFieldValue(sub, sub.u8()));
      }
      return items;
    }
    case 0x54: // T: 64-bit timestamp
      return reader.u64();
    case 0x46: // F: nested field table
      return readFieldTable(reader);
    case 0x56: // V: void
      return null;
    case 0x78: // x: byte array (RabbitMQ) — surfaced as lowercase hex
      return reader.longStr().toString("hex");
    default:
      throw new AmqpError(`Unsupported field-table type tag: 0x${tag.toString(16).padStart(2, "0")}`);
  }
}

function readFieldTable(reader) {
  const size = reader.u32();
  const sub = new Reader(reader.buf, reader.pos, reader.pos + size);
  reader.pos += size;
  const table = {};
  while (sub.pos < sub.end) {
    const name = sub.shortStr();
    const tag = sub.u8();
    table[name] = readFieldValue(sub, tag);
  }
  return table;
}

function isPropertySet(words, index) {
  // Each 16-bit flags word holds 15 property bits (15..1) plus the
  // continuation bit in bit 0. Property N lives in word floor(N/15),
  // at bit 15 - (N mod 15).
  const wordIndex = Math.floor(index / 15);
  const bit = 15 - (index % 15);
  return wordIndex < words.length && (words[wordIndex] & (1 << bit)) !== 0;
}

function readPropertyFlags(reader) {
  const words = [reader.u16()];
  while ((words[words.length - 1] & 0x0001) !== 0) {
    words.push(reader.u16());
  }
  return words;
}

function readBasicProperties(reader, words, payloadEnd) {
  const properties = {};
  for (let i = 0; i < BASIC_PROPERTIES.length; i += 1) {
    if (!isPropertySet(words, i)) continue;
    const { name, kind } = BASIC_PROPERTIES[i];
    if (kind === "shortstr") {
      properties[name] = reader.shortStr();
    } else if (kind === "octet") {
      properties[name] = reader.u8();
    } else if (kind === "timestamp") {
      properties[name] = reader.u64();
    } else if (kind === "table") {
      properties[name] = readFieldTable(reader);
    }
  }
  if (reader.pos !== payloadEnd) {
    throw new AmqpError("HEADER frame properties overflow the declared payload size");
  }
  return properties;
}

function finalizeMessage(state) {
  const body = Buffer.concat(state.chunks);
  if (body.length !== state.body_size) {
    throw new AmqpError("Content body length does not match declared body_size");
  }
  state.result = {
    channel: state.channel,
    class_id: state.class_id,
    body_size: state.body_size,
    body_frames: state.body_frames,
    property_flags: state.property_flags,
    properties: state.properties,
    body_sha256_prefix: sha16(body),
    body_utf8: body.toString("utf8"),
  };
}

// Release every fully assembled message at the head of the header-order queue,
// preserving Content Header appearance order even across interleaved channels.
function flushMessages(messages, order) {
  while (order.length > 0 && order[0].result !== undefined) {
    messages.push(order.shift().result);
  }
}

export function parseAmqpStream(input) {
  const buf = Buffer.isBuffer(input) ? input : Buffer.from(input);
  if (
    buf.length < 8 ||
    !buf.subarray(0, 4).equals(PROTOCOL_HEADER) ||
    !buf.subarray(4, 8).equals(PROTOCOL_VERSION)
  ) {
    throw new AmqpError("Invalid AMQP protocol header");
  }

  const frames = [];
  const messages = [];
  const pendingByChannel = new Map();
  const headerOrder = [];
  let heartbeat_count = 0;
  let off = 8;

  while (off < buf.length) {
    // A full frame header (7 octets) plus at least the frame-end octet must fit.
    if (off + 8 > buf.length) {
      throw new AmqpError("Truncated frame header");
    }
    const typeCode = buf[off];
    const channel = buf.readUInt16BE(off + 1);
    const size = buf.readUInt32BE(off + 3);
    const payloadStart = off + 7;
    const payloadEnd = payloadStart + size;
    // payloadEnd is the frame-end octet position; it must exist in the buffer.
    if (payloadEnd >= buf.length) {
      throw new AmqpError("Truncated frame");
    }
    if (buf[payloadEnd] !== FRAME_END) {
      throw new AmqpError("Missing or invalid frame-end marker (0xCE)");
    }
    const payload = buf.subarray(payloadStart, payloadEnd);
    const index = frames.length;
    off = payloadEnd + 1;

    if (typeCode === METHOD) {
      if (size < 4) throw new AmqpError("Short METHOD frame");
      frames.push({
        index,
        type: "METHOD",
        channel,
        size,
        class_id: payload.readUInt16BE(0),
        method_id: payload.readUInt16BE(2),
        arg_size: size - 4,
        sha256_prefix: sha16(payload),
      });
    } else if (typeCode === HEADER) {
      if (channel === 0) throw new AmqpError("Content HEADER frame must not use channel 0");
      if (size < 14) throw new AmqpError("Short HEADER frame");
      const reader = new Reader(buf, payloadStart, payloadEnd);
      const class_id = reader.u16();
      const weight = reader.u16();
      if (weight !== 0) throw new AmqpError("Content weight must be zero");
      const body_size = Number(reader.buf.readBigUInt64BE(reader.pos));
      reader.pos += 8;
      const property_flags = readPropertyFlags(reader);
      const properties =
        class_id === 60 ? readBasicProperties(reader, property_flags, payloadEnd) : {};

      frames.push({
        index,
        type: "HEADER",
        channel,
        size,
        class_id,
        body_size,
        property_flags,
      });

      if (pendingByChannel.has(channel)) {
        throw new AmqpError(`Overlapping content header on channel ${channel}`);
      }
      const state = {
        channel,
        class_id,
        body_size,
        body_frames: 0,
        property_flags,
        properties,
        chunks: [],
      };
      pendingByChannel.set(channel, state);
      headerOrder.push(state);
      // Zero-length content has no BODY frames: finalize immediately while
      // keeping the message anchored at this Content Header's position.
      if (body_size === 0) {
        finalizeMessage(state);
        pendingByChannel.delete(channel);
        flushMessages(messages, headerOrder);
      }
    } else if (typeCode === BODY) {
      if (channel === 0) throw new AmqpError("Content BODY frame must not use channel 0");
      const state = pendingByChannel.get(channel);
      if (!state) {
        throw new AmqpError("BODY frame without a matching Content Header");
      }
      const assembled = state.chunks.reduce((acc, chunk) => acc + chunk.length, 0);
      if (assembled + size > state.body_size) {
        throw new AmqpError("Content body exceeds declared body_size");
      }
      state.chunks.push(Buffer.from(payload));
      state.body_frames += 1;
      frames.push({
        index,
        type: "BODY",
        channel,
        size,
        sha256_prefix: sha16(payload),
      });
      if (assembled + size === state.body_size) {
        finalizeMessage(state);
        pendingByChannel.delete(channel);
        flushMessages(messages, headerOrder);
      }
    } else if (typeCode === HEARTBEAT) {
      if (channel !== 0) throw new AmqpError("Heartbeat frame must use channel 0");
      if (size !== 0) throw new AmqpError("Heartbeat frame payload must be empty");
      heartbeat_count += 1;
      frames.push({ index, type: "HEARTBEAT", channel, size });
    } else {
      throw new AmqpError(`Unknown frame type: ${typeCode}`);
    }
  }

  if (pendingByChannel.size > 0) {
    throw new AmqpError("Incomplete message: content header without a fully reassembled body");
  }

  return {
    valid: true,
    protocol: { major: 0, minor: 9, revision: 1 },
    frame_count: frames.length,
    heartbeat_count,
    frames,
    messages,
  };
}
