import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { auditMsgPack, encodeMinimal, MsgPackError } from "../src/msgpack.mjs";

const fixture = (name) => fs.readFileSync(new URL("../fixtures/" + name, import.meta.url));

function expectReject(bytes, hint) {
  assert.throws(
    () => auditMsgPack(Buffer.from(bytes)),
    (err) => err instanceof MsgPackError,
    hint,
  );
}

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

test("basic_rpc fixture decodes cleanly and is already minimal", () => {
  const rep = auditMsgPack(fixture("basic_rpc.mpk"));
  assert.equal(rep.valid, true);
  assert.equal(rep.root_type, "map");
  assert.equal(rep.is_minimal, true);
  assert.equal(rep.minimal_bytes, rep.input_bytes);
  assert.match(rep.minimal_sha256, /^[0-9a-f]{64}$/);
  assert.deepEqual(rep.stats, {
    items: 11, ints: 3, floats: 0, strings: 4, bins: 0, exts: 0, timestamps: 0,
  });
  assert.deepEqual(rep.value, {
    $map: [
      ["id", 7],
      ["method", "ping"],
      ["params", [1, -2, true, null]],
    ],
  });
});

test("complex_rpc fixture: big ints, float32, bin, ext, timestamps", () => {
  const rep = auditMsgPack(fixture("complex_rpc.mpk"));
  assert.equal(rep.valid, true);
  assert.equal(rep.root_type, "map");
  assert.equal(rep.input_bytes, 108);
  // u16 "ver" and the ts96-expressible-as-ts64 value are not minimal.
  assert.equal(rep.is_minimal, false);
  assert.ok(rep.minimal_bytes < rep.input_bytes);
  assert.deepEqual(rep.stats, {
    items: 18, ints: 3, floats: 1, strings: 7, bins: 1, exts: 1, timestamps: 3,
  });

  const map = Object.fromEntries(rep.value.$map);
  // 64-bit values survive without >53-bit precision loss.
  assert.deepEqual(map.seq, { $int: "18446744073709551615" });
  assert.deepEqual(map.delta, { $int: "-4611686018427387911" });
  assert.equal(map.ver, 5);
  assert.equal(map.score, 2.5);
  assert.deepEqual(map.blob, { $bin: "deadbeef" });
  assert.deepEqual(map.trace, { $ext: 42, hex: "01020304" });

  const [ts32, ts64, ts96] = map.times;
  assert.deepEqual(ts32, { $timestamp: { seconds: 1700000000, nanoseconds: 0, bits: 32 } });
  assert.deepEqual(ts64, {
    $timestamp: { seconds: { $int: "8589934691" }, nanoseconds: 123456789, bits: 64 },
  });
  // Original 96-bit container is reported even though canonical form shrinks.
  assert.deepEqual(ts96, {
    $timestamp: { seconds: -86400, nanoseconds: 500000000, bits: 96 },
  });
});

test("minimal re-encoding is a fixed point and valid on a second audit", () => {
  const first = auditMsgPack(fixture("complex_rpc.mpk"));
  const reEncoded = encodeMinimal(first.value);
  assert.equal(reEncoded.length, first.minimal_bytes);
  const second = auditMsgPack(reEncoded);
  assert.equal(second.is_minimal, true);
  assert.deepEqual(second.value, first.value);
  assert.equal(second.minimal_sha256, first.minimal_sha256);
});

// ---------------------------------------------------------------------------
// Integer families + precision
// ---------------------------------------------------------------------------

test("all unsigned/signed integer widths decode via BigInt without precision loss", () => {
  const cases = [
    [[0xcc, 0xff], 255],
    [[0xcd, 0x01, 0x00], 256],
    [[0xce, 0x00, 0x01, 0x00, 0x00], 65536],
    [[0xcf, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff], { $int: "18446744073709551615" }],
    [[0xd0, 0x80], -128],
    [[0xd1, 0x80, 0x00], -32768],
    [[0xd2, 0x80, 0x00, 0x00, 0x00], -2147483648],
    [[0xd3, 0x80, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00], { $int: "-9223372036854775808" }],
    [[0x00], 0],
    [[0x7f], 127],
    [[0xe0], -32],
    [[0xff], -1],
  ];
  for (const [bytes, expected] of cases) {
    assert.deepEqual(auditMsgPack(Buffer.from(bytes)).value, expected);
  }
});

