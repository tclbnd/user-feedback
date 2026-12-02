import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { AmqpError, parseAmqpStream } from "../src/amqp.mjs";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const PROTO = Buffer.from([0x41, 0x4d, 0x51, 0x50, 0x00, 0x00, 0x09, 0x01]);

const sha16 = (s) => crypto.createHash("sha256").update(s).digest("hex").slice(0, 16);
const writeU32 = (n) => {
  const b = Buffer.alloc(4);
  b.writeUInt32BE(n >>> 0, 0);
  return b;
};
const writeS32 = (n) => {
  const b = Buffer.alloc(4);
  b.writeInt32BE(n, 0);
  return b;
};
const shortStr = (s) => {
  const b = Buffer.from(s, "utf8");
  return Buffer.concat([Buffer.from([b.length]), b]);
};
const longStr = (b) => Buffer.concat([writeU32(b.length), b]);

function frame(type, channel, payload) {
  const head = Buffer.alloc(7);
  head[0] = type;
  head.writeUInt16BE(channel, 1);
  head.writeUInt32BE(payload.length, 3);
  return Buffer.concat([head, payload, Buffer.from([0xce])]);
}

const bodyFrame = (channel, data) => frame(3, channel, Buffer.from(data, "utf8"));
const heartbeatFrame = (channel = 0, size = 0) => frame(8, channel, Buffer.alloc(size));

// Encode a JS value into an AMQP 0-9-1 / RabbitMQ field-table value.
// Nested tables are marked with the sentinel wrapper table({...}).
function table(obj) {
  return { __table: true, obj };
}

function fieldValue(value) {
  if (value === null) return Buffer.from([0x56]);
  if (typeof value === "boolean") {
    return Buffer.concat([Buffer.from([0x74]), Buffer.from([value ? 1 : 0])]);
  }
  if (typeof value === "string") {
    return Buffer.concat([Buffer.from([0x53]), longStr(Buffer.from(value, "utf8"))]);
  }
  if (typeof value === "number") {
    if (Number.isInteger(value)) {
      return Buffer.concat([Buffer.from([0x49]), writeS32(value)]);
    }
    const b = Buffer.alloc(9);
    b[0] = 0x64;
    b.writeDoubleBE(value, 1);
    return b;
  }
  if (Array.isArray(value)) {
    return Buffer.concat([Buffer.from([0x41]), longStr(Buffer.concat(value.map(fieldValue)))]);
  }
  if (value && value.__table) {
    return Buffer.concat([Buffer.from([0x46]), longStr(encodeTable(value.obj))]);
  }
  throw new Error(`cannot encode field value ${String(value)}`);
}

function encodeTable(obj) {
  return Buffer.concat(
    Object.entries(obj).map(([key, value]) => [shortStr(key), fieldValue(value)]).flat(),
  );
}

// The Basic `headers` property is a bare length-prefixed field table (no 'F' tag);
// nested tables inside a field value instead carry the 'F' tag via fieldValue().
const headersProperty = (obj) => longStr(encodeTable(obj));

// Build a Basic content header frame from ordered [flagIndex, chunk] pairs;
// emits as many 16-bit flag words as needed, chaining their continuation
// bits (LSB) only across the words actually required. Property N maps to
// word floor(N/15), bit 15 - (N mod 15), matching the parser and the spec.
function headerFrame(channel, bodySize, parts) {
  const wordCount = Math.floor(Math.max(...parts.map(([i]) => i)) / 15) + 1;
  const words = new Array(wordCount).fill(0);
  for (const [i] of parts) {
    words[Math.floor(i / 15)] |= 1 << (15 - (i % 15));
  }
  for (let w = 0; w < wordCount - 1; w += 1) words[w] |= 0x0001;
  const flagBuf = Buffer.alloc(wordCount * 2);
  words.forEach((word, i) => flagBuf.writeUInt16BE(word, i * 2));
  const fixed = Buffer.alloc(14);
  fixed.writeUInt16BE(60, 0);
  fixed.writeUInt16BE(0, 2);
  fixed.writeBigUInt64BE(BigInt(bodySize), 4);
  return frame(2, channel, Buffer.concat([fixed, flagBuf, ...parts.map(([, chunk]) => chunk)]));
}


