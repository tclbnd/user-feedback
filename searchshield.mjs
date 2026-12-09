import { createHash } from 'node:crypto';
import {
  existsSync, readdirSync, readFileSync, rmSync, writeFileSync, mkdirSync,
} from 'node:fs';
import { join, normalize, relative, resolve, isAbsolute, dirname } from 'node:path';
import { pathToFileURL } from 'node:url';

const readJson = file => JSON.parse(readFileSync(file, 'utf8'));
const CONTROL = /[\u0000-\u001F\u007F-\u009F]/;
const RESERVED = ['__proto__', 'constructor', 'prototype'];
const BANNED = new Set([
  'script', 'style', 'iframe', 'object', 'template', 'svg', 'math',
  'noscript', 'textarea', 'title', 'xmp', 'noembed', 'noframes', 'plaintext',
]);
const ALLOWED = new Set(['mark', 'b', 'em']);
const SPECIAL_SUFFIXES = ['localhost', 'local', 'internal', 'example', 'invalid', 'test', 'onion'];

/* ------------------------------------------------------------------ */
/* URL safety                                                          */
/* ------------------------------------------------------------------ */

function percentDecodeOnce(text) {
  let out = '';
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === '%' && /^%[0-9a-fA-F]{2}/.test(text.slice(i, i + 3))) {
      out += String.fromCharCode(parseInt(text.slice(i + 1, i + 3), 16));
      i += 2;
    } else {
      out += text[i];
    }
  }
  return out;
}

function isPublicIPv4(parts) {
  if (parts.length !== 4) return null;
  const nums = parts.map(p => Number(p));
  if (nums.some((n, idx) => !Number.isInteger(n) || n < 0 || n > 255 || String(parts[idx]) !== String(n))) return null;
  const [a, b, c] = nums;
  if (a === 0) return false;                                    // 0.0.0.0/8
  if (a === 10) return false;                                   // private
  if (a === 100 && b >= 64 && b <= 127) return false;           // CGNAT
  if (a === 127) return false;                                  // loopback
  if (a === 169 && b === 254) return false;                     // link-local
  if (a === 172 && b >= 16 && b <= 31) return false;            // private
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return false;
  if (a === 192 && b === 88 && c === 99) return false;          // 6to4 relay
  if (a === 192 && b === 168) return false;                     // private
  if (a === 198 && (b === 18 || b === 19)) return false;        // benchmarking
  if (a === 198 && b === 51 && c === 100) return false;         // TEST-NET-2
  if (a === 203 && b === 0 && c === 113) return false;          // TEST-NET-3
  if (a >= 224) return false;                                   // multicast/reserved
  return true;
}

function parseIpv6(host) {
  if (!host.includes(':')) return undefined;
  let body = host.toLowerCase();
  if (body.includes('%') || /[^0-9a-f:.\[\]]/.test(body)) return null;
  if (body.includes('[') || body.includes(']')) return null;
  let v4Tail = null;
  const v4Match = body.match(/(\d{1,3}\.){3}\d{1,3}$/);
  if (v4Match) {
    const parts = v4Match[0].split('.');
    if (parts.some(p => Number(p) > 255)) return null;
    v4Tail = [Number(parts[0]) * 256 + Number(parts[1]), Number(parts[2]) * 256 + Number(parts[3])];
    body = body.slice(0, v4Match.index);
    if (body.endsWith(':')) body = body.slice(0, -1);
  }
  const halves = body.split('::');
  if (halves.length > 2) return null;
  const groupsOf = part => (part === '' ? [] : part.split(':').map(h => h || null));
  let words;
  if (halves.length === 2) {
    const head = groupsOf(halves[0]);
    const tail = groupsOf(halves[1]);
    const missing = (v4Tail ? 6 : 8) - head.length - tail.length;
    if (missing < 0 || head.includes(null) || tail.includes(null)) return null;
    words = [
      ...head.map(h => parseInt(h, 16)),
      ...Array(missing).fill(0),
      ...tail.map(h => parseInt(h, 16)),
      ...(v4Tail ?? []),
    ];
  } else {
    const head = groupsOf(halves[0]);
    if (head.includes(null) || head.length !== (v4Tail ? 6 : 8)) return null;
    words = [...head.map(h => parseInt(h, 16)), ...(v4Tail ?? [])];
  }
  if (words.length !== 8 || words.some(w => !Number.isInteger(w) || w < 0 || w > 0xffff)) return null;
  return words;
}

