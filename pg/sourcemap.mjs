// SourceMap v3 reverse tracing + park-key credential location.
// Supports flat VLQ mappings (1/4/5-field segments, cross-line cumulative
// state, negative deltas, per-line bad-row rollback isolation), nested
// indexed sections (inline maps + external urls, offset conversion, bad /
// out-of-range / cyclic section isolation), data-URL maps and sourceRoot
// merging (absolute URL / URL-style / absolute POSIX / relative to map dir).

import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { Buffer } from 'node:buffer';

export const CREDENTIAL_RE = /\bPARK_KEY_[A-Z0-9]{16,}\b/g;
const DATA_MAP_RE = /^data:application\/json(?:;[\w-]+=[\w.-]+)*;base64,([A-Za-z0-9+/]+={0,2})$/;
const DIRECTIVE_RE = /[#@]\s*sourceMappingURL\s*=\s*(\S+)\s*/g;
const LINE_BREAK_RE = /\r\n|\r|\n|\u2028|\u2029/g;

// ---- base64 ----------------------------------------------------------------

export function strictBase64Decode(val) {
  if (typeof val !== 'string') return null;
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(val)) return null;
  const len = val.length;
  if (len % 4 !== 0) return null;
  const padMatch = val.match(/=+$/);
  const pad = padMatch ? padMatch[0].length : 0;
  if (pad > 2) return null;
  let bytes;
  try {
    bytes = Buffer.from(val, 'base64');
  } catch {
    return null;
  }
  if (Buffer.from(bytes).toString('base64') !== val) return null; // canonical padding/bits
  return bytes;
}

// ---- line / column helpers (UTF-16 code units) -----------------------------

export function lineStarts(text) {
  const starts = [0];
  LINE_BREAK_RE.lastIndex = 0;
  let m;
  while ((m = LINE_BREAK_RE.exec(text)) !== null) starts.push(m.index + m[0].length);
  return starts;
}

export function indexToPosition(starts, idx) {
  let lo = 0;
  let hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= idx) lo = mid;
    else hi = mid - 1;
  }
  return { line1: lo + 1, column1: idx - starts[lo] + 1, line0: lo, col0: idx - starts[lo] };
}

export function splitLines(text) {
  const lines = [];
  let start = 0;
  LINE_BREAK_RE.lastIndex = 0;
  let m;
  while ((m = LINE_BREAK_RE.exec(text)) !== null) {
    lines.push(text.slice(start, m.index));
    start = m.index + m[0].length;
  }
  lines.push(text.slice(start));
  return lines;
}

// ---- JS lexer: string literal ranges + comments ----------------------------

export function scanJsSource(src) {
  const stringRanges = [];
  const comments = [];
  const n = src.length;
  let i = 0;
  let state = 'code'; // code | line | block | sq | dq | tpl
  let strStart = -1;
  let commentStart = -1;
  while (i < n) {
    const c = src[i];
    if (state === 'code') {
      if (c === '/' && src[i + 1] === '/') { state = 'line'; commentStart = i; i += 2; continue; }
      if (c === '/' && src[i + 1] === '*') { state = 'block'; commentStart = i; i += 2; continue; }
      if (c === "'") { state = 'sq'; strStart = i; i += 1; continue; }
      if (c === '"') { state = 'dq'; strStart = i; i += 1; continue; }
      if (c === '`') { state = 'tpl'; strStart = i; i += 1; continue; }
      i += 1;
      continue;
    }
    if (state === 'line') {
      if (c === '\n' || c === '\r' || c === '\u2028' || c === '\u2029') {
        comments.push({ text: src.slice(commentStart, i) });
        state = 'code';
      }
      i += 1;
      continue;
    }
    if (state === 'block') {
      if (c === '*' && src[i + 1] === '/') {
        comments.push({ text: src.slice(commentStart, i + 2) });
        state = 'code';
        i += 2;
        continue;
      }
      i += 1;
      continue;
    }
    // String/template body: backslash escapes the next char.
    if (c === '\\') { i += 2; continue; }
    if ((state === 'sq' && c === "'") || (state === 'dq' && c === '"') || (state === 'tpl' && c === '`')) {
      stringRanges.push([strStart, i + 1]);
      state = 'code';
    }
    i += 1;
  }
  if (state === 'line' || state === 'block') comments.push({ text: src.slice(commentStart) });
  if (state === 'sq' || state === 'dq' || state === 'tpl') stringRanges.push([strStart, n]);
  return { stringRanges, comments };
}

