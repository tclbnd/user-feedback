import { readFileSync } from 'node:fs';
import { dirname as pathDirname, resolve as pathResolve, relative as pathRelative, sep as pathSep } from 'node:path';

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const ANNOTATION_RE = /\/(?:\/[#@]|\*[#@])\s*sourceMappingURL\s*=\s*([^\s*'"]+?)(?:\*\/)?(?=\s|$)/gi;
const SIGN_RE = /\bWX_SIG_[A-Z\d]{16,}\b/g;

export function lineStarts(content) {
  const starts = [0];
  const re = /\r\n?|\n/g;
  let m;
  while ((m = re.exec(content))) starts.push(m.index + m[0].length);
  return starts;
}

export function positionAt(content, index, starts) {
  let lo = 0, hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= index) lo = mid;
    else hi = mid - 1;
  }
  return { line0: lo, col0: index - starts[lo], line1: lo + 1, column1: index - starts[lo] + 1 };
}

function decodeVlqValues(segment) {
  const values = [];
  let acc = 0, shift = 0;
  for (const ch of segment) {
    const digit = B64.indexOf(ch);
    if (digit < 0) throw new Error('bad VLQ');
    acc += (digit & 31) * (2 ** shift);
    shift += 5;
    if ((digit & 32) === 0) {
      const negative = (acc & 1) === 1;
      const value = Math.floor(acc / 2);
      values.push(negative ? -value : value);
      acc = 0;
      shift = 0;
    }
  }
  if (shift !== 0) throw new Error('incomplete VLQ');
  return values;
}

function decodeMappings(mappings) {
  const lines = String(mappings || '').split(';');
  const byLine = [];
  const state = { source: 0, line: 0, col: 0, name: 0 };
  for (let lineIndex = 0; lineIndex < lines.length; lineIndex++) {
    const line = lines[lineIndex];
    if (!line) { byLine.push([]); continue; }
    const anchors = [];
    const committed = { ...state };
    let generatedColumn = 0;
    let bad = false;
    for (const segment of line.split(',')) {
      try {
        const v = decodeVlqValues(segment);
        if (v.length !== 1 && v.length !== 4 && v.length !== 5) throw new Error('segment width');
        generatedColumn += v[0];
        const anchor = { genCol: generatedColumn };
        if (v.length >= 4) {
          committed.source += v[1];
          committed.line += v[2];
          committed.col += v[3];
          anchor.sourceIndex = committed.source;
          anchor.srcLine = committed.line;
          anchor.srcCol = committed.col;
          if (v.length === 5) committed.name += v[4];
        }
        anchors.push(anchor);
      } catch {
        bad = true;
        break;
      }
    }
    byLine.push(bad ? [] : anchors);
    if (!bad) Object.assign(state, committed);
  }
  return byLine;
}

function parseDataMap(url) {
  const m = /^data:([^,]*),([\s\S]*)$/i.exec(url);
  if (!m) return null;
  const meta = m[1] || '';
  let text;
  try {
    if (/;base64(?:;|$)/i.test(meta)) text = Buffer.from(m[2], 'base64').toString('utf8');
    else text = decodeURIComponent(m[2]);
    return JSON.parse(text);
  } catch { return null; }
}

