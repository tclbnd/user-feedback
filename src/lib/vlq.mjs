// Standard SourceMap v3 Base64-VLQ codec (RFC-style continuation bit encoding).
// Every value is zig-zag encoded so negative deltas share the same byte format.

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_INDEX = (() => {
  const table = new Int8Array(128).fill(-1);
  for (let i = 0; i < 64; i++) table[B64.charCodeAt(i)] = i;
  return table;
})();

const VLQ_BASE_SHIFT = 5;
const VLQ_BASE = 1 << VLQ_BASE_SHIFT; // 32
const VLQ_BASE_MASK = VLQ_BASE - 1; // 31
const VLQ_CONTINUATION_BIT = VLQ_BASE; // 32

function toVLQSigned(value) {
  return value < 0 ? (-value << 1) + 1 : (value << 1) + 0;
}

function fromVLQSigned(value) {
  const isNegative = (value & 1) === 1;
  const shifted = value >> 1;
  return isNegative ? -shifted : shifted;
}

export function encodeVLQ(value) {
  let vlq = toVLQSigned(value);
  let out = '';
  do {
    let digit = vlq & VLQ_BASE_MASK;
    vlq >>>= 5;
    if (vlq > 0) digit |= VLQ_CONTINUATION_BIT;
    out += B64[digit];
  } while (vlq > 0);
  return out;
}

export function decodeVLQ(chars, pos) {
  let result = 0;
  let shift = 0;
  let continuation;
  do {
    if (pos >= chars.length) throw new Error('VLQ decode: unexpected end of mappings');
    const code = chars.charCodeAt(pos++);
    const digit = code < 128 ? B64_INDEX[code] : -1;
    if (digit < 0) throw new Error('VLQ decode: invalid base64 character');
    continuation = (digit & VLQ_CONTINUATION_BIT) !== 0;
    result += (digit & VLQ_BASE_MASK) << shift;
    shift += VLQ_BASE_SHIFT;
  } while (continuation);
  return { value: fromVLQSigned(result), pos };
}

// Encode one generated line as a single segment at generated column 0.
// Fields: [genCol(=0 always), sourceIdxDelta, origLine0BasedDelta, origColDelta].
export function encodeSegment(sourceIdxDelta, origLineDelta, origColDelta) {
  return (
    encodeVLQ(0) +
    encodeVLQ(sourceIdxDelta) +
    encodeVLQ(origLineDelta) +
    encodeVLQ(origColDelta)
  );
}

// Fully decode a mappings string into per-line lists of 4-tuples:
// [genCol, sourceIdx, origLine0Based, origCol] with running state resolved.
export function decodeMappings(mappings) {
  const lines = [];
  let currentLine = [];
  let genCol = 0;
  let sourceIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let pos = 0;
  const n = mappings.length;
  while (pos < n) {
    const ch = mappings[pos];
    if (ch === ';') {
      lines.push(currentLine);
      currentLine = [];
      // Per SourceMap v3 only the generated column resets on a new line;
      // source index / original line / original column keep running.
      genCol = 0;
      pos++;
      continue;
    }
    if (ch === ',') {
      pos++;
      continue;
    }
    let r = decodeVLQ(mappings, pos);
    genCol += r.value;
    pos = r.pos;
    r = decodeVLQ(mappings, pos);
    sourceIdx += r.value;
    pos = r.pos;
    r = decodeVLQ(mappings, pos);
    origLine += r.value;
    pos = r.pos;
    r = decodeVLQ(mappings, pos);
    origCol += r.value;
    pos = r.pos;
    currentLine.push([genCol, sourceIdx, origLine, origCol]);
  }
  lines.push(currentLine);
  return lines;
}
