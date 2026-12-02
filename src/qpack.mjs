// Basic QPACK static-index and plain literal field decoder.

const STATIC_TABLE = [
  [":authority", ""], [":path", "/"], ["age", "0"], ["content-disposition", ""],
  ["content-length", "0"], ["cookie", ""], ["date", ""], ["etag", ""],
  ["if-modified-since", ""], ["if-none-match", ""], ["last-modified", ""], ["link", ""],
  ["location", ""], ["referer", ""], ["set-cookie", ""], [":method", "CONNECT"],
  [":method", "DELETE"], [":method", "GET"], [":method", "HEAD"], [":method", "OPTIONS"],
  [":method", "POST"], [":method", "PUT"], [":scheme", "http"], [":scheme", "https"],
  [":status", "103"], [":status", "200"],
];

export class QpackError extends Error {
  constructor(msg) { super(msg); this.name = "QpackError"; }
}

function decodeInt(buf, pos, prefixBits) {
  if (pos >= buf.length) throw new QpackError("unexpected end of buffer");
  return [buf[pos] & ((1 << prefixBits) - 1), pos + 1];
}

function decodePlainString(buf, pos, prefixBits = 8) {
  if (pos >= buf.length) throw new QpackError("unexpected end of string");
  if ((buf[pos] & (1 << (prefixBits - 1))) !== 0) throw new QpackError("huffman decoding unavailable");
  const [len, next] = decodeInt(buf, pos, prefixBits - 1);
  if (next + len > buf.length) throw new QpackError("truncated string");
  return [buf.subarray(next, next + len).toString("utf8"), next + len];
}

export function decodeSession(payload) {
  const name = String(payload?.name ?? "unnamed");
  try {
    if (!Array.isArray(payload?.events)) throw new QpackError("events must be an array");
    const sections = [];
    for (const ev of payload.events) {
      if (ev.type === "encoder") throw new QpackError("encoder stream unavailable");
      if (ev.type !== "section") throw new QpackError("unknown event");
      const buf = Buffer.from(String(ev.hex).replace(/\s+/g, ""), "hex");
      let pos = 0, ric, delta;
      [ric, pos] = decodeInt(buf, pos, 8);
      [delta, pos] = decodeInt(buf, pos, 7);
      const headers = [];
      while (pos < buf.length) {
        const b = buf[pos];
        if ((b & 0xc0) === 0xc0) {
          let idx;
          [idx, pos] = decodeInt(buf, pos, 6);
          if (idx >= STATIC_TABLE.length) throw new QpackError(`static index ${idx} out of range`);
          headers.push([...STATIC_TABLE[idx]]);
        } else if ((b & 0xd0) === 0x50) {
          let idx, val;
          [idx, pos] = decodeInt(buf, pos, 4);
          if (idx >= STATIC_TABLE.length) throw new QpackError(`static index ${idx} out of range`);
          [val, pos] = decodePlainString(buf, pos, 8);
          headers.push([STATIC_TABLE[idx][0], val]);
        } else if ((b & 0xe0) === 0x20) {
          let k, v;
          [k, pos] = decodePlainString(buf, pos, 4);
          [v, pos] = decodePlainString(buf, pos, 8);
          headers.push([k, v]);
        } else {
          throw new QpackError("dynamic reference unavailable");
        }
      }
      sections.push({ stream_id: ev.stream_id, required_insert_count: ric, base: ric + delta, headers, never_indexed: [] });
    }
    return {
      name, valid: true, error: null, sections,
      table: { capacity: 0, size: 0, insert_count: 0, dropped_count: 0, entries: [] },
    };
  } catch (err) {
    if (err instanceof QpackError) return { name, valid: false, error: err.message, sections: [], table: null };
    throw err;
  }
}
