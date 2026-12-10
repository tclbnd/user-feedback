import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64VALUE = new Map();
for (let i = 0; i < B64.length; i++) B64VALUE.set(B64[i], i);

function decodeVLQ(str) {
  // returns array of signed integers, or throws on malformed
  const out = [];
  let shift = 0;
  let value = 0;
  let started = false;
  for (let i = 0; i < str.length; i++) {
    const ch = str[i];
    const digit = B64VALUE.get(ch);
    if (digit === undefined) throw new Error('bad vlq');
    started = true;
    const cont = digit & 32;
    value += (digit & 31) << shift;
    if (cont) {
      shift += 5;
      if (shift > 60) throw new Error('vlq overflow');
    } else {
      const negative = value & 1;
      value >>>= 1;
      out.push(negative ? -value : value);
      value = 0;
      shift = 0;
      started = false;
    }
  }
  if (started) throw new Error('truncated vlq');
  return out;
}

function parseMappings(mappings) {
  const lines = [];
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  const rawLines = String(mappings == null ? '' : mappings).split(';');
  for (const rawLine of rawLines) {
    if (!rawLine.length) {
      lines.push([]);
      continue;
    }
    // Parse a single line into local copies; only commit counters on success.
    const lSrcIdx = srcIdx;
    const lSrcLine = srcLine;
    const lSrcCol = srcCol;
    const lNameIdx = nameIdx;
    const parts = rawLine.split(',');
    const segs = [];
    let genCol = 0;
    let bad = false;
    for (const part of parts) {
      if (!part.length) continue;
      let vals;
      try {
        vals = decodeVLQ(part);
      } catch {
        bad = true;
        break;
      }
      if (vals.length !== 1 && vals.length !== 4 && vals.length !== 5) {
        bad = true;
        break;
      }
      genCol += vals[0];
      if (genCol < 0) {
        bad = true;
        break;
      }
      if (vals.length >= 4) {
        // peek cumulative values locally
        const nsIdx = lSrcIdx + vals[1];
        const nsLine = lSrcLine + vals[2];
        const nsCol = lSrcCol + vals[3];
        if (nsIdx < 0 || nsLine < 0 || nsCol < 0) {
          bad = true;
          break;
        }
        segs.push([genCol, nsIdx, nsLine, nsCol]);
      } else {
        segs.push([genCol, -1, 0, 0]);
      }
    }
    if (bad) {
      lines.push([]);
      continue;
    }
    // Commit cumulative counters for the successfully parsed line.
    let csIdx = lSrcIdx;
    let csLine = lSrcLine;
    let csCol = lSrcCol;
    for (const seg of segs) {
      if (seg[1] >= 0) {
        csIdx = seg[1];
        csLine = seg[2];
        csCol = seg[3];
      }
    }
    srcIdx = csIdx;
    srcLine = csLine;
    srcCol = csCol;
    lines.push(segs);
  }
  return lines;
}

function decodeBase64(b64) {
  try {
    return Buffer.from(b64, 'base64').toString('utf8');
  } catch {
    return null;
  }
}

function loadDataUrl(url) {
  const comma = url.indexOf(',');
  if (comma < 0) return null;
  const meta = url.slice(5, comma); // after 'data:'
  const payload = url.slice(comma + 1);
  if (/;base64/i.test(meta)) {
    return decodeBase64(payload);
  }
  try {
    return decodeURIComponent(payload);
  } catch {
    return payload;
  }
}

function joinSource(sourceRoot, s) {
  if (typeof s !== 'string') return s;
  if (!sourceRoot) return s;
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(s) || s.startsWith('/')) return s;
  const root = String(sourceRoot).replace(/\/+$/, '');
  return root + '/' + s;
}

function buildMap(json, basePath, depth, visitedUrls) {
  if (!json || typeof json !== 'object') return null;
  if (Array.isArray(json.sections)) {
    const sections = [];
    for (const sec of json.sections) {
      if (!sec || typeof sec !== 'object' || !sec.offset) continue;
      const offLine = Number(sec.offset.line) || 0;
      const offCol = Number(sec.offset.column) || 0;
      let inner = null;
      if (sec.map && typeof sec.map === 'object') {
        inner = buildMap(sec.map, basePath, depth + 1, visitedUrls);
      } else if (typeof sec.url === 'string') {
        inner = loadMapFromUrl(sec.url, basePath, depth + 1, visitedUrls);
      }
      if (inner) sections.push({ offLine, offCol, map: inner });
    }
    return { sections, basePath };
  }
  if (typeof json.mappings !== 'string') return null;
  const sources = Array.isArray(json.sources) ? json.sources : [];
  const contents = Array.isArray(json.sourcesContent) ? json.sourcesContent : [];
  return {
    sections: null,
    basePath,
    lines: parseMappings(json.mappings),
    sources: sources.map((s) => joinSource(json.sourceRoot, s)),
    contents,
  };
}