function indexInRanges(ranges, idx) {
  let lo = 0;
  let hi = ranges.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const [s, e] = ranges[mid];
    if (idx >= s && idx < e) return true;
    if (idx < s) hi = mid - 1;
    else lo = mid + 1;
  }
  return false;
}

export function extractDirectiveUrls(comments) {
  const urls = [];
  for (const cm of comments) {
    DIRECTIVE_RE.lastIndex = 0;
    let m;
    while ((m = DIRECTIVE_RE.exec(cm.text)) !== null) {
      urls.push(m[1].replace(/\*\/+$/, '').trim());
    }
  }
  return urls;
}

// ---- POSIX path normalization (logical, inside publish root) ----------------

export function normalizePosixJoin(base, rel) {
  const isAbs = rel.startsWith('/') || base.startsWith('/');
  const stack = [];
  const pushParts = (p) => {
    for (const part of p.split('/')) {
      if (part === '' || part === '.') continue;
      if (part === '..') { if (stack.length && stack[stack.length - 1] !== '..') stack.pop(); else if (!isAbs) stack.push('..'); }
      else stack.push(part);
    }
  };
  if (!rel.startsWith('/') && base) pushParts(base);
  pushParts(rel);
  return (isAbs ? '/' : '') + stack.join('/');
}

function dirnamePosix(rel) {
  const idx = rel.lastIndexOf('/');
  return idx === -1 ? '' : rel.slice(0, idx);
}

// ---- VLQ + flat mappings ----------------------------------------------------

const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_INDEX = new Map();
for (let i = 0; i < VLQ_ALPHABET.length; i += 1) VLQ_INDEX.set(VLQ_ALPHABET[i], i);

function decodeVlqAt(str, pos) {
  let result = 0;
  let shift = 0;
  for (;;) {
    if (pos >= str.length) throw new Error('vlq-eof');
    const digit = VLQ_INDEX.get(str[pos]);
    if (digit === undefined) throw new Error('vlq-char');
    pos += 1;
    result += (digit & 31) << shift;
    if ((digit & 32) === 0) break;
    shift += 5;
    if (shift > 35) throw new Error('vlq-too-long');
  }
  const sign = result & 1;
  const magnitude = result >>> 1;
  return { value: sign ? -magnitude : magnitude, next: pos };
}

// Returns { lines: Segment[][] } indexed by 0-based generated line.
// A corrupt line rolls back its cumulative deltas and yields no segments,
// so later lines stay independent.
export function decodeMappings(mappings) {
  const lines = [];
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  const rows = String(mappings).split(';');
  for (const row of rows) {
    const snap = { srcIdx, srcLine, srcCol, nameIdx };
    const segs = [];
    let genCol = 0;
    let ok = true;
    if (row.length > 0) {
      for (const part of row.split(',')) {
        try {
          let p = 0;
          const gen = decodeVlqAt(part, p);
          p = gen.next;
          genCol += gen.value;
          const rest = [];
          while (p < part.length) {
            const r = decodeVlqAt(part, p);
            rest.push(r.value);
            p = r.next;
          }
          if (rest.length !== 0 && rest.length !== 3 && rest.length !== 4) throw new Error('field-count');
          const seg = { genCol };
          if (rest.length >= 3) {
            srcIdx += rest[0];
            srcLine += rest[1];
            srcCol += rest[2];
            seg.sourceIndex = srcIdx;
            seg.sourceLine = srcLine;
            seg.sourceCol = srcCol;
            if (rest.length === 4) {
              nameIdx += rest[3];
              seg.nameIndex = nameIdx;
            }
          }
          segs.push(seg);
        } catch {
          ok = false;
          break;
        }
      }
    }
    if (ok) lines.push(segs);
    else {
      lines.push([]);
      srcIdx = snap.srcIdx;
      srcLine = snap.srcLine;
      srcCol = snap.srcCol;
      nameIdx = snap.nameIdx;
    }
  }
  return { lines };
}

