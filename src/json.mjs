import { Utf8Decoder, Utf8Error } from './utf8.mjs';
import { Stats } from './stats.mjs';

export class JsonError extends Error {
  constructor(msg) {
    super(msg || 'INVALID');
    this.name = 'JsonError';
  }
}

const WS = (cp) => cp === 0x20 || cp === 0x09 || cp === 0x0a || cp === 0x0d;
const DIGIT = (cp) => cp >= 0x30 && cp <= 0x39;
const HEX = (cp) =>
  (cp >= 0x30 && cp <= 0x39) ||
  (cp >= 0x41 && cp <= 0x46) ||
  (cp >= 0x61 && cp <= 0x66);

const SIMPLE_ESC = {
  0x22: '"',
  0x5c: '\\',
  0x2f: '/',
  0x62: '\b',
  0x66: '\f',
  0x6e: '\n',
  0x72: '\r',
  0x74: '\t',
};

// Strict incremental RFC 8259 parser over arbitrary byte fragments.
// All state is plain data and can be snapshotted / restored mid-stream,
// including partial UTF-8, partial escapes, surrogate pairs and numbers.
export class JsonParser {
  constructor(opts = {}) {
    this.maxDepth = opts.maxDepth ?? 64;
    this.multi = !!opts.multi; // NDJSON-style multiple top-level values
    this.stats = opts.stats ?? new Stats();
    this.utf8 = new Utf8Decoder();
    this._onCp = (cp) => this._handle(cp);

    this.state = 'ROOT_PRE';
    this.stack = []; // {t:'o'|'a', s:'first'|'more'|'after', keys:string[]}
    this.pendingKey = null;
    this.rootDone = false;

    this.str = '';
    this.strRole = 'value';
    this.hexN = 0;
    this.hexV = 0;
    this.highSur = -1;

    this.num = '';
    this.nstate = '';

    this.lit = '';
    this.litIdx = 0;
  }

  // ---- public byte / batch API -------------------------------------------
  writeByte(byte) {
    this.utf8.feed(byte, this._onCp);
  }

  writeBytes(bytes) {
    for (let i = 0; i < bytes.length; i++) this.writeByte(bytes[i]);
  }

  writeString(str) {
    const buf = Buffer.from(str, 'utf8');
    this.writeBytes(buf);
  }

  end() {
    try {
      this.utf8.end();
    } catch {
      throw new JsonError();
    }
    // A root-level number may be terminated by EOF.
    if (this.state === 'NUM' && this.stack.length === 0) {
      const ns = this.nstate;
      if (ns === 'zero' || ns === 'int' || ns === 'frac' || ns === 'expDigits') {
        this.stats.numbers++;
        this.stats.ev('number', this.num);
        this._rootComplete();
      } else {
        throw new JsonError();
      }
    }
    if (this.state === 'ROOT_PRE' || this.state === 'BETWEEN') {
      if (this.multi) return; // zero or more top-level values
      throw new JsonError();
    }
    if (this.state === 'ROOT_AFTER') return;
    throw new JsonError();
  }