test("parses basic method and single body fixture", () => {
  const buf = fs.readFileSync(path.join(ROOT, "fixtures", "basic_method.amqp"));
  const rep = parseAmqpStream(buf);
  assert.equal(rep.valid, true);
  assert.deepEqual(rep.protocol, { major: 0, minor: 9, revision: 1 });
  assert.equal(rep.frame_count, 4);
  assert.equal(rep.heartbeat_count, 0);
  assert.deepEqual(rep.frames[0], {
    index: 0,
    type: "METHOD",
    channel: 1,
    size: 11,
    class_id: 60,
    method_id: 10,
    arg_size: 7,
    sha256_prefix: "b15125d20994a8f7",
  });
  assert.deepEqual(rep.frames[3], {
    index: 3,
    type: "BODY",
    channel: 1,
    size: 5,
    sha256_prefix: "2cf24dba5fb0a30e",
  });
  assert.equal(rep.messages.length, 1);
  assert.equal(rep.messages[0].properties.content_type, "text/plain");
  assert.equal(rep.messages[0].body_utf8, "hello");
  assert.equal(rep.messages[0].body_frames, 1);
  assert.equal(rep.messages[0].body_sha256_prefix, "2cf24dba5fb0a30e");
});

test("parses complex fixture: continuation bitmap, all Basic props and field-table errata", () => {
  const buf = fs.readFileSync(path.join(ROOT, "fixtures", "complex_audit.amqp"));
  const rep = parseAmqpStream(buf);
  assert.equal(rep.valid, true);
  assert.equal(rep.frame_count, 6);
  assert.equal(rep.heartbeat_count, 1);

  assert.deepEqual(rep.frames[1].property_flags, [65533, 0]);
  assert.deepEqual(rep.frames[4].property_flags, [32768]);
  assert.equal(rep.frames[1].body_size, 29);
  assert.equal(rep.frames[2].sha256_prefix, "1545691ab2bb7ba3");

  // Messages stay in Content Header appearance order even though channel 2
  // (zero-length body) finalizes while channel 1 is still mid-reassembly.
  assert.equal(rep.messages.length, 2);
  const [main, empty] = rep.messages;
  assert.equal(main.channel, 1);
  assert.equal(empty.channel, 2);

  assert.equal(main.body_frames, 2);
  assert.equal(main.body_size, 29);
  assert.equal(main.body_utf8, '{"order":"A14","status":"ok"}');
  assert.equal(main.body_sha256_prefix, "aade0bfbbf12a734");

  const props = main.properties;
  assert.equal(props.content_type, "application/json");
  assert.equal(props.content_encoding, "utf-8");
  assert.equal(props.delivery_mode, 2);
  assert.equal(props.priority, 5);
  assert.equal(props.correlation_id, "corr-a14");
  assert.equal(props.reply_to, "amq.direct");
  assert.equal(props.expiration, "15000");
  assert.equal(props.message_id, "msg-1001");
  assert.equal(props.timestamp, 1733100100);
  assert.equal(props.type, "order.sync");
  assert.equal(props.user_id, "audit-bot");
  assert.equal(props.app_id, "gateway-v2");
  assert.equal(props.cluster_id, "cn-east-1");

  const headers = props.headers;
  assert.equal(headers.retry, true);
  assert.equal(headers.signed16, -32000); // RabbitMQ 's' errata = signed short
  assert.equal(headers.amount, "-123.45"); // exact fixed-point decimal
  assert.equal(headers.trace_ts, 1733100123); // timestamp tag 'T'
  assert.deepEqual(headers.tags, ["billing", -42, 0.5]); // nested array
  assert.equal(headers.nested.void_val, null); // void tag 'V'
  assert.equal(headers.nested.big64, "9007199254740993"); // unsafe 64-bit -> decimal string

  assert.equal(empty.body_size, 0);
  assert.equal(empty.body_frames, 0);
  assert.equal(empty.body_utf8, "");
  assert.equal(empty.body_sha256_prefix, "e3b0c44298fc1c14");
  assert.deepEqual(empty.properties, { content_type: "text/plain" });
});

test("rejects non-AMQP header", () => {
  assert.throws(() => parseAmqpStream(Buffer.from("HTTP/1.1 200 OK")), AmqpError);
});

test("rejects wrong protocol version bytes", () => {
  const bad = Buffer.from([0x41, 0x4d, 0x51, 0x50, 0x00, 0x00, 0x09, 0x00]);
  assert.throws(() => parseAmqpStream(bad), /protocol header/);
});

test("rejects missing frame-end marker", () => {
  const good = frame(1, 1, Buffer.from([0x00, 0x3c, 0x00, 0x0a]));
  const bad = Buffer.from(good);
  bad[bad.length - 1] = 0x00;
  assert.throws(() => parseAmqpStream(Buffer.concat([PROTO, bad])), /frame-end/);
});