// ---- Map loader (external files + data URLs + indexed sections) -------------

export class MapResolver {
  // files: Map<posixRel, absPath> of ordinary files in the publish root;
  // rootAbs: absolute publish root.
  constructor(rootAbs, files) {
    this.rootAbs = rootAbs;
    this.files = files;
  }

  loadDirective(url, baseDirRel, chain = new Set()) {
    if (typeof url !== 'string' || url.length === 0) return null;
    if (url.startsWith('data:')) return this.loadDataUrl(url, baseDirRel);
    // Only local POSIX map files are supported for offline audit; remote
    // schemes are intentionally not fetched.
    if (/^[a-z][a-z0-9+.-]*:/i.test(url)) return null;
    let targetRel;
    if (url.startsWith('/')) targetRel = normalizePosixJoin('', url).replace(/^\//, ''); // anchored at publish root
    else targetRel = normalizePosixJoin(baseDirRel, url);
    if (targetRel === '' || targetRel.startsWith('..')) return null; // escapes root
    if (chain.has(targetRel)) return null; // cycle
    if (!this.files.has(targetRel)) return null; // must be an ordinary file
    let text;
    try {
      text = readFileSync(join(this.rootAbs, targetRel), 'utf8');
    } catch {
      return null;
    }
    return this.buildModelFromText(text, targetRel, new Set(chain).add(targetRel));
  }

  loadDataUrl(url, mapDirRel) {
    const m = DATA_MAP_RE.exec(url);
    if (!m) return null;
    const bytes = strictBase64Decode(m[1]);
    if (!bytes) return null;
    let text;
    try { text = bytes.toString('utf8'); } catch { return null; }
    let data;
    try { data = JSON.parse(text); } catch { return null; }
    return this.buildModel(data, mapDirRel, new Set());
  }

  buildModelFromText(text, mapRel, chain) {
    let data;
    try { data = JSON.parse(text); } catch { return null; }
    return this.buildModel(data, dirnamePosix(mapRel), chain);
  }

  buildModel(data, mapDirRel, chain) {
    if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
    if (Array.isArray(data.sections)) {
      const sections = [];
      for (const sec of data.sections) {
        if (!sec || typeof sec !== 'object') continue;
        const off = sec.offset;
        if (!off || !Number.isInteger(off.line) || !Number.isInteger(off.column) || off.line < 0 || off.column < 0) continue;
        let model = null;
        try {
          if (sec.map && typeof sec.map === 'object') {
            model = this.buildModel(sec.map, mapDirRel, chain); // nested inline index
          } else if (typeof sec.url === 'string') {
            model = this.loadDirective(sec.url, mapDirRel, chain);
          }
        } catch {
          model = null;
        }
        if (model) sections.push({ line: off.line, column: off.column, model });
      }
      return { kind: 'index', sections };
    }
    if (typeof data.mappings !== 'string') return null;
    const decoded = decodeMappings(data.mappings);
    return {
      kind: 'flat',
      lines: decoded.lines,
      sources: Array.isArray(data.sources) ? data.sources : null,
      sourcesContent: Array.isArray(data.sourcesContent) ? data.sourcesContent : null,
      sourceRoot: typeof data.sourceRoot === 'string' ? data.sourceRoot : '',
      mapDirRel,
    };
  }
}

// ---- Position mapping through sections --------------------------------------

export function mapPosition(model, gLine0, gCol0) {
  if (!model) return null;
  if (model.kind === 'index') {
    let chosen = null;
    for (const sec of model.sections) {
      const eligible = gLine0 > sec.line || (gLine0 === sec.line && gCol0 >= sec.column);
      if (!eligible) continue;
      if (!chosen || sec.line > chosen.line || (sec.line === chosen.line && sec.column > chosen.column)) chosen = sec;
    }
    if (!chosen) return null;
    const localLine = gLine0 - chosen.line;
    const localCol = gLine0 === chosen.line ? gCol0 - chosen.column : gCol0;
    return mapPosition(chosen.model, localLine, localCol);
  }
  const lineSegs = model.lines[gLine0];
  if (!lineSegs || lineSegs.length === 0) return null;
  let picked = null;
  for (const seg of lineSegs) {
    if (seg.genCol <= gCol0) picked = seg;
    else break;
  }
  if (!picked) return null;
  if (picked.sourceIndex === undefined) return { seg: null, model }; // 1-field segment
  return { seg: picked, model };
}

function mergeSourceRoot(sourceRoot, source, mapDirRel) {
  if (!sourceRoot) return source; // no sourceRoot merge: source entry as declared
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(sourceRoot)) {
    try { return new URL(source, sourceRoot).href; } catch { return `${sourceRoot}${source}`; }
  }
  if (sourceRoot.startsWith('/')) return normalizePosixJoin(sourceRoot, source);
  return normalizePosixJoin(normalizePosixJoin(mapDirRel, sourceRoot), source);
}