test("minimal integer encoding picks the shortest wire family", () => {
  const pairs = [
    [0, [0x00]], [127, [0x7f]], [128, [0xcc, 0x80]], [255, [0xcc, 0xff]],
    [256, [0xcd, 0x01, 0x00]], [65535, [0xcd, 0xff, 0xff]],
    [65536, [0xce, 0x00, 0x01, 0x00, 0x00]],
    [4294967295, [0xce, 0xff, 0xff, 0xff, 0xff]],
    [4294967296, [0xcf, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x00]],
    [-1, [0xff]], [-32, [0xe0]], [-33, [0xd0, 0xdf]], [-128, [0xd0, 0x80]],
    [-129, [0xd1, 0xff, 0x7f]], [-32768, [0xd1, 0x80, 0x00]],
    [-32769, [0xd2, 0xff, 0xff, 0x7f, 0xff]],
  ];
  for (const [value, wire] of pairs) {
    assert.deepEqual([...encodeMinimal(value)], wire, "number " + value);
  }
  // BigInt and $int decimal strings reach the 64-bit extremes.
  assert.deepEqual([...encodeMinimal(18446744073709551615n)],
    [0xcf, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff]);
  assert.deepEqual([...encodeMinimal({ $int: "-9223372036854775808" })],
    [0xd3, 0x80, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]);
});

test("non-minimal integer frames are flagged and canonicalized", () => {
  const rep = auditMsgPack(Buffer.from([0xcc, 0x01])); // 1 as uint8
  assert.equal(rep.is_minimal, false);
  assert.deepEqual([...encodeMinimal(rep.value)], [0x01]);
});

// ---------------------------------------------------------------------------
// Floats
// ---------------------------------------------------------------------------

test("float32 keeps width; float64 and non-finite values decode correctly", () => {
  const f32 = Buffer.from([0xca, 0x40, 0x20, 0x00, 0x00]);
  const rep32 = auditMsgPack(f32);
  assert.equal(rep32.value, 2.5);
  assert.equal(rep32.is_minimal, true);
  assert.equal(rep32.stats.floats, 1);
  // Re-encoding retains float32 precision rather than widening to float64.
  const re32 = encodeMinimal(rep32.value);
  assert.equal(re32[0], 0xca);
  assert.deepEqual([...re32], [0xca, 0x40, 0x20, 0x00, 0x00]);

  const f64 = Buffer.from([0xcb, 0x40, 0x09, 0x21, 0xfb, 0x54, 0x44, 0x2d, 0x18]);
  assert.equal(auditMsgPack(f64).value, 3.141592653589793);

  for (const [hexBytes, token] of [
    [[0xcb, 0x7f, 0xf8, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00], "Infinity"],
    [[0xcb, 0xff, 0xf8, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00], "-Infinity"],
    [[0xcb, 0x7f, 0xf8, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01], "NaN"],
  ]) {
    assert.deepEqual(auditMsgPack(Buffer.from(hexBytes)).value, { $float: token });
  }
});

test("public encoder emits float64 for non-integer and non-finite views", () => {
  assert.deepEqual([...encodeMinimal(1.5)], [0xcb, 0x3f, 0xf8, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]);
  assert.equal(encodeMinimal({ $float: "NaN" })[0], 0xcb);
  assert.equal(encodeMinimal({ $float: "Infinity" })[0], 0xcb);
  assert.equal(encodeMinimal({ $float: "-Infinity" })[0], 0xcb);
  assert.throws(() => encodeMinimal({ $float: "nope" }), MsgPackError);
});

// ---------------------------------------------------------------------------
// Strings (strict UTF-8) and binaries
// ---------------------------------------------------------------------------