test("rejects heartbeat on non-zero channel", () => {
  const buf = Buffer.concat([PROTO, heartbeatFrame(1)]);
  assert.throws(() => parseAmqpStream(buf), /channel 0/);
});

test("rejects heartbeat with a non-empty payload", () => {
  const buf = Buffer.concat([PROTO, heartbeatFrame(0, 1)]);
  assert.throws(() => parseAmqpStream(buf), /empty/);
});

test("rejects truncated frame header and payload", () => {
  const cut = Buffer.concat([PROTO, frame(1, 1, Buffer.from([0x00, 0x3c])).subarray(0, 12)]);
  assert.throws(() => parseAmqpStream(cut), /Truncated/);
  const cutPayload = Buffer.concat([PROTO, frame(1, 1, Buffer.from([0x00, 0x3c, 0x00, 0x0a])).subarray(0, -2)]);
  assert.throws(() => parseAmqpStream(cutPayload), /Truncated/);
});

test("rejects trailing partial bytes that cannot form a frame", () => {
  for (const tail of [Buffer.from([0x01]), Buffer.from([0x01, 0x00]), Buffer.from([0x01, 0x00, 0x01])]) {
    assert.throws(() => parseAmqpStream(Buffer.concat([PROTO, tail])), /Truncated frame header/);
  }
});

test("rejects a METHOD frame whose payload is shorter than four octets", () => {
  // Truncated payload: frame header claims more bytes than remain.
  assert.throws(
    () => parseAmqpStream(Buffer.concat([PROTO, frame(1, 1, Buffer.from([0x00, 0x3c]))])),
    /Truncated|Short METHOD/,
  );
  // Well-formed frame envelope but size=3 -> explicit Short METHOD rejection.
  const shortEnvelope = (() => {
    const head = Buffer.alloc(7);
    head[0] = 1;
    head.writeUInt16BE(1, 1);
    head.writeUInt32BE(3, 3);
    return Buffer.concat([head, Buffer.from([0x00, 0x3c, 0x00]), Buffer.from([0xce])]);
  })();
  assert.throws(() => parseAmqpStream(Buffer.concat([PROTO, shortEnvelope])), /Short METHOD/);
});

test("rejects unknown frame type", () => {
  const buf = Buffer.concat([PROTO, frame(9, 0, Buffer.alloc(0))]);
  assert.throws(() => parseAmqpStream(buf), /Unknown frame type/);
});

test("rejects body frame without a content header", () => {
  const buf = Buffer.concat([PROTO, bodyFrame(1, "x")]);
  assert.throws(() => parseAmqpStream(buf), /without a matching Content Header/);
});

test("rejects body whose total length exceeds declared body_size", () => {
  const hdr = headerFrame(1, 2, [[0, shortStr("text/plain")]]);
  const buf = Buffer.concat([PROTO, hdr, bodyFrame(1, "abc")]);
  assert.throws(() => parseAmqpStream(buf), /exceeds declared body_size/);
});

test("rejects incomplete message when stream ends before body completes", () => {
  const hdr = headerFrame(1, 10, [[0, shortStr("text/plain")]]);
  const buf = Buffer.concat([PROTO, hdr, bodyFrame(1, "ab")]);
  assert.throws(() => parseAmqpStream(buf), /Incomplete message/);
});

test("rejects overlapping content headers on the same channel", () => {
  const hdr = headerFrame(1, 1, [[0, shortStr("text/plain")]]);
  assert.throws(
    () => parseAmqpStream(Buffer.concat([PROTO, hdr, hdr])),
    /Overlapping content header/,
  );
});

test("rejects content header or body on channel 0", () => {
  const hdr = headerFrame(0, 0, [[0, shortStr("text/plain")]]);
  assert.throws(() => parseAmqpStream(Buffer.concat([PROTO, hdr])), /channel 0/);
  const hdr1 = headerFrame(1, 1, [[0, shortStr("text/plain")]]);
  assert.throws(
    () => parseAmqpStream(Buffer.concat([PROTO, hdr1, frame(3, 0, Buffer.from("x"))])),
    /channel 0/,
  );
});

test("rejects non-zero content weight", () => {
  const fixed = Buffer.alloc(14);
  fixed.writeUInt16BE(60, 0);
  fixed.writeUInt16BE(1, 2); // weight != 0
  fixed.writeBigUInt64BE(0n, 4);
  fixed.writeUInt16BE(0x8000, 12);
  assert.throws(
    () => parseAmqpStream(Buffer.concat([PROTO, frame(2, 1, fixed)])),
    /weight must be zero/,
  );
});