function credentialConfirmed(model, seg, credential) {
  const content = model.sourcesContent && model.sourcesContent[seg.sourceIndex];
  if (typeof content !== 'string') return false;
  const lines = splitLines(content);
  const line = lines[seg.sourceLine];
  if (typeof line !== 'string') return false;
  const col = seg.sourceCol;
  if (col < 0 || col + credential.length > line.length) return false;
  if (line.slice(col, col + credential.length) !== credential) return false;
  const before = col > 0 ? line[col - 1] : '';
  const afterAt = col + credential.length;
  const after = afterAt < line.length ? line[afterAt] : '';
  const wordChar = (ch) => ch !== '' && /\w/.test(ch);
  return !wordChar(before) && !wordChar(after);
}

// Scan one script file and return credential location entries (unsorted).
export function traceScriptCredentials(rel, src, resolver) {
  const entries = [];
  const { stringRanges, comments } = scanJsSource(src);
  const directives = extractDirectiveUrls(comments);
  const scriptDir = rel.includes('/') ? rel.slice(0, rel.lastIndexOf('/')) : '';
  let model = null;
  for (let k = directives.length - 1; k >= 0; k -= 1) {
    model = resolver.loadDirective(directives[k], scriptDir);
    if (model) break;
  }
  const starts = lineStarts(src);
  CREDENTIAL_RE.lastIndex = 0;
  let m;
  while ((m = CREDENTIAL_RE.exec(src)) !== null) {
    const idx = m.index;
    const credential = m[0];
    if (indexInRanges(stringRanges, idx)) continue; // skip string literals
    const pos = indexToPosition(starts, idx);
    const entry = {
      file: rel,
      line: pos.line1,
      column: pos.column1,
      source: null,
      source_line: null,
      source_column: null,
      confirmed: false,
    };
    if (model) {
      const mapped = mapPosition(model, pos.line0, pos.col0);
      if (mapped && mapped.seg) {
        const { seg, model: leaf } = mapped;
        const srcName = leaf.sources && leaf.sources[seg.sourceIndex];
        if (typeof srcName === 'string') entry.source = mergeSourceRoot(leaf.sourceRoot, srcName, leaf.mapDirRel);
        entry.source_line = seg.sourceLine + 1;
        entry.source_column = seg.sourceCol + 1;
        entry.confirmed = credentialConfirmed(leaf, seg, credential);
      }
    }
    entries.push(entry);
  }
  return entries;
}
