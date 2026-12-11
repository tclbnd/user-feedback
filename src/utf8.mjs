// Strict incremental UTF-8 decoder with byte-at-a-time state.
// Rejects overlong encodings, surrogate code points, code points above
// U+10FFFF, stray continuation bytes, invalid lead bytes and truncated
// sequences at EOF. State is fully serialisable for snapshot/resume.
//
// This layer emits raw Unicode scalar code points. Pairing of JSON `\uXXXX`
// surrogate escapes is handled by the JSON parser, not here; raw CESU-8 /
// WTF-8 encodings of surrogates are rejected outright.

export class Utf8Error extends Error {
  constructor() {
    super('INVALID');
    this.name = 'Utf8Error';
  }
}

export class Utf8Decoder {
  constructor() {
    this.need = 0; // continuation bytes still required for current unit
    this.cp = 0; // accumulated code point bits
    this.min = 0; // smallest legal code point for this length (overlong guard)
    this.lo = 0; // minimum allowed value for the next continuation byte
  }

  setState(need, cp, min, lo) {
    this.need = need;
    this.cp = cp;
    this.min = min;
    this.lo = lo;
  }

  getState() {
    return [this.need, this.cp, this.min, this.lo];
  }

  setStateTuple(t) {
    this.need = t[0];
    this.cp = t[1];
    this.min = t[2];
    this.lo = t[3];
  }

  reset() {
    this.need = 0;
    this.cp = 0;
    this.min = 0;
    this.lo = 0;
  }

  // Feed one byte. On completion of a scalar, calls onCodePoint(cp).
  feed(byte, onCodePoint) {
    if (this.need === 0) {
      if (byte <= 0x7f) {
        onCodePoint(byte);
        return;
      }
      if (byte >= 0xc2 && byte <= 0xdf) {
        this.need = 1;
        this.cp = byte & 0x1f;
        this.min = 0x80;
        this.lo = 0x80;
        return;
      }
      if (byte >= 0xe0 && byte <= 0xef) {
        this.need = 2;
        this.cp = byte & 0x0f;
        this.min = 0x800;
        this.lo = byte === 0xe0 ? 0xa0 : 0x80; // overlong E0 80..9F
        if (byte === 0xed) this.lo = 0x80; // surrogates rejected at completion
        return;
      }
      if (byte >= 0xf0 && byte <= 0xf4) {
        this.need = 3;
        this.cp = byte & 0x07;
        this.min = 0x10000;
        this.lo = byte === 0xf0 ? 0x90 : 0x80; // overlong F0 80..8F
        return;
      }
      throw new Utf8Error();
    }
    if (byte < this.lo || byte > 0xbf) throw new Utf8Error();
    this.lo = 0x80;
    this.cp = (this.cp << 6) | (byte & 0x3f);
    this.need--;
    if (this.need === 0) {
      const cp = this.cp;
      if (cp < this.min || cp > 0x10ffff) throw new Utf8Error();
      if (cp >= 0xd800 && cp <= 0xdfff) throw new Utf8Error();
      onCodePoint(cp);
    }
  }

  // Throws if a partial multi-byte sequence is still buffered at EOF.
  end() {
    if (this.need !== 0) throw new Utf8Error();
  }
}
