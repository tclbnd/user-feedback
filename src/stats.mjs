import { FNV_INIT, fnvByte, fnvString, fnvHex } from './fnv.mjs';

// Shared deterministic statistics + checksum accumulator. Multiple JSON
// parsers (e.g. one fresh parser per SSE event) can share one Stats object so
// the event stream checksum is continuous across frames.
export class Stats {
  constructor() {
    this.frames = 0;
    this.events = 0;
    this.strings = 0;
    this.numbers = 0;
    this.objects = 0;
    this.arrays = 0;
    this.maxDepthSeen = 0;
    this.hash = FNV_INIT.slice();
  }

  // Each incremental structural event updates the hash over
  // (event_type, 0x00, value_repr, 0x00) so concatenation is unambiguous.
  ev(type, repr) {
    this.events++;
    const h = this.hash;
    fnvString(h, type);
    fnvByte(h, 0);
    fnvString(h, repr);
    fnvByte(h, 0);
  }

  checksum() {
    return fnvHex(this.hash);
  }

  serialize() {
    return {
      f: this.frames,
      e: this.events,
      s: this.strings,
      n: this.numbers,
      o: this.objects,
      a: this.arrays,
      md: this.maxDepthSeen,
      h: this.hash.slice(),
    };
  }

  static from(o) {
    const st = new Stats();
    st.frames = o.f;
    st.events = o.e;
    st.strings = o.s;
    st.numbers = o.n;
    st.objects = o.o;
    st.arrays = o.a;
    st.maxDepthSeen = o.md;
    st.hash = o.h.slice();
    return st;
  }
}