test("rejects header properties that overflow the declared frame size", () => {
  // Flag claims content_type but payload ends before the short-string length octet.
  const fixed = Buffer.alloc(14);
  fixed.writeUInt16BE(60, 0);
  fixed.writeBigUInt64BE(0n, 4);
  fixed.writeUInt16BE(0x8000, 12);
  assert.throws(
    () => parseAmqpStream(Buffer.concat([PROTO, frame(2, 1, fixed)])),
    /Truncated field|overflow/,
  );
});

test("rejects unsupported field-table type tag", () => {
  const brokenTable = Buffer.concat([shortStr("k"), Buffer.from([0x5a])]);
  const hdr = headerFrame(1, 0, [[0, shortStr("text/plain")], [2, Buffer.concat([writeU32(brokenTable.length), brokenTable])]]);
  assert.throws(() => parseAmqpStream(Buffer.concat([PROTO, hdr])), /Unsupported field-table type tag/);
});

test("decodes every RabbitMQ field-table scalar and container type", () => {
  const i16 = (n) => {
    const b = Buffer.alloc(2);
    b.writeInt16BE(n);
    return b;
  };
  const u16 = (n) => {
    const b = Buffer.alloc(2);
    b.writeUInt16BE(n);
    return b;
  };
  // Generic table covers t/S/I/d/F/A/V; raw entries add the extension tags
  // (b, B, s, U, u, i) so every decoder branch is exercised.
  const generic = encodeTable({
    bool_t: true,
    s32_I: -100000,
    str_S: "héllo",
    arr_A: [1, true, null, table({ inner: "x" })],
    nest_F: table({ deep: table({ leaf: 7 }) }),
  });
  const raw = Buffer.concat([
    shortStr("s8_b"), Buffer.from([0x62, 0xfb]),
    shortStr("u8_B"), Buffer.from([0x42, 0xc8]),
    shortStr("s16_s"), Buffer.from([0x73]), i16(-1234),
    shortStr("s16_U"), Buffer.from([0x55]), i16(-4321),
    shortStr("u16_u"), Buffer.from([0x75]), u16(40000),
    shortStr("u32_i"), Buffer.from([0x69]), writeU32(3000000000),
  ]);
  const tableBytes = Buffer.concat([generic, raw]);
  const hdr = headerFrame(1, 0, [
    [0, shortStr("application/json")],
    [2, Buffer.concat([writeU32(tableBytes.length), tableBytes])],
  ]);
  const rep = parseAmqpStream(Buffer.concat([PROTO, hdr]));
  const h = rep.messages[0].properties.headers;
  assert.equal(h.bool_t, true);
  assert.equal(h.s8_b, -5);
  assert.equal(h.u8_B, 200);
  assert.equal(h.s16_s, -1234);
  assert.equal(h.s16_U, -4321);
  assert.equal(h.u16_u, 40000);
  assert.equal(h.s32_I, -100000);
  assert.equal(h.u32_i, 3000000000);
  assert.equal(h.str_S, "héllo");
  assert.deepEqual(h.arr_A, [1, true, null, { inner: "x" }]);
  assert.deepEqual(h.nest_F, { deep: { leaf: 7 } });
});

test("decodes decimals, timestamps, 64-bit ints, floats and voids per contract", () => {
  const hex = (s) => Buffer.from(s, "hex");
  const dec1 = Buffer.concat([Buffer.from([0x44, 0x02]), writeS32(-12345)]);
  const dec2 = Buffer.concat([Buffer.from([0x44, 0x00]), writeS32(7)]);
  const dec3 = Buffer.concat([Buffer.from([0x44, 0x03]), writeS32(5)]); // 0.005
  const ts = Buffer.concat([Buffer.from([0x54]), hex("00000000000000ff")]);
  const i64 = Buffer.concat([Buffer.from([0x4c]), hex("0020000000000001")]);
  const f32negZero = Buffer.concat([Buffer.from([0x66]), hex("80000000")]);
  const f64negZero = Buffer.concat([Buffer.from([0x64]), hex("8000000000000000")]);
  const voidVal = Buffer.from([0x56]);
  const raw = Buffer.concat([
    shortStr("dec1"), dec1,
    shortStr("dec2"), dec2,
    shortStr("dec3"), dec3,
    shortStr("ts"), ts,
    shortStr("i64"), i64,
    shortStr("fz32"), f32negZero,
    shortStr("fz64"), f64negZero,
    shortStr("v"), voidVal,
  ]);
  const hdr = headerFrame(1, 0, [
    [0, shortStr("text/plain")],
    [2, Buffer.concat([writeU32(raw.length), raw])],
  ]);
  const rep = parseAmqpStream(Buffer.concat([PROTO, hdr]));
  const h = rep.messages[0].properties.headers;
  assert.equal(h.dec1, "-123.45");
  assert.equal(h.dec2, "7");
  assert.equal(h.dec3, "0.005");
  assert.equal(h.ts, 255);
  assert.equal(h.i64, "9007199254740993");
  assert.equal(h.fz32, 0);
  assert.equal(1 / h.fz32, Infinity); // -0 normalized to +0
  assert.equal(h.fz64, 0);
  assert.equal(h.v, null);
});