  // ---- state machine ------------------------------------------------------
  _handle(cp) {
    switch (this.state) {
      case 'ROOT_PRE':
        if (WS(cp)) return;
        this._startValue(cp);
        return;
      case 'VALUE':
        if (WS(cp)) return;
        this._startValue(cp);
        return;
      case 'BETWEEN':
        if (WS(cp)) return;
        this._startValue(cp);
        return;
      case 'ROOT_AFTER':
        if (WS(cp)) return;
        throw new JsonError();
      case 'OKEY':
        this._objectKey(cp);
        return;
      case 'COLON':
        if (WS(cp)) return;
        if (cp !== 0x3a) throw new JsonError();
        this.state = 'VALUE';
        return;
      case 'AVAL_OR_END':
        if (WS(cp)) return;
        if (cp === 0x5d) {
          this._closeArray();
          return;
        }
        this._startValue(cp);
        return;
      case 'AFTER':
        this._afterValue(cp);
        return;
      case 'STRING':
        this._stringChar(cp);
        return;
      case 'ESC':
        this._escapeChar(cp);
        return;
      case 'UHEX':
      case 'LOWHEX':
        this._hexChar(cp);
        return;
      case 'LOWREQ':
        if (cp !== 0x5c) throw new JsonError();
        this.state = 'LOWESC';
        return;
      case 'LOWESC':
        if (cp !== 0x75) throw new JsonError();
        this.hexN = 0;
        this.hexV = 0;
        this.state = 'LOWHEX';
        return;
      case 'NUM':
        this._numChar(cp);
        return;
      case 'LIT':
        this._litChar(cp);
        return;
      default:
        throw new JsonError();
    }
  }

  _startValue(cp) {
    switch (cp) {
      case 0x7b: // {
        this._pushObject();
        return;
      case 0x5b: // [
        this._pushArray();
        return;
      case 0x22: // "
        this.str = '';
        this.strRole = 'value';
        this.highSur = -1;
        this.state = 'STRING';
        return;
      case 0x2d: // -
        this.num = '-';
        this.nstate = 'sign';
        this.state = 'NUM';
        return;
      case 0x30:
        this.num = '0';
        this.nstate = 'zero';
        this.state = 'NUM';
        return;
      case 0x74: // t
        this.lit = 'true';
        this.litIdx = 1;
        this.state = 'LIT';
        return;
      case 0x66: // f
        this.lit = 'false';
        this.litIdx = 1;
        this.state = 'LIT';
        return;
      case 0x6e: // n
        this.lit = 'null';
        this.litIdx = 1;
        this.state = 'LIT';
        return;
      default:
        if (cp >= 0x31 && cp <= 0x39) {
          this.num = String.fromCharCode(cp);
          this.nstate = 'int';
          this.state = 'NUM';
          return;
        }
        throw new JsonError();
    }
  }

  _pushObject() {
    if (this.stack.length + 1 > this.maxDepth) throw new JsonError();
    this.stats.objects++;
    this.stats.ev('start_object', '');
    this.stack.push({ t: 'o', s: 'first', keys: [] });
    if (this.stack.length > this.stats.maxDepthSeen) {
      this.stats.maxDepthSeen = this.stack.length;
    }
    this.state = 'OKEY';
  }

  _pushArray() {
    if (this.stack.length + 1 > this.maxDepth) throw new JsonError();
    this.stats.arrays++;
    this.stats.ev('start_array', '');
    this.stack.push({ t: 'a', s: 'first', keys: null });
    if (this.stack.length > this.stats.maxDepthSeen) {
      this.stats.maxDepthSeen = this.stack.length;
    }
    this.state = 'AVAL_OR_END';
  }

  _objectKey(cp) {
    const f = this.stack[this.stack.length - 1];
    if (WS(cp)) return;
    if (cp === 0x7d) {
      if (f.s !== 'first') throw new JsonError(); // trailing comma
      this._closeObject();
      return;
    }
    if (cp !== 0x22) throw new JsonError();
    this.str = '';
    this.strRole = 'key';
    this.highSur = -1;
    this.state = 'STRING';
  }

  _stringChar(cp) {
    if (cp === 0x22) {
      this._finishString();
      return;
    }
    if (cp === 0x5c) {
      this.state = 'ESC';
      return;
    }
    if (cp < 0x20) throw new JsonError(); // raw control char
    this.str += String.fromCharCode(cp);
  }

  _escapeChar(cp) {
    const simple = SIMPLE_ESC[cp];
    if (simple !== undefined) {
      this.str += simple;
      this.state = 'STRING';
      return;
    }
    if (cp === 0x75) {
      this.hexN = 0;
      this.hexV = 0;
      this.state = 'UHEX';
      return;
    }
    throw new JsonError();
  }