test("str families decode and choose minimal headers", () => {
  assert.equal(auditMsgPack(Buffer.from([0xa3, 0x61, 0x62, 0x63])).value, "abc");
  const long32 = "x".repeat(32);
  const s8 = Buffer.concat([Buffer.from([0xd9, 32]), Buffer.from(long32)]);
  const rep8 = auditMsgPack(s8);
  assert.equal(rep8.value, long32);
  assert.equal(rep8.is_minimal, false); // fixstr max is 31 bytes
  assert.equal(rep8.minimal_bytes, 33);
  // Unicode multi-byte content round-trips.
  const uni = "héllo→世界😀";
  const enc = encodeMinimal(uni);
  assert.equal(auditMsgPack(enc).value, uni);
});

test("invalid UTF-8 is rejected in every shape", () => {
  expectReject([0xa2, 0xc0, 0x80], "overlong null");
  expectReject([0xa3, 0xed, 0xa0, 0x80], "surrogate");
  expectReject([0xa4, 0xf4, 0x90, 0x80, 0x80], "above U+10FFFF");
  expectReject([0xa2, 0xe2, 0x28], "bad continuation");
  expectReject([0xa2, 0xe2, 0x9c], "truncated sequence");
  expectReject([0xd9, 0x03, 0xe0, 0x80, 0x80], "overlong inside str8");
  expectReject([0xa1, 0xff], "illegal lead byte");
});

test("bin 8/16/32 decode to $bin hex and canonicalize headers", () => {
  const payload = Buffer.from([0xde, 0xad, 0xbe, 0xef]);
  assert.deepEqual(auditMsgPack(Buffer.concat([Buffer.from([0xc4, 4]), payload])).value,
    { $bin: "deadbeef" });
  const wide = Buffer.concat([Buffer.from([0xc5, 0x00, 0x04]), payload]);
  const rep = auditMsgPack(wide);
  assert.equal(rep.is_minimal, false);
  assert.deepEqual([...encodeMinimal(rep.value)], [0xc4, 0x04, 0xde, 0xad, 0xbe, 0xef]);
  assert.throws(() => encodeMinimal({ $bin: "abc" }), MsgPackError);
});

// ---------------------------------------------------------------------------
// Arrays and maps (duplicate key rejection)
// ---------------------------------------------------------------------------

test("array header families and map ordering are preserved", () => {
  const rep = auditMsgPack(Buffer.from([0xdc, 0x00, 0x02, 0x01, 0x02]));
  assert.deepEqual(rep.value, [1, 2]);
  assert.equal(rep.is_minimal, false); // array16 for 2 elements
  assert.deepEqual([...encodeMinimal(rep.value)], [0x92, 0x01, 0x02]);

  const map = { $map: [["b", 1], ["a", 2], ["c", 3]] };
  const enc = encodeMinimal(map);
  assert.deepEqual(auditMsgPack(enc).value, map); // entry order retained
});

test("duplicate map keys are rejected even across different wire encodings", () => {
  expectReject([0x82, 0xa1, 0x78, 0x01, 0xa1, 0x78, 0x02], "identical fixstr keys");
  // "a" as fixstr then as str8 -> identical canonical key bytes.
  expectReject([0x82, 0xa1, 0x61, 0x01, 0xd9, 0x01, 0x61, 0x02], "cross-family duplicate");
});

// ---------------------------------------------------------------------------
// Extensions
// ---------------------------------------------------------------------------

test("fixext 1/2/4/8/16 and ext 8/16/32 decode as generic ext", () => {
  const sizes = [
    [0xd4, 1], [0xd5, 2], [0xd6, 4], [0xd7, 8], [0xd8, 16],
  ];
  for (const [head, size] of sizes) {
    const body = Buffer.from(Array.from({ length: size }, (_, k) => k));
    const rep = auditMsgPack(Buffer.concat([Buffer.from([head, 42]), body]));
    assert.deepEqual(rep.value, { $ext: 42, hex: body.toString("hex") });
    assert.equal(rep.is_minimal, true);
    assert.equal(rep.stats.exts, 1);
  }
  const ext8 = Buffer.concat([Buffer.from([0xc7, 0x05, 0x2a]), Buffer.from([1, 2, 3, 4, 5])]);
  assert.deepEqual(auditMsgPack(ext8).value, { $ext: 42, hex: "0102030405" });
});