test("reassembles multi-frame bodies and verifies the total body hash", () => {
  const hdr = headerFrame(1, 11, [[0, shortStr("text/plain")]]);
  const b1 = bodyFrame(1, "hello ");
  const hb = heartbeatFrame(0, 0);
  const b2 = bodyFrame(1, "world");
  const rep = parseAmqpStream(Buffer.concat([PROTO, hdr, b1, hb, b2]));
  assert.equal(rep.heartbeat_count, 1);
  const msg = rep.messages[0];
  assert.equal(msg.body_frames, 2);
  assert.equal(msg.body_utf8, "hello world");
  assert.equal(msg.body_sha256_prefix, sha16(Buffer.from("hello world")));
});

test("decodes the property bitmap: single word, sparse bits, and continuation words", () => {
  const allProps = [
    [0, shortStr("application/json")],
    [1, shortStr("utf-8")],
    [2, headersProperty({ only: true })],
    [3, Buffer.from([2])],
    [4, Buffer.from([9])],
    [5, shortStr("corr")],
    [6, shortStr("reply")],
    [7, shortStr("60000")],
    [8, shortStr("mid")],
    [9, (() => { const b = Buffer.alloc(8); b.writeBigUInt64BE(42n); return b; })()],
    [10, shortStr("kind")],
    [11, shortStr("user")],
    [12, shortStr("app")],
    [13, shortStr("cluster")],
  ];
  const full = parseAmqpStream(Buffer.concat([PROTO, headerFrame(1, 0, allProps)]));
  // All 14 Basic properties -> bits 15..2 = 0xFFFC; one word, no continuation.
  assert.deepEqual(full.frames[0].property_flags, [65532]);
  assert.equal(full.messages[0].properties.cluster_id, "cluster");
  assert.equal(full.messages[0].properties.headers.only, true);

  // Sparse: only delivery_mode (index 3 -> bit 12 = 0x1000).
  const sparse = parseAmqpStream(
    Buffer.concat([PROTO, headerFrame(2, 0, [[3, Buffer.from([1])]])]),
  );
  assert.deepEqual(sparse.frames[0].property_flags, [4096]);
  assert.deepEqual(sparse.messages[0].properties, { delivery_mode: 1 });

  // Explicit continuation-word chain. Word0 sets only content_type (bit 15)
  // plus the continuation bit (0x8001); word1 is empty (0x0000) and ends the
  // chain, so exactly one property value follows.
  const fixed = Buffer.alloc(14);
  fixed.writeUInt16BE(60, 0);
  fixed.writeBigUInt64BE(0n, 4);
  const flags = Buffer.from([0x80, 0x01, 0x00, 0x00]);
  const ct = shortStr("application/json");
  const cont = parseAmqpStream(
    Buffer.concat([PROTO, frame(2, 3, Buffer.concat([fixed, flags, ct]))]),
  );
  assert.deepEqual(cont.frames[0].property_flags, [32769, 0]);
  assert.deepEqual(cont.messages[0].properties, { content_type: "application/json" });
});

test("keeps per-channel reassembly independent for interleaved channels", () => {
  const h1 = headerFrame(1, 5, [[0, shortStr("text/plain")]]);
  const h2 = headerFrame(2, 3, [[0, shortStr("text/csv")]]);
  const rep = parseAmqpStream(
    Buffer.concat([PROTO, h1, h2, bodyFrame(1, "ab"), bodyFrame(2, "xyz"), bodyFrame(1, "cde")]),
  );
  assert.equal(rep.messages.length, 2);
  assert.deepEqual(
    rep.messages.map((m) => [m.channel, m.body_utf8, m.body_frames]),
    [[1, "abcde", 2], [2, "xyz", 1]],
  );
});