  _hexChar(cp) {
    if (!HEX(cp)) throw new JsonError();
    let d;
    if (cp <= 0x39) d = cp - 0x30;
    else if (cp <= 0x46) d = cp - 0x41 + 10;
    else d = cp - 0x61 + 10;
    this.hexV = (this.hexV << 4) | d;
    this.hexN++;
    if (this.hexN < 4) return;
    const v = this.hexV;
    if (this.state === 'UHEX') {
      if (v >= 0xd800 && v <= 0xdbff) {
        this.highSur = v;
        this.state = 'LOWREQ';
        return;
      }
      if (v >= 0xdc00 && v <= 0xdfff) throw new JsonError(); // lone low
      this.str += String.fromCharCode(v);
      this.state = 'STRING';
      return;
    }
    // LOWHEX
    if (!(v >= 0xdc00 && v <= 0xdfff)) throw new JsonError();
    const hi = this.highSur;
    const cpv = 0x10000 + ((hi - 0xd800) << 10) + (v - 0xdc00);
    this.str += String.fromCodePoint(cpv);
    this.highSur = -1;
    this.state = 'STRING';
  }

  _finishString() {
    if (this.strRole === 'key') {
      const f = this.stack[this.stack.length - 1];
      if (!f || f.t !== 'o') throw new JsonError();
      const key = this.str;
      for (let i = 0; i < f.keys.length; i++) {
        if (f.keys[i] === key) throw new JsonError(); // duplicate key
      }
      f.keys.push(key);
      this.pendingKey = key;
      f.s = 'value';
      this.stats.ev('key', key);
      this.state = 'COLON';
      return;
    }
    this.stats.strings++;
    this.stats.ev('string', this.str);
    this._completeValue();
  }

  _numChar(cp) {
    switch (this.nstate) {
      case 'sign':
        if (cp === 0x30) {
          this.num += '0';
          this.nstate = 'zero';
          return;
        }
        if (cp >= 0x31 && cp <= 0x39) {
          this.num += String.fromCharCode(cp);
          this.nstate = 'int';
          return;
        }
        throw new JsonError();
      case 'zero':
        if (cp === 0x2e) {
          this.num += '.';
          this.nstate = 'fracStart';
          return;
        }
        if (cp === 0x65 || cp === 0x45) {
          this.num += String.fromCharCode(cp);
          this.nstate = 'expStart';
          return;
        }
        if (DIGIT(cp)) throw new JsonError(); // leading zero
        this._terminateNumber(cp);
        return;
      case 'int':
        if (DIGIT(cp)) {
          this.num += String.fromCharCode(cp);
          return;
        }
        if (cp === 0x2e) {
          this.num += '.';
          this.nstate = 'fracStart';
          return;
        }
        if (cp === 0x65 || cp === 0x45) {
          this.num += String.fromCharCode(cp);
          this.nstate = 'expStart';
          return;
        }
        this._terminateNumber(cp);
        return;
      case 'fracStart':
        if (!DIGIT(cp)) throw new JsonError();
        this.num += String.fromCharCode(cp);
        this.nstate = 'frac';
        return;
      case 'frac':
        if (DIGIT(cp)) {
          this.num += String.fromCharCode(cp);
          return;
        }
        if (cp === 0x65 || cp === 0x45) {
          this.num += String.fromCharCode(cp);
          this.nstate = 'expStart';
          return;
        }
        this._terminateNumber(cp);
        return;
      case 'expStart':
      case 'expSign':
        if (cp === 0x2b || cp === 0x2d) {
          if (this.nstate !== 'expStart') throw new JsonError();
          this.num += String.fromCharCode(cp);
          this.nstate = 'expSign';
          return;
        }
        if (!DIGIT(cp)) throw new JsonError();
        this.num += String.fromCharCode(cp);
        this.nstate = 'expDigits';
        return;
      case 'expDigits':
        if (DIGIT(cp)) {
          this.num += String.fromCharCode(cp);
          return;
        }
        this._terminateNumber(cp);
        return;
      default:
        throw new JsonError();
    }
  }

