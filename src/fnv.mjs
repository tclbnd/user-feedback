// 64-bit FNV-1a implemented with four 16-bit limbs (no BigInt, zero deps).
// State shape: [l0, l1, l2, l3] little-endian base-65536 limbs.
// Prime 0x100000001b3 = 2^40 + 0x1b3 => limbs [0x01b3, 0, 0x0100, 0].

export const FNV_INIT = [0x2325, 0x8422, 0x9ce4, 0xcbf2];
const P0 = 0x01b3;
const P2 = 0x0100; // coefficient of 65536^2 (i.e. 2^32) inside 2^40

export function fnvByte(h, b) {
  const h0 = h[0] ^ b;
  const h1 = h[1];
  const h2 = h[2];
  const h3 = h[3];
  let t = h0 * P0;
  const r0 = t % 65536;
  let c = (t - r0) / 65536;
  t = h1 * P0 + c;
  const r1 = t % 65536;
  c = (t - r1) / 65536;
  t = h0 * P2 + h2 * P0 + c;
  const r2 = t % 65536;
  c = (t - r2) / 65536;
  t = h1 * P2 + h3 * P0 + c;
  const r3 = t % 65536;
  h[0] = r0;
  h[1] = r1;
  h[2] = r2;
  h[3] = r3;
}

// Hash an arbitrary JS string as strict UTF-8 bytes. Values produced by the
// parsers are always well-formed Unicode; lone surrogates are encoded like
// the strict decoder would treat a raw surrogate sequence.
export function fnvString(h, s) {
  const n = s.length;
  for (let i = 0; i < n; i++) {
    const c = s.charCodeAt(i);
    if (c < 0x80) {
      fnvByte(h, c);
    } else if (c < 0x800) {
      fnvByte(h, 0xc0 | (c >> 6));
      fnvByte(h, 0x80 | (c & 0x3f));
    } else if (c >= 0xd800 && c <= 0xdbff && i + 1 < n) {
      const d = s.charCodeAt(i + 1);
      if (d >= 0xdc00 && d <= 0xdfff) {
        const cp = 0x10000 + ((c - 0xd800) << 10) + (d - 0xdc00);
        fnvByte(h, 0xf0 | (cp >> 18));
        fnvByte(h, 0x80 | ((cp >> 12) & 0x3f));
        fnvByte(h, 0x80 | ((cp >> 6) & 0x3f));
        fnvByte(h, 0x80 | (cp & 0x3f));
        i++;
        continue;
      }
      fnvByte(h, 0xed);
      fnvByte(h, 0xa0 | ((c >> 6) & 0x1f));
      fnvByte(h, 0x80 | (c & 0x3f));
    } else {
      fnvByte(h, 0xe0 | (c >> 12));
      fnvByte(h, 0x80 | ((c >> 6) & 0x3f));
      fnvByte(h, 0x80 | (c & 0x3f));
    }
  }
}

export function fnvHex(h) {
  return (
    h[3].toString(16).padStart(4, '0') +
    h[2].toString(16).padStart(4, '0') +
    h[1].toString(16).padStart(4, '0') +
    h[0].toString(16).padStart(4, '0')
  );
}