function loadMapFromUrl(url, basePath, depth, visitedUrls) {
  try {
    if (depth > 20) return null;
    if (typeof url !== 'string') return null;
    if (url.startsWith('data:')) {
      if (visitedUrls.has(url)) return null;
      visitedUrls.add(url);
      const text = loadDataUrl(url);
      if (text === null) return null;
      return buildMap(JSON.parse(text), basePath, depth, visitedUrls);
    }
    const abs = resolve(dirname(basePath), url).split('?')[0].split('#')[0];
    if (visitedUrls.has(abs)) return null;
    visitedUrls.add(abs);
    const text = readFileSync(abs, 'utf8');
    return buildMap(JSON.parse(text), abs, depth, visitedUrls);
  } catch {
    return null;
  }
}

function lookupSegment(map, line, col) {
  if (!map) return null;
  if (map.sections) {
    let chosen = null;
    for (const sec of map.sections) {
      if (sec.offLine < line || (sec.offLine === line && sec.offCol <= col)) {
        if (!chosen || sec.offLine > chosen.offLine ||
            (sec.offLine === chosen.offLine && sec.offCol > chosen.offCol)) {
          chosen = sec;
        }
      }
    }
    if (!chosen) return null;
    const innerLine = line - chosen.offLine;
    const innerCol = innerLine === 0 ? col - chosen.offCol : col;
    return lookupSegment(chosen.map, innerLine, innerCol);
  }
  const lines = map.lines;
  if (!lines || line < 0 || line >= lines.length) return null;
  const segs = lines[line];
  if (!segs || !segs.length) return null;
  let best = null;
  for (const seg of segs) {
    if (seg[0] <= col && (!best || seg[0] > best[0])) best = seg;
  }
  if (!best) return null;
  if (best[1] < 0) return null;
  return {
    sourceIndex: best[1],
    srcLine: best[2],
    srcCol: best[3],
    sources: map.sources,
    contents: map.contents,
  };
}

function sourceTextAt(mapped) {
  const { sourceIndex, srcLine, srcCol, contents } = mapped;
  if (!contents || typeof contents[sourceIndex] !== 'string') return null;
  const lines = contents[sourceIndex].split(/\r\n|\r|\n/);
  const text = lines[srcLine];
  if (typeof text !== 'string') return null;
  return text.slice(srcCol);
}

function findLastMappingUrl(script) {
  const re = /(?:^|[^\w])sourceMappingURL\s*=\s*([^\s'"*]+)/g;
  const urls = [];
  let m;
  while ((m = re.exec(script))) urls.push({ url: m[1], index: m.index });
  return urls;
}

export function locateCredentials(root, fileRel) {
  const out = [];
  const absScript = resolve(root, fileRel);
  let script;
  try {
    script = readFileSync(absScript, 'utf8');
  } catch {
    return out;
  }
  const re = /SHIP_PASS_[A-Z0-9]{16,}/g;
  const matches = [];
  let m;
  while ((m = re.exec(script))) matches.push({ token: m[0], index: m.index });
  if (!matches.length) return out;

  // choose last valid source map
  const candidates = findLastMappingUrl(script);
  let map = null;
  for (let i = candidates.length - 1; i >= 0; i--) {
    const visited = new Set();
    const found = loadMapFromUrl(candidates[i].url, absScript, 0, visited);
    if (found && (found.sections || (found.lines && found.lines.length))) {
      map = found;
      break;
    }
  }

  // precompute line starts for generated script
  const lineStarts = [0];
  for (let i = 0; i < script.length; i++) {
    if (script[i] === '\n') lineStarts.push(i + 1);
  }
  const posOf = (index) => {
    let lo = 0;
    let hi = lineStarts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (lineStarts[mid] <= index) lo = mid;
      else hi = mid - 1;
    }
    return { line: lo, column: index - lineStarts[lo] };
  };

  for (const { token, index } of matches) {
    const pos = posOf(index);
    const mapped = map ? lookupSegment(map, pos.line, pos.column) : null;
    const rec = {
      file: fileRel,
      line: pos.line + 1,
      column: pos.column + 1,
      source: fileRel,
      source_line: pos.line + 1,
      source_column: pos.column + 1,
      confirmed: false,
    };
    if (mapped) {
      const src = mapped.sources && mapped.sources[mapped.sourceIndex];
      if (typeof src === 'string') rec.source = src;
      rec.source_line = mapped.srcLine + 1;
      rec.source_column = mapped.srcCol + 1;
      const tail = sourceTextAt(mapped);
      if (tail !== null && tail.startsWith(token)) rec.confirmed = true;
    }
    out.push(rec);
  }
  return out;
}