  _terminateNumber(cp) {
    this.stats.numbers++;
    this.stats.ev('number', this.num);
    this._completeValue();
    this._handle(cp);
  }

  _litChar(cp) {
    const expected = this.lit.charCodeAt(this.litIdx);
    if (cp !== expected) throw new JsonError();
    this.litIdx++;
    if (this.litIdx === this.lit.length) {
      const word = this.lit;
      if (word === 'null') {
        this.stats.ev('null', 'null');
      } else {
        this.stats.ev('bool', word);
      }
      this._completeValue();
    }
  }

  _closeObject() {
    const f = this.stack.pop();
    if (!f || f.t !== 'o') throw new JsonError();
    this.stats.ev('end_object', '');
    if (this.stack.length === 0) this._rootComplete();
    else this._completeValue();
  }

  _closeArray() {
    const f = this.stack.pop();
    if (!f || f.t !== 'a') throw new JsonError();
    this.stats.ev('end_array', '');
    if (this.stack.length === 0) this._rootComplete();
    else this._completeValue();
  }

  _completeValue() {
    if (this.stack.length === 0) {
      this._rootComplete();
      return;
    }
    const f = this.stack[this.stack.length - 1];
    f.s = 'after';
    this.state = 'AFTER';
  }

  _rootComplete() {
    this.rootDone = true;
    this.stats.frames++;
    if (this.multi) {
      this.state = 'BETWEEN';
    } else {
      this.state = 'ROOT_AFTER';
    }
  }

  _afterValue(cp) {
    if (this.stack.length === 0) {
      if (WS(cp)) {
        if (this.multi) this.state = 'BETWEEN';
        return;
      }
      throw new JsonError();
    }
    const f = this.stack[this.stack.length - 1];
    if (WS(cp)) return;
    if (f.t === 'o') {
      if (cp === 0x2c) {
        f.s = 'more';
        this.state = 'OKEY';
        return;
      }
      if (cp === 0x7d) {
        this._closeObject();
        return;
      }
      throw new JsonError();
    }
    // array
    if (cp === 0x2c) {
      f.s = 'more';
      this.state = 'VALUE';
      return;
    }
    if (cp === 0x5d) {
      this._closeArray();
      return;
    }
    throw new JsonError();
  }

  // ---- snapshot / restore -------------------------------------------------
  snapshot() {
    return {
      v: 1,
      md: this.maxDepth,
      mu: this.multi,
      u: this.utf8.getState(),
      st: this.state,
      stk: this.stack.map((f) => ({ t: f.t, s: f.s, k: f.keys })),
      pk: this.pendingKey,
      rd: this.rootDone,
      str: this.str,
      sr: this.strRole,
      hn: this.hexN,
      hv: this.hexV,
      hs: this.highSur,
      num: this.num,
      ns: this.nstate,
      lit: this.lit,
      li: this.litIdx,
      stats: this.stats.serialize(),
    };
  }

  static restore(o, stats) {
    const p = new JsonParser({
      maxDepth: o.md,
      multi: o.mu,
      stats: stats ?? Stats.from(o.stats),
    });
    p.utf8.setStateTuple(o.u);
    p.state = o.st;
    p.stack = o.stk.map((f) => ({ t: f.t, s: f.s, keys: f.k }));
    p.pendingKey = o.pk;
    p.rootDone = o.rd;
    p.str = o.str;
    p.strRole = o.sr;
    p.hexN = o.hn;
    p.hexV = o.hv;
    p.highSur = o.hs;
    p.num = o.num;
    p.nstate = o.ns;
    p.lit = o.lit;
    p.litIdx = o.li;
    return p;
  }
}