test("ext types round-trip through the public encoder", () => {
  const enc = encodeMinimal({ $ext: -5, hex: "01020304" });
  assert.deepEqual([...enc], [0xd6, 0xfb, 0x01, 0x02, 0x03, 0x04]);
  assert.throws(() => encodeMinimal({ $ext: 200, hex: "00" }), MsgPackError);
});

// ---------------------------------------------------------------------------
// Official Timestamp extension type -1 (32 / 64 / 96)
// ---------------------------------------------------------------------------

test("timestamp 32/64/96 decode with seconds and nanoseconds", () => {
  const t32 = Buffer.from([0xd6, 0xff, 0x65, 0x53, 0xf1, 0x00]);
  assert.deepEqual(auditMsgPack(t32).value,
    { $timestamp: { seconds: 1700000000, nanoseconds: 0, bits: 32 } });

  const t64 = Buffer.alloc(10);
  t64[0] = 0xd7; t64[1] = 0xff;
  t64.writeBigUInt64BE((123456789n << 34n) | 8589934691n, 2);
  assert.deepEqual(auditMsgPack(t64).value, {
    $timestamp: { seconds: { $int: "8589934691" }, nanoseconds: 123456789, bits: 64 },
  });

  const t96 = Buffer.alloc(15);
  t96[0] = 0xc7; t96[1] = 0x0c; t96[2] = 0xff;
  t96.writeUInt32BE(500000000, 3);
  t96.writeBigInt64BE(-86400n, 7);
  assert.deepEqual(auditMsgPack(t96).value, {
    $timestamp: { seconds: -86400, nanoseconds: 500000000, bits: 96 },
  });
});

test("timestamp canonicalization picks 32 then 64 then 96", () => {
  assert.deepEqual([...encodeMinimal({ $timestamp: { seconds: 0, nanoseconds: 0 } })],
    [0xd6, 0xff, 0, 0, 0, 0]);
  const enc64 = encodeMinimal({ $timestamp: { seconds: 4294967296, nanoseconds: 1 } });
  assert.equal(enc64[0], 0xd7);
  // Negative seconds with non-zero ns cannot fit timestamp 64's 34-bit field.
  const enc96 = encodeMinimal({ $timestamp: { seconds: -86400, nanoseconds: 500000000 } });
  assert.deepEqual([...enc96], [
    0xc7, 0x0c, 0xff, 0x1d, 0xcd, 0x65, 0x00,
    0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xea, 0xe0,
  ]);
  assert.throws(
    () => encodeMinimal({ $timestamp: { seconds: 0, nanoseconds: 1_000_000_000 } }),
    MsgPackError,
  );
});

test("malformed timestamps are rejected", () => {
  const badNs64 = Buffer.alloc(10);
  badNs64[0] = 0xd7; badNs64[1] = 0xff;
  badNs64.writeBigUInt64BE(1_000_000_000n << 34n, 2);
  expectReject([...badNs64], "ts64 ns >= 1e9");

  const badNs96 = Buffer.alloc(15);
  badNs96[0] = 0xc7; badNs96[1] = 0x0c; badNs96[2] = 0xff;
  badNs96.writeUInt32BE(1_000_000_000, 3);
  expectReject([...badNs96], "ts96 ns >= 1e9");

  expectReject([0xd4, 0xff, 0x00], "timestamp type with 1-byte payload");
  expectReject([0xd8, 0xff, ...Buffer.alloc(16)], "timestamp type with 16-byte payload");
  expectReject([0xc7, 0x03, 0xff, 0, 0, 0], "timestamp type with 3-byte payload");
});

