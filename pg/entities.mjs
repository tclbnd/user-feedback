import { HTML5_ENTITIES } from './entities-map.mjs';

const HEX_DIGIT = (c) => (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
const NAME_CHAR = (c) => (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');

// One pass of HTML5-style entity decoding (named + decimal/hex numeric).
export function decodeEntitiesOnce(s) {
  const src = String(s);
  const n = src.length;
  let out = '';
  let i = 0;
  while (i < n) {
    const ch = src[i];
    if (ch !== '&') { out += ch; i += 1; continue; }
    // Numeric character reference: &#digits; or &#xhex;
    if (src[i + 1] === '#') {
      let j = i + 2;
      let hex = false;
      if (src[j] === 'x' || src[j] === 'X') { hex = true; j += 1; }
      const start = j;
      while (j < n && HEX_DIGIT(src[j])) j += 1;
      const digits = src.slice(start, j);
      if (digits.length > 0 && src[j] === ';') {
        const code = hex ? parseInt(digits, 16) : parseInt(digits, 10);
        if (code > 0 && code <= 0x10FFFF && !(code >= 0xD800 && code <= 0xDFFF)) {
          out += String.fromCodePoint(code);
          i = j + 1;
          continue;
        }
      }
      out += '&';
      i += 1;
      continue;
    }
    // Named character reference: &name; (semicolon preferred) then legacy bare &name
    let j = i + 1;
    while (j < n && NAME_CHAR(src[j])) j += 1;
    const name = src.slice(i + 1, j);
    if (name.length > 0) {
      if (src[j] === ';') {
        const val = HTML5_ENTITIES.get(name);
        if (val !== undefined) { out += val; i = j + 1; continue; }
      }
      const bare = HTML5_ENTITIES.get(name);
      if (bare !== undefined) { out += bare; i = j; continue; }
    }
    out += '&';
    i += 1;
  }
  return out;
}

// Repeated decoding until a fixed point (handles multi-layer encoding).
export function decodeEntitiesDeep(s, maxRounds = 16) {
  let cur = String(s);
  for (let r = 0; r < maxRounds; r += 1) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) return cur;
    cur = next;
  }
  return cur;
}