function isPublicIpv6(words) {
  const w0 = words[0];
  const w1 = words[1];
  if (words.every(w => w === 0)) return false;                  // ::/128
  if (w0 === 0 && words.slice(1, 7).every(w => w === 0) && words[7] === 1) return false; // ::1
  if ((w0 & 0xff00) === 0xff00) return false;                    // multicast ff00::/8
  if (w0 === 0xfe80) return false;                              // link-local fe80::/10
  if ((w0 & 0xfe00) === 0xfc00) return false;                   // ULA
  if (w0 === 0x2001 && w1 === 0x0db8) return false;             // documentation
  if (w0 === 0x2002) return false;                              // 6to4
  if (w0 === 0x2001 && w1 <= 0x01ff) return false;             // 2001::/23 IETF allocations
  if (w0 === 0x0064 && w1 === 0xff9b && words[2] === 0 && words[3] === 0) return false;
  if (w0 === 0x0100 && words[1] === 0 && words.slice(2, 4).every(w => w === 0)) return false; // 100::/64
  if (w0 === 0 && words[1] === 0 && words[2] === 0 && words[3] === 0 && words[4] === 0 && words[5] === 0) {
    return isPublicIPv4([words[6] >> 8, words[6] & 0xff, words[7] >> 8, words[7] & 0xff]) === true; // ::a.b.c.d
  }
  if (w0 === 0 && words[1] === 0 && words[2] === 0 && words[3] === 0 && words[4] === 0 && words[5] === 0xffff) {
    return isPublicIPv4([words[6] >> 8, words[6] & 0xff, words[7] >> 8, words[7] & 0xff]) === true; // ::ffff:a.b.c.d
  }
  if (w0 === 0 && words[1] === 0 && words[2] === 0 && words[3] === 0) return false; // other ::/96
  if ((w0 & 0xff00) === 0) return false;                        // deprecated ::/8
  if ((w0 & 0xffc0) === 0xfec0) return false;                   // site-local
  return true;
}

function hostIsPublic(host) {
  const v4 = host.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (v4) return isPublicIPv4([v4[1], v4[2], v4[3], v4[4]]) === true;
  const v6 = parseIpv6(host);
  if (v6 !== undefined) return v6 !== null && isPublicIpv6(v6);
  if (host.includes('%') || host.endsWith('.')) return false;
  const labels = host.split('.');
  if (labels.length < 2) return false;
  for (const label of labels) {
    if (!/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(label)) return false;
  }
  const tld = labels[labels.length - 1].toLowerCase();
  if (!/[a-z]/i.test(tld) || SPECIAL_SUFFIXES.includes(tld)) return false;
  return true;
}