// ---------------------------------------------------------------------------
// Structural / framing validation
// ---------------------------------------------------------------------------

test("reserved byte 0xC1 is rejected", () => {
  expectReject([0xc1], "reserved root");
  expectReject([0x92, 0x01, 0xc1], "reserved inside array");
});

test("truncated inputs of every family throw", () => {
  const truncated = [
    [0xcc], [0xcd, 0x01], [0xce, 0, 0, 1], [0xcf, ...Buffer.alloc(7)],
    [0xd3, ...Buffer.alloc(7)], [0xca, 0, 0, 0], [0xcb, ...Buffer.alloc(7)],
    [0xa3, 0x61, 0x62], [0xd9, 0x05, 0x61, 0x62, 0x63],
    [0xc4, 0x03, 1, 2], [0x92, 0x01], [0x81, 0xa1, 0x78],
    [0xd4, 0x05], [0xc7, 0x04, 0x2a, 1, 2],
  ];
  for (const bytes of truncated) expectReject(bytes, "truncated");
  expectReject([], "empty buffer");
});

test("trailing bytes after the top-level value are rejected", () => {
  expectReject([0x01, 0x02], "trailing scalar");
  expectReject([0x80, 0xc0], "trailing after empty map");
});

test("nil/bool and empty containers behave correctly", () => {
  assert.equal(auditMsgPack(Buffer.from([0xc0])).value, null);
  assert.equal(auditMsgPack(Buffer.from([0xc2])).value, false);
  assert.equal(auditMsgPack(Buffer.from([0xc3])).value, true);
  assert.deepEqual(auditMsgPack(Buffer.from([0x80])).value, { $map: [] });
  assert.deepEqual(auditMsgPack(Buffer.from([0x90])).value, []);
});

test("deeply nested and heterogeneous structures round-trip", () => {
  const value = {
    $map: [
      ["big", { $int: "18446744073709551615" }],
      ["neg", { $int: "-9223372036854775808" }],
      ["mix", [null, true, false, 1.5, "s", { $bin: "00ff" }]],
      ["ts", { $timestamp: { seconds: -86400, nanoseconds: 500000000 } }],
      ["ext", { $ext: 42, hex: "01020304" }],
    ],
  };
  const wire = encodeMinimal(value);
  const rep = auditMsgPack(wire);
  assert.equal(rep.is_minimal, true);
  assert.deepEqual(rep.value, value);
});

test("audited view (including $int timestamp seconds) re-encodes losslessly", () => {
  // A timestamp whose seconds exceed JS safe-integer range comes back as
  // {"$int": "..."}; feeding that straight back into encodeMinimal must work.
  const hugeSec = 8000000000000000000n; // > 2^53, within int64 seconds and beyond 34-bit ts64
  const wire = (() => {
    const b = Buffer.alloc(15);
    b[0] = 0xc7; b[1] = 0x0c; b[2] = 0xff;
    b.writeUInt32BE(123, 3);
    b.writeBigInt64BE(hugeSec, 7);
    return b;
  })();
  const first = auditMsgPack(wire);
  assert.deepEqual(first.value.$timestamp.seconds, { $int: hugeSec.toString() });
  const reEncoded = encodeMinimal(first.value);
  const second = auditMsgPack(reEncoded);
  assert.deepEqual(second.value, first.value);
  assert.equal(second.is_minimal, true);
});

test("BigInt, Buffer and plain values are accepted by the public encoder", () => {
  assert.deepEqual([...encodeMinimal(255n)], [0xcc, 0xff]);
  assert.deepEqual([...encodeMinimal(Buffer.from([1, 2]))], [0xc4, 0x02, 0x01, 0x02]);
  assert.deepEqual([...encodeMinimal(new Uint8Array([1, 2]))], [0xc4, 0x02, 0x01, 0x02]);
  assert.throws(() => encodeMinimal(undefined), MsgPackError);
  assert.throws(() => encodeMinimal({ weird: true }), MsgPackError);
  assert.throws(() => encodeMinimal({ $int: "not-a-number" }), MsgPackError);
});

