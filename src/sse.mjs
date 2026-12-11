import { Utf8Decoder } from './utf8.mjs';
import { JsonParser, JsonError } from './json.mjs';
import { Stats } from './stats.mjs';

// Incremental WHATWG SSE reader. Handles CR / LF / CRLF line endings split
// across arbitrary chunk boundaries, comments, `event:` / `id:` / `data:`
// fields, multi-line data joined by '\n', empty-event skipping and the
// `[DONE]` sentinel. Each dispatched data payload is validated by a fresh
// strict single-value JSON parser sharing the global Stats accumulator.
export class SseParser {
  constructor(opts = {}) {
    this.maxDepth = opts.maxDepth ?? 64;
    this.stats = opts.stats ?? new Stats();
    this.utf8 = new Utf8Decoder();
    this._onCp = (cp) => this._handle(cp);

    this.line = '';
    this.pendingCR = false;
    this.dataLines = []; // array of data payloads for the current event
    this.eventName = null;
    this.id = null;
    this.haveField = false;
    this.done = false;
    this.stopped = false;
  }

  writeByte(byte) {
    this.utf8.feed(byte, this._onCp);
  }

  writeBytes(bytes) {
    for (let i = 0; i < bytes.length; i++) this.writeByte(bytes[i]);
  }

  _handle(cp) {
    if (this.stopped) return;
    if (this.pendingCR) {
      this.pendingCR = false;
      if (cp === 0x0a) return; // swallow LF of CRLF
    }
    if (cp === 0x0d) {
      this._finishLine();
      this.pendingCR = true;
      return;
    }
    if (cp === 0x0a) {
      this._finishLine();
      return;
    }
    this.line += String.fromCharCode(cp);
  }

  _finishLine() {
    const line = this.line;
    this.line = '';
    if (line.length === 0) {
      this._dispatch();
      return;
    }
    if (line.charCodeAt(0) === 0x3a) return; // comment
    const c = line.indexOf(':');
    let field;
    let value;
    if (c < 0) {
      field = line;
      value = '';
    } else {
      field = line.slice(0, c);
      value = line.slice(c + 1);
      if (value.charCodeAt(0) === 0x20) value = value.slice(1);
    }
    if (field === 'data') {
      this.dataLines.push(value);
      this.haveField = true;
    } else if (field === 'event') {
      this.eventName = value;
      this.haveField = true;
    } else if (field === 'id') {
      this.id = value;
      this.haveField = true;
    }
  }

  _dispatch() {
    if (this.dataLines.length === 0) {
      // empty event: reset metadata only
      this.eventName = null;
      this.id = null;
      return;
    }
    const data = this.dataLines.join('\n');
    this.dataLines = [];
    this.eventName = null;
    this.id = null;
    if (data.trim() === '[DONE]') {
      this.done = true;
      this.stopped = true;
      return;
    }
    const p = new JsonParser({ maxDepth: this.maxDepth, multi: false, stats: this.stats });
    try {
      p.writeString(data);
      p.end();
    } catch (e) {
      throw new JsonError();
    }
  }

  end() {
    if (this.stopped) return;
    try {
      this.utf8.end();
    } catch {
      throw new JsonError();
    }
    if (this.pendingCR) this.pendingCR = false;
    if (this.line.length > 0) this._finishLine();
    // Dispatch a trailing event with no terminating blank line.
    if (!this.stopped && this.dataLines.length > 0) this._dispatch();
  }

  snapshot() {
    return {
      v: 1,
      md: this.maxDepth,
      u: this.utf8.getState(),
      line: this.line,
      pcr: this.pendingCR,
      dl: this.dataLines,
      ev: this.eventName,
      id: this.id,
      hf: this.haveField,
      done: this.done,
      stopped: this.stopped,
      stats: this.stats.serialize(),
    };
  }

  static restore(o, stats) {
    const p = new SseParser({ maxDepth: o.md, stats: stats ?? Stats.from(o.stats) });
    p.utf8.setStateTuple(o.u);
    p.line = o.line;
    p.pendingCR = o.pcr;
    p.dataLines = o.dl.slice();
    p.eventName = o.ev;
    p.id = o.id;
    p.haveField = o.hf;
    p.done = o.done;
    p.stopped = o.stopped;
    return p;
  }
}