function safeUrl(value) {
  if (typeof value !== 'string' || value === '' || /\s/.test(value)) return false;
  if (CONTROL.test(value)) return false;
  let decoded = value;
  for (let guard = 0; guard < 4; guard += 1) {
    const next = percentDecodeOnce(decoded);
    if (next === decoded) break;
    decoded = next;
  }
  if (CONTROL.test(decoded) || decoded.includes('\\') || /\s/.test(decoded)) return false;
  if (value.startsWith('/')) {
    if (value.startsWith('//')) return false;
    const path = decoded.split(/[?#]/, 1)[0];
    if (/(^|[/\\])\.\.([/\\]|$)/.test(path)) return false;
    return true;
  }
  if (!/^https:\/\//i.test(value)) return false;
  const rest = value.slice(8);
  const authorityEnd = rest.search(/[/?#]/);
  const authority = authorityEnd === -1 ? rest : rest.slice(0, authorityEnd);
  if (authority === '' || authority.includes('@')) return false;
  let host = authority;
  if (authority.startsWith('[')) {
    const close = authority.indexOf(']');
    if (close === -1) return false;
    host = authority.slice(1, close);
    if (host.includes('%')) return false;                          // zone identifiers rejected
    const after = authority.slice(close + 1);
    if (after !== '' && !/^:(0|[1-9]\d*)$/.test(after)) return false;
    if (Number(after.slice(1)) > 65535) return false;
  } else {
    const colon = authority.indexOf(':');
    if (colon !== -1) {
      const port = authority.slice(colon + 1);
      if (!/^(0|[1-9]\d*)$/.test(port) || Number(port) < 1 || Number(port) > 65535) return false;
      host = authority.slice(0, colon);
      if (host.includes(':')) return false;                          // bare IPv6 literal without brackets
    }
  }
  if (host === '' || !hostIsPublic(host)) return false;
  const pathEnd = rest.search(/[?#]/);
  const path = pathEnd === -1 ? rest.slice(authorityEnd) : rest.slice(authorityEnd, pathEnd);
  if (/(^|[/\\])\.\.([/\\]|$)/.test(percentDecodeOnce(path))) return false;
  return true;
}

/* ------------------------------------------------------------------ */
/* Highlight sanitizer                                                 */
/* ------------------------------------------------------------------ */

function sanitizeHighlight(value) {
  if (typeof value !== 'string') return '';
  const src = value;
  const n = src.length;
  let i = 0;
  let out = '';
  const stack = [];

  const skipBanned = (name, afterOpen) => {
    let depth = 1;
    let j = afterOpen;
    let quote = null;
    while (j < n && depth > 0) {
      const ch = src[j];
      if (quote) {
        if (ch === quote) quote = null;
        j += 1;
        continue;
      }
      if (ch === '"' || ch === "'") { quote = ch; j += 1; continue; }
      if (ch !== '<') { j += 1; continue; }
      const gt = src.indexOf('>', j + 1);
      if (gt === -1) return n;
      const inner = src.slice(j + 1, gt);
      const close = inner.startsWith('/');
      const tagName = (close ? inner.slice(1) : inner).match(/^[a-zA-Z][a-zA-Z0-9-]*/);
      if (tagName && tagName[0].toLowerCase() === name) depth += close ? -1 : 1;
      j = gt + 1;
    }
    return depth === 0 ? j : n;
  };

  while (i < n) {
    if (src[i] !== '<') { out += src[i]; i += 1; continue; }
    if (src.startsWith('<!--', i)) {
      const bodyStart = i + 4;
      const closeStd = src.indexOf('-->', bodyStart);
      const closeOdd = src.indexOf('--!>', bodyStart);
      let end = -1;
      if (closeStd === -1) end = closeOdd;
      else if (closeOdd === -1) end = closeStd;
      else end = Math.min(closeStd, closeOdd);
      if (end === -1) break;
      i = end + (src.startsWith('-->', end) ? 3 : 4);
      continue;
    }
    if (src.startsWith('<!', i) || src.startsWith('<?', i)) {
      const gt = src.indexOf('>', i + 1);
      if (gt === -1) break;
      i = gt + 1;
      continue;
    }
    const gt = src.indexOf('>', i + 1);
    if (gt === -1) break;
    const inner = src.slice(i + 1, gt);
    const closing = inner.startsWith('/');
    const nameMatch = (closing ? inner.slice(1) : inner).match(/^[a-zA-Z][a-zA-Z0-9-]*/);
    if (!nameMatch) { out += '<'; i += 1; continue; }
    const name = nameMatch[0].toLowerCase();
    let rest = inner.slice(nameMatch[0].length + (closing ? 1 : 0));
    let valid = true;
    let selfClose = false;
    while (rest.trim() !== '') {
      rest = rest.replace(/^\s+/, '');
      if (rest === '') break;
      if (rest === '/') { selfClose = true; rest = ''; break; }
      if (!/^[a-zA-Z_:][a-zA-Z0-9_:.\-]*/.test(rest)) { valid = false; break; }
      rest = rest.replace(/^[a-zA-Z_:][a-zA-Z0-9_:.\-]*/, '').replace(/^\s*/, '');
      if (rest.startsWith('=')) {
        rest = rest.slice(1).replace(/^\s*/, '');
        if (rest[0] === '"' || rest[0] === "'") {
          const q = rest[0];
          const endQ = rest.indexOf(q, 1);
          if (endQ === -1) { valid = false; break; }
          rest = rest.slice(endQ + 1);
        } else {
          const m = rest.match(/^[^\s>]+/);
          if (!m) { valid = false; break; }
          rest = rest.slice(m[0].length);
        }
      }
    }
    if (!valid) break;
    if (BANNED.has(name)) {
      if (closing) { i = gt + 1; continue; }
      i = skipBanned(name, gt + 1);
      if (i === n) break;
      continue;
    }
    if (closing) {
      if (ALLOWED.has(name) && stack[stack.length - 1] === name) {
        stack.pop();
        out += '</' + name + '>';
      }
      i = gt + 1;
      continue;
    }
    if (ALLOWED.has(name)) {
      if (!selfClose) { stack.push(name); out += '<' + name + '>'; }
      i = gt + 1;
      continue;
    }
    i = gt + 1;
  }
  while (stack.length) out += '</' + stack.pop() + '>';
  return out;
}

/* ------------------------------------------------------------------ */
/* Term graph: aliases, synonyms, cycles                               */
/* ------------------------------------------------------------------ */

function escapePointer(token) {
  return String(token).replace(/~/g, '~0').replace(/\//g, '~1');
}

function findCycles(edgeMap) {
  const nodes = [...new Set([
    ...edgeMap.keys(),
    ...[...edgeMap.values()].flatMap(set => [...set.keys()]),
  ])].sort();
  const cycles = [];
  for (const start of nodes) {
    const stack = [start];
    const onStack = new Set([start]);
    const visit = node => {
      const targets = [...(edgeMap.get(node) ?? new Set()).keys()].sort();
      for (const next of targets) {
        if (next < start || !nodes.includes(next)) continue;
        if (next === start) {
          cycles.push([...stack, start]);
        } else if (!onStack.has(next)) {
          onStack.add(next);
          stack.push(next);
          visit(next);
          stack.pop();
          onStack.delete(next);
        }
      }
    };
    visit(start);
  }
  cycles.sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)));
  return cycles;
}

function buildTermGraph(aliases, synonyms, errors) {
  const aliasOut = {};
  const synonymOut = {};
  const edges = new Map();
  const addEdge = (from, to) => {
    if (!edges.has(from)) edges.set(from, new Set());
    edges.get(from).add(to);
  };
  if (aliases && typeof aliases === 'object' && !Array.isArray(aliases)) {
    for (const [key, val] of Object.entries(aliases)) {
      const path = '/aliases/' + escapePointer(key);
      if (RESERVED.includes(key)) { errors.push({ path, reason: 'reserved-key' }); continue; }
      if (typeof val !== 'string' || val === '') { errors.push({ path, reason: 'invalid-term' }); continue; }
      if (RESERVED.includes(val)) { errors.push({ path, reason: 'reserved-key' }); continue; }
      aliasOut[key] = val;
      addEdge(key, val);
    }
  }
  if (synonyms && typeof synonyms === 'object' && !Array.isArray(synonyms)) {
    for (const [key, list] of Object.entries(synonyms)) {
      const path = '/synonyms/' + escapePointer(key);
      if (RESERVED.includes(key)) { errors.push({ path, reason: 'reserved-key' }); continue; }
      if (!Array.isArray(list)) { errors.push({ path, reason: 'invalid-term' }); continue; }
      const kept = [];
      const seen = new Set();
      list.forEach((term, idx) => {
        const itemPath = path + '/' + idx;
        if (typeof term !== 'string' || term === '') {
          errors.push({ path: itemPath, reason: 'invalid-term' });
          return;
        }
        if (RESERVED.includes(term)) {
          errors.push({ path: itemPath, reason: 'reserved-key' });
          return;
        }
        if (!seen.has(term)) { seen.add(term); kept.push(term); addEdge(key, term); }
      });
      synonymOut[key] = kept;
    }
  }
  const cycles = findCycles(edges);
  const members = new Set();
  for (const cycle of cycles) for (const node of cycle.slice(0, -1)) members.add(node);
  for (const member of members) {
    delete aliasOut[member];
    delete synonymOut[member];
  }
  return { aliases: aliasOut, synonyms: synonymOut, cycles };
}

function validWildcard(term) {
  if (typeof term !== 'string' || term.length === 0 || term.length > 96) return false;
  if (!/^[A-Za-z0-9 _.*?-]+$/.test(term)) return false;
  const stars = (term.match(/\*/g) ?? []).length;
  const questions = (term.match(/\?/g) ?? []).length;
  if (stars > 2 || term.includes('**') || questions > 8) return false;
  return true;
}

/* ------------------------------------------------------------------ */
/* clean()                                                             */
/* ------------------------------------------------------------------ */

export function clean(input) {
  const source = input && typeof input === 'object' && !Array.isArray(input) ? input : {};
  const errors = [];
  const checkUrl = (value, path) => {
    if (safeUrl(value)) return value;
    errors.push({ path, reason: 'unsafe-url' });
    return null;
  };
  const suggest = source.suggest == null ? null : checkUrl(source.suggest, '/suggest');
  const pins = [];
  const pinList = Array.isArray(source.pins) ? source.pins : [];
  for (const [i, pin] of pinList.entries()) {
    if (!pin || typeof pin !== 'object') continue;
    const target = checkUrl(pin.url, '/pins/' + i + '/url');
    if (target) {
      pins.push({
        title: String(pin.title ?? ''),
        url: target,
        highlight: sanitizeHighlight(pin.highlight),
      });
    }
  }
  const { aliases, synonyms, cycles } = buildTermGraph(source.aliases, source.synonyms, errors);
  const wildcards = [];
  const wildcardList = Array.isArray(source.wildcards) ? source.wildcards : [];
  wildcardList.forEach((term, idx) => {
    if (validWildcard(term)) wildcards.push(term);
    else errors.push({ path: '/wildcards/' + idx, reason: 'unsafe-wildcard' });
  });
  errors.sort((a, b) => (a.path === b.path ? a.reason.localeCompare(b.reason) : a.path.localeCompare(b.path)));
  return {
    suggest,
    pins,
    highlight: sanitizeHighlight(source.highlight),
    aliases,
    synonyms,
    wildcards,
    cycles,
    errors,
  };
}

/* ------------------------------------------------------------------ */
/* Release audit                                                       */
/* ------------------------------------------------------------------ */

function walkDist(dir, base = '') {
  const result = [];
  if (!existsSync(dir)) return result;
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.isSymbolicLink()) continue;
    const rel = base ? base + '/' + entry.name : entry.name;
    const full = join(dir, entry.name);
    if (entry.isDirectory()) result.push(...walkDist(full, rel));
    else if (entry.isFile()) result.push(rel);
  }
  return result.sort();
}

function safeReleasePath(file) {
  if (typeof file !== 'string' || file === '' || file.includes('\\')) return false;
  const parts = file.split('/');
  return parts.every(part => part !== '' && part !== '.' && part !== '..');
}

function digestOf(algorithm, buffer) {
  return algorithm + '-' + createHash(algorithm).update(buffer).digest('base64');
}

const DIGEST_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/;
const DIGEST_LEN = { sha256: 32, sha384: 48, sha512: 64 };

function validDigestDeclaration(value) {
  if (typeof value !== 'string') return false;
  const match = value.match(DIGEST_RE);
  if (!match) return false;
  const algo = match[1];
  const b64 = match[2];
  if (b64.length % 4 !== 0) return false;
  const buf = Buffer.from(b64, 'base64');
  if (buf.length !== DIGEST_LEN[algo] || buf.toString('base64') !== b64) return false;
  return true;
}

/* ----------------------- source map support ----------------------- */

const B64CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64INDEX = new Map([...B64CHARS].map((ch, idx) => [ch, idx]));

function decodeVlqSegment(segment) {
  const values = [];
  let acc = 0;
  let shift = 0;
  for (const ch of segment) {
    const digit = B64INDEX.get(ch);
    if (digit === undefined) return null;
    acc = (acc + ((digit & 31) << shift)) >>> 0;
    if (digit & 32) {
      shift += 5;
    } else {
      const negative = acc & 1;
      const magnitude = acc >>> 1;
      values.push(negative ? -magnitude : magnitude);
      acc = 0;
      shift = 0;
    }
  }
  return values;
}

function parseMappings(mappings) {
  const lines = [];
  let genLine = 0;
  let genCol = 0;
  let source = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  for (const line of String(mappings ?? '').split(';')) {
    genCol = 0;
    const segments = [];
    if (line !== '') {
      for (const segment of line.split(',')) {
        const values = decodeVlqSegment(segment);
        if (!values) continue;
        genCol += values[0] ?? 0;
        const record = { genCol };
        if (values.length >= 4) {
          source += values[1];
          srcLine += values[2];
          srcCol += values[3];
          record.source = source;
          record.srcLine = srcLine;
          record.srcCol = srcCol;
          if (values.length >= 5) {
            nameIdx += values[4];
            record.name = nameIdx;
          }
        }
        segments.push(record);
      }
    }
    lines[genLine] = segments;
    genLine += 1;
  }
  return lines;
}

function locateInParsedLines(parsedLines, targetLine0, targetCol0) {
  const lineSegments = parsedLines[targetLine0];
  if (!lineSegments) return null;
  let chosen = null;
  for (const segment of lineSegments) {
    if (segment.genCol > targetCol0) break;
    if (segment.source !== undefined) chosen = segment;
  }
  if (!chosen) return null;
  return { source: chosen.source, line: chosen.srcLine + 1, column: chosen.srcCol + 1, name: chosen.name };
}

function resolveSourcePath(mapDir, sourceRoot, source, releaseRoot) {
  let path;
  if (isAbsolute(source)) {
    path = normalize(source);
  } else {
    const base = sourceRoot
      ? (isAbsolute(sourceRoot) ? sourceRoot : resolve(mapDir, sourceRoot))
      : mapDir;
    path = resolve(base, source);
  }
  const rel = relative(releaseRoot, path);
  return (rel === '' ? '.' : rel).split('\\').join('/');
}

function findSourceMappingUrl(text) {
  const matches = [
    ...text.matchAll(/\/\/[#@]\s*sourceMappingURL=([^\s*]+)|\/\*[#@]\s*sourceMappingURL=([^*]+?)\s*\*\//g),
  ];
  if (matches.length === 0) return null;
  const last = matches[matches.length - 1];
  return (last[1] ?? last[2]).trim();
}

function loadSourceMap(ref, assetPath, distRoot, fileCache) {
  if (ref.startsWith('data:')) {
    const comma = ref.indexOf(',');
    if (comma === -1) throw new Error('invalid data url');
    const meta = ref.slice(5, comma);
    const payload = ref.slice(comma + 1);
    const text = /;base64/i.test(meta)
      ? Buffer.from(payload, 'base64').toString('utf8')
      : decodeURIComponent(payload.replace(/\+/g, ' '));
    return { map: JSON.parse(text), mapDir: distRoot };
  }
  const query = ref.indexOf('?');
  const cleanRef = query === -1 ? ref : ref.slice(0, query);
  const mapPath = normalize(resolve(dirname(join(distRoot, assetPath)), cleanRef));
  if (!mapPath.startsWith(normalize(distRoot))) throw new Error('map escapes release root');
  if (!fileCache.has(mapPath)) fileCache.set(mapPath, readFileSync(mapPath, 'utf8'));
  return { map: JSON.parse(fileCache.get(mapPath)), mapDir: dirname(mapPath) };
}

function resolveOriginal(assetPath, line1, column1, distRoot, releaseRoot, fileCache, text) {
  const ref = findSourceMappingUrl(text);
  if (!ref) return { original: null, mapError: false };
  let loaded;
  try {
    loaded = loadSourceMap(ref, assetPath, distRoot, fileCache);
  } catch {
    return { original: null, mapError: true };
  }
  const map = loaded.map;
  const mapDir = loaded.mapDir;
  const targetLine0 = line1 - 1;
  const targetCol0 = column1 - 1;
  let hit = null;
  try {
    if (Array.isArray(map.sections) && map.sections.length > 0) {
      const ordered = map.sections
        .filter(section => section && section.offset && section.map)
        .sort((a, b) => a.offset.line - b.offset.line || a.offset.column - b.offset.column);
      let active = null;
      for (const section of ordered) {
        if (section.offset.line < targetLine0 ||
          (section.offset.line === targetLine0 && section.offset.column <= targetCol0)) {
          active = section;
        }
      }
      if (active) {
        const localLine = targetLine0 - active.offset.line;
        const localCol = targetLine0 === active.offset.line
          ? targetCol0 - active.offset.column
          : targetCol0;
        const located = locateInParsedLines(parseMappings(active.map.mappings), localLine, localCol);
        if (located) hit = { located, map: active.map };
      }
    } else {
      const located = locateInParsedLines(parseMappings(map.mappings), targetLine0, targetCol0);
      if (located) hit = { located, map };
    }
  } catch {
    return { original: null, mapError: true };
  }
  if (!hit) return { original: null, mapError: false };
  const sources = hit.map.sources ?? [];
  const sourceName = sources[hit.located.source];
  if (typeof sourceName !== 'string') return { original: null, mapError: false };
  return {
    original: {
      file: resolveSourcePath(mapDir, hit.map.sourceRoot ?? '', sourceName, releaseRoot),
      line: hit.located.line,
      column: hit.located.column,
    },
    mapError: false,
  };
}

const TOKEN_RE = /SEARCH_DEMO_[A-Z0-9]{12}/g;
const SCAN_EXTENSIONS = new Set(['.js', '.mjs', '.cjs', '.css']);

export function audit(root) {
  const releaseRoot = resolve(root);
  const distRoot = join(releaseRoot, 'dist');
  const manifest = readJson(join(releaseRoot, 'release.json'));
  const modules = manifest.modules && typeof manifest.modules === 'object' && !Array.isArray(manifest.modules)
    ? manifest.modules : {};
  const integrityDecl = manifest.integrity && typeof manifest.integrity === 'object' ? manifest.integrity : {};
  const files = walkDist(distRoot);
  const fileSet = new Set(files);
  const fileCache = new Map();
  const readAsset = rel => {
    if (!fileCache.has(rel)) fileCache.set(rel, readFileSync(join(distRoot, rel)));
    return fileCache.get(rel);
  };

  const declared = new Set();
  const requiredDigest = new Set();
  const missing = [];
  const missingSeen = new Set();
  const addMissing = (module, kind, file) => {
    const key = JSON.stringify([module, kind, file ?? null]);
    if (missingSeen.has(key)) return;
    missingSeen.add(key);
    missing.push({ module, kind, file: file ?? null });
  };
  const considerFile = (module, kind, file) => {
    if (file == null) { addMissing(module, kind, null); return; }
    if (!safeReleasePath(file)) {
      addMissing(module, kind, file);
      return;
    }
    if (!fileSet.has(file)) {
      addMissing(module, kind, file);
      return;
    }
    declared.add(file);
  };

  const graph = new Map();
  const missingDepsSeen = new Set();
  const missingDeps = [];
  const moduleNames = Object.keys(modules).sort();

  for (const module of moduleNames) {
    const config = modules[module] && typeof modules[module] === 'object' ? modules[module] : {};
    considerFile(module, 'entry', config.entry ?? null);
    considerFile(module, 'dictionary', config.dictionary ?? null);
    if (config.entry && safeReleasePath(config.entry) && fileSet.has(config.entry)) requiredDigest.add(config.entry);
    for (const kind of ['chunks', 'critical']) {
      const list = Array.isArray(config[kind]) ? config[kind] : [];
      for (const file of list) considerFile(module, kind, file);
      if (kind === 'critical') {
        for (const file of list) {
          if (safeReleasePath(file) && fileSet.has(file)) requiredDigest.add(file);
        }
      }
    }
    const deps = Array.isArray(config.deps) ? config.deps : [];
    graph.set(module, new Set());
    for (const dep of deps) {
      graph.get(module).add(dep);
      if (!Object.prototype.hasOwnProperty.call(modules, dep)) {
        const key = JSON.stringify([module, dep]);
        if (!missingDepsSeen.has(key)) {
          missingDepsSeen.add(key);
          missingDeps.push({ module, dependency: dep });
        }
      }
    }
  }
  missing.sort((a, b) => {
    if (a.module !== b.module) return a.module.localeCompare(b.module);
    const rank = kind => ({ entry: 0, dictionary: 1, chunks: 2, critical: 3 })[kind] ?? 9;
    if (rank(a.kind) !== rank(b.kind)) return rank(a.kind) - rank(b.kind);
    return String(a.file ?? '').localeCompare(String(b.file ?? ''));
  });
  missingDeps.sort((a, b) => a.module.localeCompare(b.module) || a.dependency.localeCompare(b.dependency));

  const edgeMap = new Map();
  for (const [module, deps] of graph) edgeMap.set(module, new Set(deps));
  const cycles = findCycles(edgeMap);

  const orphans = files.filter(file => !file.endsWith('.map') && !declared.has(file)).sort();

  const integrity = [];
  const integritySeen = new Set();
  const reportIntegrity = (file, status) => {
    if (integritySeen.has(file)) return;
    integritySeen.add(file);
    integrity.push({ file, status });
  };
  for (const file of [...requiredDigest].sort()) {
    if (!Object.prototype.hasOwnProperty.call(integrityDecl, file)) reportIntegrity(file, 'missing');
  }
  for (const file of Object.keys(integrityDecl).sort()) {
    const value = integrityDecl[file];
    if (!validDigestDeclaration(value)) { reportIntegrity(file, 'invalid'); continue; }
    if (!fileSet.has(file)) { reportIntegrity(file, 'missing-file'); continue; }
    const algo = value.slice(0, value.indexOf('-'));
    if (digestOf(algo, readAsset(file)) !== value) reportIntegrity(file, 'mismatch');
  }
  integrity.sort((a, b) => a.file.localeCompare(b.file) || a.status.localeCompare(b.status));

  const tokens = [];
  const mapErrorsSeen = new Set();
  const mapErrors = [];
  const flagMapError = file => {
    if (!mapErrorsSeen.has(file)) { mapErrorsSeen.add(file); mapErrors.push(file); }
  };
  for (const file of files) {
    const dot = file.lastIndexOf('.');
    const ext = dot === -1 ? '' : file.slice(dot);
    if (!SCAN_EXTENSIONS.has(ext)) continue;
    const text = readAsset(file).toString('utf8');
    const mappingRef = findSourceMappingUrl(text);
    if (mappingRef) {
      const probe = resolveOriginal(file, 1, 1, distRoot, releaseRoot, fileCache, text);
      if (probe.mapError) flagMapError(file);
    }
    const lineStarts = [0];
    for (let k = 0; k < text.length; k += 1) {
      if (text[k] === '\n') lineStarts.push(k + 1);
    }
    const lineOf = index => {
      let lo = 0;
      let hi = lineStarts.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (lineStarts[mid] <= index) lo = mid;
        else hi = mid - 1;
      }
      return lo;
    };
    TOKEN_RE.lastIndex = 0;
    let match;
    while ((match = TOKEN_RE.exec(text)) !== null) {
      const index = match.index;
      const line = lineOf(index);
      const column = [...text.slice(lineStarts[line], index)].length + 1;
      const lineNo = line + 1;
      const resolution = resolveOriginal(file, lineNo, column, distRoot, releaseRoot, fileCache, text);
      tokens.push({ file, line: lineNo, column, original: resolution.original });
      if (resolution.mapError) flagMapError(file);
    }
  }
  tokens.sort((a, b) => a.file.localeCompare(b.file) || a.line - b.line || a.column - b.column);
  mapErrors.sort();

  return { orphans, missing, missingDeps, cycles, integrity, tokens, mapErrors };
}

/* ------------------------------------------------------------------ */
/* Benchmark                                                           */
/* ------------------------------------------------------------------ */

function buildBenchFixture(target) {
  const dist = join(target, 'dist');
  mkdirSync(join(dist, 'maps'), { recursive: true });
  const modules = {};
  const integrity = {};
  for (let m = 0; m < 180; m += 1) {
    const name = 'mod' + String(m).padStart(3, '0');
    const entry = name + '.js';
    const dictionary = name + '.dat';
    const js = 'export const t' + m + ' = "SEARCH_DEMO_' + String(m).padStart(12, '0') + '";\n'
      + '//# sourceMappingURL=maps/' + name + '.map\n';
    writeFileSync(join(dist, entry), js);
    writeFileSync(join(dist, dictionary), 'term' + m + '\n');
    writeFileSync(join(dist, 'maps', name + '.map'), JSON.stringify({
      version: 3,
      sources: ['../src/' + name + '.ts'],
      mappings: 'AAAA',
    }));
    integrity[entry] = digestOf('sha256', Buffer.from(js, 'utf8'));
    modules[name] = {
      entry,
      dictionary,
      chunks: [],
      deps: m > 0 ? ['mod' + String(m - 1).padStart(3, '0')] : [],
    };
  }
  writeFileSync(join(target, 'release.json'), JSON.stringify({ modules, integrity }));
}

function bench() {
  const sample = readJson('examples/search.json');
  const target = join(process.env.TMPDIR ?? '/tmp', 'searchshield-bench-' + process.pid);
  try {
    buildBenchFixture(target);
    const start = performance.now();
    for (let i = 0; i < 3200; i += 1) clean(sample);
    audit(target);
    return {
      configs: 3200,
      modules: 180,
      seconds: (performance.now() - start) / 1000,
      rss_bytes: process.resourceUsage().maxRSS * 1024,
    };
  } finally {
    rmSync(target, { recursive: true, force: true });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [command, input] = process.argv.slice(2);
  try {
    let result;
    if (command === 'clean' && input) result = clean(readJson(input));
    else if (command === 'audit' && input) result = audit(input);
    else if (command === 'bench' && !input) result = bench();
    else throw new Error('Usage: searchshield.mjs clean <config> | audit <release> | bench');
    console.log(JSON.stringify(result));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