function localMapAbsolute(baseDir, url, rootAbs) {
  const clean = String(url).split(/[?#]/)[0];
  if (/^file:/i.test(clean)) {
    try { return pathResolve(new URL(clean).pathname); } catch { return null; }
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(clean)) return null;
  if (clean.startsWith('/')) return pathResolve(rootAbs, clean.slice(1));
  return pathResolve(baseDir, clean);
}

function sourceDisplayName(map, sourceName, baseDir, rootAbs) {
  if (typeof sourceName !== 'string' || !sourceName) return null;
  if (/^data:/i.test(sourceName) || /^[a-z][a-z0-9+.-]*:/i.test(sourceName)) return sourceName;
  let combined = sourceName;
  const root = typeof map.sourceRoot === 'string' ? map.sourceRoot : '';
  if (root && !/^[a-z][a-z0-9+.-]*:/i.test(root)) {
    combined = root.endsWith('/') ? root + sourceName : `${root}/${sourceName}`;
  }
  const abs = combined.startsWith('/') ? pathResolve(rootAbs, combined.slice(1)) : pathResolve(baseDir, combined);
  return pathRelative(rootAbs, abs).split(pathSep).join('/');
}

function credentialAtSource(content, line0, col0, credential) {
  if (typeof credential !== 'string' || !credential) return false;
  if (typeof content !== 'string' || !Number.isInteger(line0) || !Number.isInteger(col0) || line0 < 0 || col0 < 0) return false;
  const lines = content.split(/\r\n?|\n/);
  const line = lines[line0];
  if (typeof line !== 'string') return false;
  if (line.slice(col0, col0 + credential.length) === credential) return true;
  let at = line.indexOf(credential);
  while (at >= 0) {
    if (col0 >= at && col0 <= at + credential.length) return true;
    at = line.indexOf(credential, at + 1);
  }
  return false;
}

function createTrace(fileRel, fileAbs, content, rootAbs) {
  let annotation = null;
  ANNOTATION_RE.lastIndex = 0;
  let m;
  while ((m = ANNOTATION_RE.exec(content))) annotation = m[1];
  if (!annotation) return { resolve: () => null };
  const cache = new Map();
  const loadContext = (url, baseDir) => {
    if (/^data:/i.test(url)) {
      const map = parseDataMap(url);
      return map ? { map, baseDir, abs: null } : null;
    }
    const abs = localMapAbsolute(baseDir, url, rootAbs);
    if (!abs) return null;
    if (cache.has(abs)) return cache.get(abs);
    let map;
    try { map = JSON.parse(readFileSync(abs, 'utf8')); } catch { return null; }
    const ctx = { map, baseDir: pathDirname(abs), abs };
    cache.set(abs, ctx);
    return ctx;
  };
  const ownerBase = pathDirname(fileAbs);
  const rootCtx = loadContext(annotation, ownerBase);
  if (!rootCtx) return { resolve: () => null };

  const resolveContext = (ctx, pos, depth) => {
    if (!ctx || depth > 24) return null;
    const map = ctx.map;
    if (isObject(map) && Array.isArray(map.sections) && map.sections.length) {
      let chosen = null;
      for (const section of map.sections) {
        const off = section?.offset || { line: 0, column: 0 };
        const covers = pos.line > off.line || (pos.line === off.line && pos.col >= off.column);
        if (!covers) continue;
        if (!chosen || off.line > chosen.off.line || (off.line === chosen.off.line && off.column > chosen.off.column)) {
          chosen = { section, off };
        }
      }
      if (!chosen) return null;
      const { section, off } = chosen;
      const localPos = pos.line === off.line
        ? { line: pos.line - off.line, col: pos.col - off.column, credential: pos.credential }
        : { line: pos.line - off.line, col: pos.col, credential: pos.credential };
      let subCtx = null;
      if (isObject(section.map)) subCtx = { map: section.map, baseDir: ctx.baseDir, abs: ctx.abs };
      else if (typeof section.url === 'string') subCtx = loadContext(section.url, ctx.baseDir);
      return subCtx ? resolveContext(subCtx, localPos, depth + 1) : null;
    }
    if (!isObject(map) || typeof map.mappings !== 'string') return null;
    if (!map.__lines) map.__lines = decodeMappings(map.mappings);
    const anchors = map.__lines[pos.line];
    if (!Array.isArray(anchors)) return null;
    let anchor = null;
    for (let i = anchors.length - 1; i >= 0; i--) {
      if (anchors[i].genCol <= pos.col) { anchor = anchors[i]; break; }
    }
    if (!anchor || anchor.sourceIndex === undefined) return null;
    const sourceName = Array.isArray(map.sources) ? map.sources[anchor.sourceIndex] : null;
    const source = sourceDisplayName(map, sourceName, ctx.baseDir, rootAbs);
    const sourceContent = Array.isArray(map.sourcesContent) ? map.sourcesContent[anchor.sourceIndex] : null;
    const credential = pos.credential;
    const confirmed = credentialAtSource(sourceContent, anchor.srcLine, anchor.srcCol, credential);
    return {
      source,
      source_line: Number.isInteger(anchor.srcLine) ? anchor.srcLine + 1 : null,
      source_column: Number.isInteger(anchor.srcCol) ? anchor.srcCol + 1 : null,
      confirmed,
    };
  };
  return { resolve: (line0, col0, credential) => resolveContext(rootCtx, { line: line0, col: col0, credential }, 0) };
}

function isObject(v) { return v !== null && typeof v === 'object'; }

export function collectSigningExposures(files, rootAbs) {
  const exposures = [];
  for (const file of files) {
    let content;
    try { content = readFileSync(file.abs, 'utf8'); } catch { continue; }
    if (!content.includes('WX_SIG_')) continue;
    const trace = file.rel.endsWith('.map')
      ? { resolve: () => null }
      : createTrace(file.rel, file.abs, content, rootAbs);
    const starts = lineStarts(content);
    SIGN_RE.lastIndex = 0;
    let match;
    while ((match = SIGN_RE.exec(content))) {
      const pos = positionAt(content, match.index, starts);
      const located = trace.resolve(pos.line0, pos.col0, match[0]);
      exposures.push({
        file: file.rel,
        line: pos.line1,
        column: pos.column1,
        source: located?.source ?? null,
        source_line: located?.source_line ?? null,
        source_column: located?.source_column ?? null,
        confirmed: Boolean(located?.confirmed),
      });
    }
  }
  return exposures;
}
