import { posix } from 'node:path';

const B64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_VALUE = new Map();
for (let i = 0; i < B64_CHARS.length; i++) B64_VALUE.set(B64_CHARS[i], i);

const mapCache = new WeakMap();

function cacheFor(read) {
  let cache = mapCache.get(read);
  if (!cache) {
    cache = new Map();
    mapCache.set(read, cache);
  }
  return cache;
}

// Return the LAST sourceMappingURL annotation in a published JavaScript file.
function lastSourceMappingUrl(code) {
  if (typeof code !== 'string') return null;
  const pattern = /^\s*\/\/[#@][ \t]*sourceMappingURL=(\S+)[ \t]*$/gm;
  let last = null;
  let match;
  while ((match = pattern.exec(code)) !== null) last = match[1];
  return last;
}

function decodeBase64Text(payload) {
  if (typeof Buffer !== 'undefined') return Buffer.from(payload, 'base64').toString('utf8');
  const bytes = [];
  for (let i = 0; i < payload.length; i += 4) {
    const c0 = B64_VALUE.get(payload[i]);
    const c1 = B64_VALUE.get(payload[i + 1]);
    const c2 = payload[i + 2] === '=' ? -1 : B64_VALUE.get(payload[i + 2]);
    const c3 = payload[i + 3] === '=' ? -1 : B64_VALUE.get(payload[i + 3]);
    if (c0 === undefined || c1 === undefined) throw new Error('bad base64');
    bytes.push((c0 << 2) | (c1 >> 4));
    if (c2 >= 0) bytes.push(((c1 & 15) << 4) | (c2 >> 2));
    if (c3 >= 0) bytes.push(((c2 & 3) << 6) | c3);
  }
  return new TextDecoder().decode(Uint8Array.from(bytes));
}

function parseDataUrl(url) {
  const comma = url.indexOf(',');
  if (comma === -1) throw new Error('bad data url');
  const meta = url.slice(5, comma);
  const payload = url.slice(comma + 1);
  const base64 = /(?:^|;)base64(?:;|$)/i.test(meta);
  const text = base64 ? decodeBase64Text(payload) : decodeURIComponent(payload);
  return JSON.parse(text);
}

function stripUrlTail(url) {
  const cut = url.search(/[?#]/);
  return cut === -1 ? url : url.slice(0, cut);
}

function resolveMapPath(url, basePath) {
  const clean = stripUrlTail(url);
  if (!clean) return null;
  return posix.normalize(posix.join(posix.dirname(basePath || '.'), clean));
}

function loadMapAt(resolved, read, cache) {
  if (cache.has(resolved)) return cache.get(resolved);
  let parsed = null;
  try {
    const raw = read(resolved);
    const text = raw == null ? null : typeof raw === 'string' ? raw : raw.toString('utf8');
    if (text != null) parsed = JSON.parse(text);
  } catch {
    parsed = null;
  }
  cache.set(resolved, parsed);
  return parsed;
}

function loadSectionMap(section, mapPath, read, cache, visited) {
  if (section.map && typeof section.map === 'object') return { map: section.map, path: mapPath };
  if (typeof section.url !== 'string') return null;
  if (section.url.startsWith('data:')) {
    try { return { map: parseDataUrl(section.url), path: mapPath }; } catch { return null; }
  }
  const resolved = resolveMapPath(section.url, mapPath);
  if (!resolved || visited.has(resolved)) return null;
  visited.add(resolved);
  const map = loadMapAt(resolved, read, cache);
  return map ? { map, path: resolved } : null;
}

// Decode a VLQ mappings string into absolute-within-map segments.
export function decodeMappings(mappings) {
  const segments = [];
  if (typeof mappings !== 'string' || mappings === '') return segments;
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  let nameIndex = 0;
  const lines = mappings.split(';');
  for (let line = 0; line < lines.length; line++) {
    let generatedColumn = 0;
    if (lines[line] === '') continue;
    for (const encoded of lines[line].split(',')) {
      if (encoded === '') continue;
      const values = [];
      let cursor = 0;
      while (cursor < encoded.length) {
        let accumulated = 0;
        let shift = 0;
        let digit;
        do {
          const value = B64_VALUE.get(encoded[cursor++]);
          if (value === undefined) throw new Error('bad VLQ');
          digit = value;
          accumulated += (digit & 31) << shift;
          shift += 5;
        } while (digit & 32);
        let decoded = accumulated >> 1;
        if (accumulated & 1) decoded = -decoded;
        values.push(decoded);
      }
      generatedColumn += values[0] ?? 0;
      const segment = { gLine: line, gCol: generatedColumn, s: -1, oLine: 0, oCol: 0 };
      if (values.length >= 4) {
        sourceIndex += values[1];
        originalLine += values[2];
        originalColumn += values[3];
        segment.s = sourceIndex;
        segment.oLine = originalLine;
        segment.oCol = originalColumn;
        if (values.length >= 5) nameIndex += values[4];
      }
      segments.push(segment);
    }
  }
  return segments;
}

function shiftLeaf(leaf, lineShift, columnShift) {
  return {
    sourceRoot: leaf.sourceRoot,
    sources: leaf.sources,
    sourcesContent: leaf.sourcesContent,
    segments: leaf.segments.map(segment => ({
      ...segment,
      gLine: segment.gLine + lineShift,
      gCol: segment.gCol + (segment.gLine === 0 ? columnShift : 0),
    })),
  };
}

// Flatten ordinary maps, index maps and nested index maps into leaf maps whose
// generated coordinates are absolute relative to the published JavaScript file.
function compileMap(mapObject, mapPath, read, cache, visited) {
  if (!mapObject || typeof mapObject !== 'object') return [];
  if (Array.isArray(mapObject.sections)) {
    const leaves = [];
    for (const section of mapObject.sections) {
      if (!section || typeof section !== 'object') continue;
      const offset = section.offset && typeof section.offset === 'object' ? section.offset : {};
      const lineShift = Number.isInteger(offset.line) ? offset.line : 0;
      const columnShift = Number.isInteger(offset.column) ? offset.column : 0;
      const loaded = loadSectionMap(section, mapPath, read, cache, visited);
      if (!loaded) continue;
      const subLeaves = compileMap(loaded.map, loaded.path, read, cache, visited);
      for (const leaf of subLeaves) leaves.push(shiftLeaf(leaf, lineShift, columnShift));
    }
    return leaves;
  }
  if (typeof mapObject.mappings === 'string') {
    return [{
      sourceRoot: typeof mapObject.sourceRoot === 'string' ? mapObject.sourceRoot : '',
      sources: Array.isArray(mapObject.sources) ? mapObject.sources : [],
      sourcesContent: Array.isArray(mapObject.sourcesContent) ? mapObject.sourcesContent : [],
      segments: decodeMappings(mapObject.mappings),
    }];
  }
  return [];
}

function lineStartOffsets(content) {
  const starts = [0];
  for (let i = 0; i < content.length; i++) {
    const ch = content[i];
    if (ch === '\n') starts.push(i + 1);
    else if (ch === '\r') {
      starts.push(i + 1);
      if (content[i + 1] === '\n') i++;
    }
  }
  return starts;
}

function positionOf(content, index, starts) {
  let line = 0;
  while (line + 1 < starts.length && starts[line + 1] <= index) line++;
  return { line: line + 1, column: index - starts[line] + 1 };
}

function concatOriginalFile(sourceRoot, source) {
  return `${typeof sourceRoot === 'string' ? sourceRoot : ''}${typeof source === 'string' ? source : ''}`;
}

function findingsFromLeaves(leaves, file, marker) {
  const findings = [];
  for (const leaf of leaves) {
    const contents = leaf.sourcesContent;
    for (let sourceIndex = 0; sourceIndex < contents.length; sourceIndex++) {
      const content = contents[sourceIndex];
      if (typeof content !== 'string') continue;
      const starts = lineStartOffsets(content);
      marker.lastIndex = 0;
      let hit;
      while ((hit = marker.exec(content)) !== null) {
        const markerIndex = hit.index;
        const markerPos = positionOf(content, markerIndex, starts);
        const markerLine0 = markerPos.line - 1;
        const markerColumn0 = markerPos.column - 1;
        let best = null;
        for (const segment of leaf.segments) {
          if (segment.s !== sourceIndex || segment.oLine !== markerLine0) continue;
          if (segment.oCol > markerColumn0) continue;
          if (!best
            || segment.oCol > best.oCol
            || (segment.oCol === best.oCol
              && (segment.gLine < best.gLine
                || (segment.gLine === best.gLine && segment.gCol < best.gCol)))) {
            best = segment;
          }
        }
        if (!best) continue;
        findings.push({
          generated: { file, line: best.gLine + 1, column: best.gCol + 1 },
          original: {
            file: concatOriginalFile(leaf.sourceRoot, leaf.sources[sourceIndex]),
            line: markerPos.line,
            column: markerPos.column,
          },
          kind: hit[1].toLowerCase(),
        });
      }
    }
  }
  return findings;
}

export function locate(file, code, read, marker) {
  try {
    const url = lastSourceMappingUrl(code);
    if (!url) return [];
    const cache = cacheFor(read);
    const visited = new Set();
    let mapObject;
    let mapPath;
    if (url.startsWith('data:')) {
      mapObject = parseDataUrl(url);
      mapPath = file;
    } else {
      const resolved = resolveMapPath(url, file);
      if (!resolved || visited.has(resolved)) return [];
      visited.add(resolved);
      mapPath = resolved;
      mapObject = loadMapAt(resolved, read, cache);
    }
    if (!mapObject) return [];
    const leaves = compileMap(mapObject, mapPath, read, cache, visited);
    return findingsFromLeaves(leaves, file, marker);
  } catch {
    return [];
  }
}
