import { readdirSync, readFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { join, posix } from 'node:path';
import { pathToFileURL } from 'node:url';
import { tmpdir } from 'node:os';

const readJson = file => JSON.parse(readFileSync(file, 'utf8'));
const RESERVED = new Set(['__proto__', 'constructor', 'prototype']);
const BANNED = new Set([
  'script', 'style', 'iframe', 'object', 'template', 'svg', 'math', 'noscript',
  'textarea', 'title', 'xmp', 'noembed', 'noframes', 'plaintext',
]);
const HIGHLIGHT_TAGS = new Set(['mark', 'b', 'em']);
const LOCAL_SUFFIXES = new Set(['local', 'localdomain', 'localhost', 'example', 'invalid', 'test', 'onion']);
const BASE64_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

const escapePointer = segment => String(segment).replace(/~/g, '~0').replace(/\//g, '~1');
const pointer = (...segments) => '/' + segments.map(escapePointer).join('/');

function percentDecode(value) {
  let text = value;
  for (let pass = 0; pass < 3; pass++) {
    if (!/%[0-9A-Fa-f]{2}/.test(text)) break;
    text = text.replace(/%([0-9A-Fa-f]{2})/g, (_, hex) => String.fromCharCode(parseInt(hex, 16)));
  }
  return text;
}

function unsafePath(pathname) {
  if (typeof pathname !== 'string') return true;
  const decoded = percentDecode(pathname);
  if (/[\\]/.test(decoded)) return true;
  if (/[\u0000-\u001F\u007F]/.test(decoded)) return true;
  const segments = decoded.split(/[\\/]/);
  return segments.some(segment => segment === '..');
}

function ipv4Public(host) {
  const parts = host.split('.');
  if (parts.length !== 4) return false;
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return false;
    if (part.length > 1 && part.startsWith('0')) return false;
    if (Number(part) > 255) return false;
  }
  const a = Number(parts[0]); const b = Number(parts[1]); const c = Number(parts[2]);
  if (a === 0 || a === 127 || a === 10) return false;
  if (a === 172 && b >= 16 && b <= 31) return false;
  if (a === 192 && b === 168) return false;
  if (a === 169 && b === 254) return false;
  if (a === 100 && b >= 64 && b <= 127) return false;
  if (a === 192 && b === 0) return false;
  if (a === 198 && (b === 18 || b === 19)) return false;
  if (a === 198 && b === 51 && c === 100) return false;
  if (a === 192 && b === 88 && c === 99) return false;
  if (a === 203 && b === 0 && c === 113) return false;
  if (a >= 224) return false;
  return true;
}

function ipv6Public(host) {
  if (typeof host !== 'string' || !host.includes(':')) return false;
  const lower = host.toLowerCase();
  const mapped = /^(?:0{1,4}:){0,5}0{1,4}:ffff:([\d.]+)$/.exec(lower)
    || /^(?:::|0{1,4}:0{1,4}:0{1,4}:0{1,4}:)([\d.]+)$/.exec(lower)
    || /^(?:::ffff:)([\d.]+)$/.exec(lower);
  if (mapped && /^\d{1,3}(\.\d{1,3}){3}$/.test(mapped[1])) return ipv4Public(mapped[1]);
  const parts = lower.split(':');
  const head = parts[0] || '0';
  if (!/^[0-9a-f]{1,4}$/.test(head)) return false;
  const first = parseInt(head, 16);
  const second = parts[1] && /^[0-9a-f]{1,4}$/.test(parts[1]) ? parseInt(parts[1], 16) : 0;
  if (first < 0x2000 || first > 0x3fff) return false;
  if (first === 0x2001 && (second === 0 || second === 0xdb8)) return false;
  if (first === 0x2002) return false;
  if (first === 0x3fff) return false;
  return true;
}

function hostPublic(host) {
  if (typeof host !== 'string' || host === '') return false;
  let name = host;
  const bracketed = name.length > 2 && name.startsWith('[') && name.endsWith(']');
  if (bracketed) name = name.slice(1, -1);
  else if (name.endsWith('.') && name.length > 1) name = name.slice(0, -1);
  if (bracketed || name.includes(':')) return ipv6Public(name);
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(name)) return ipv4Public(name);
  if (/[^A-Za-z0-9_.-]/.test(name)) return false;
  const labels = name.toLowerCase().split('.');
  if (labels.length < 2) return false;
  if (labels.some(label => label === '')) return false;
  const tld = labels[labels.length - 1];
  if (LOCAL_SUFFIXES.has(tld)) return false;
  if (labels[0] === 'localhost') return false;
  return true;
}

function safeUrl(value) {
  if (typeof value !== 'string' || value.length === 0) return false;
  if (/[\u0000-\u001F\u007F]/.test(value)) return false;
  if (/[\\]/.test(value)) return false;
  if (/\s/.test(value)) return false;
  if (/\p{Cc}/u.test(value)) return false;
  if (/^\/(?!\/)/.test(value)) {
    const pathname = value.split(/[?#]/)[0];
    return !unsafePath(pathname);
  }
  if (!/^https:/i.test(value)) return false;
  let rest = value.slice(6);
  if (!rest.startsWith('//')) return false;
  rest = rest.slice(2);
  let end = rest.search(/[/?#]/);
  if (end < 0) end = rest.length;
  const rawAuthority = rest.slice(0, end);
  const pathPart = rest.slice(end);
  if (rawAuthority === '') return false;
  const authority = percentDecode(rawAuthority);
  if (authority.includes('@') || /[^A-Za-z0-9_.:[\]-]/.test(authority)) return false;
  let host;
  if (authority.startsWith('[')) {
    const close = authority.indexOf(']');
    if (close < 0) return false;
    host = authority.slice(0, close + 1);
    const tail = authority.slice(close + 1);
    if (tail !== '' && !/^:\d{1,5}$/.test(tail)) return false;
    if (!/^[0-9A-Fa-f:.]+$/.test(host.slice(1, -1))) return false;
  } else {
    const match = /^([^:]+)(?::(\d{1,5}))?$/.exec(authority);
    if (!match || (match[2] != null && Number(match[2]) > 65535)) return false;
    host = match[1];
  }
  if (!hostPublic(host)) return false;
  const pathname = pathPart.split(/[?#]/)[0];
  return !unsafePath(pathname);
}

function highlight(value) {
  if (typeof value !== 'string') return '';
  let out = '';
  let i = 0;
  const n = value.length;
  const stack = [];
  while (i < n) {
    const lt = value.indexOf('<', i);
    if (lt < 0) { out += value.slice(i); break; }
    out += value.slice(i, lt);
    i = lt;
    if (value.startsWith('<!--', i)) {
      if (value.startsWith('<!-->', i)) { i += 5; continue; }
      let end = value.indexOf('-->', i + 4);
      const bang = value.indexOf('--!>', i + 4);
      if (bang >= 0 && (end < 0 || bang < end)) end = bang + 1;
      if (end < 0) { i = n; break; }
      i = end + 3;
      continue;
    }
    if (value.startsWith('<!', i) || value.startsWith('<?', i)) {
      const gt = value.indexOf('>', i + 2);
      if (gt < 0) { i = n; break; }
      i = gt + 1;
      continue;
    }
    const closing = value[i + 1] === '/';
    const start = i + (closing ? 2 : 1);
    let j = start;
    if (!/[A-Za-z]/.test(value[start] ?? '')) { out += '<'; i++; continue; }
    while (j < n && /[A-Za-z0-9-]/.test(value[j])) j++;
    const rawName = value.slice(start, j);
    const lower = rawName.toLowerCase();
    let k = j;
    let quote = null;
    while (k < n) {
      const ch = value[k];
      if (quote) { if (ch === quote) quote = null; }
      else if (ch === '"' || ch === "'") quote = ch;
      else if (ch === '>') break;
      k++;
    }
    if (k >= n) { i = n; break; }
    if (BANNED.has(lower)) {
      if (closing) { i = k + 1; continue; }
      const re = new RegExp('</' + lower + '\\s*>', 'gi');
      re.lastIndex = k + 1;
      const close = re.exec(value);
      if (!close) { i = n; break; }
      i = close.index + close[0].length;
      continue;
    }
    const allowed = rawName === lower && HIGHLIGHT_TAGS.has(lower);
    let selfClosing = false;
    let look = k - 1;
    while (look > j && /\s/.test(value[look])) look--;
    if (value[look] === '/') selfClosing = true;
    if (closing) {
      if (allowed) {
        const at = stack.lastIndexOf(lower);
        if (at >= 0) {
          for (let s = stack.length - 1; s >= at; s--) out += '</' + stack[s] + '>';
          stack.length = at;
        }
      }
      i = k + 1;
      continue;
    }
    if (allowed && !selfClosing) { out += '<' + lower + '>'; stack.push(lower); }
    i = k + 1;
    continue;
  }
  while (stack.length) out += '</' + stack.pop() + '>';
  return out;
}

const WILDCARD_ALLOWED = /[\p{L}\p{Nd} _.\-*?]/u;

function wildcardProblem(term) {
  if (typeof term !== 'string') return 'invalid-term';
  if (term.length > 96) return 'unsafe-wildcard';
  for (const ch of term) {
    if (!WILDCARD_ALLOWED.test(ch)) return 'unsafe-wildcard';
  }
  const stars = (term.match(/\*/g) ?? []).length;
  const questions = (term.match(/\?/g) ?? []).length;
  if (stars > 2 || questions > 8) return 'unsafe-wildcard';
  if (/\*\*/.test(term)) return 'unsafe-wildcard';
  return null;
}

function compareNodes(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function buildGraph(aliases, synonyms, errors) {
  const nodes = new Set();
  const edges = new Map();
  const addEdge = (from, to) => {
    nodes.add(from); nodes.add(to);
    if (!edges.has(from)) edges.set(from, new Set());
    edges.get(from).add(to);
  };
  const add = (map, path, isList) => {
    for (const key of Object.keys(map)) {
      if (RESERVED.has(key)) {
        errors.push({ path: pointer(path, key), reason: 'reserved-key' });
        continue;
      }
      const value = map[key];
      if (isList && !Array.isArray(value)) {
        errors.push({ path: pointer(path, key), reason: 'invalid-term' });
        continue;
      }
      const targets = isList ? value : [value];
      nodes.add(key);
      for (const [index, target] of targets.entries()) {
        const at = isList ? pointer(path, key, index) : pointer(path, key);
        if (typeof target !== 'string') {
          errors.push({ path: at, reason: 'invalid-term' });
          continue;
        }
        if (RESERVED.has(target)) {
          errors.push({ path: at, reason: 'reserved-key' });
          continue;
        }
        addEdge(key, target);
      }
    }
  };
  add(aliases, 'aliases', false);
  add(synonyms, 'synonyms', true);
  return { nodes, edges };
}

function findCycles({ nodes, edges }) {
  const cycles = [];
  const ordered = [...nodes].sort(compareNodes);
  for (const start of ordered) {
    const path = [start];
    const used = new Set([start]);
    const walk = node => {
      for (const next of (edges.get(node) ?? [])) {
        if (next === start) {
          cycles.push([...path, start]);
          continue;
        }
        if (used.has(next) || compareNodes(next, start) <= 0) continue;
        used.add(next);
        path.push(next);
        walk(next);
        path.pop();
        used.delete(next);
      }
    };
    walk(start);
  }
  return cycles;
}

export function clean(input) {
  const errors = [];
  const source = input && typeof input === 'object' ? input : {};
  function url(value, path) {
    if (safeUrl(value)) return value;
    errors.push({ path, reason: 'unsafe-url' });
    return null;
  }
  const suggest = source.suggest == null ? null : url(source.suggest, '/suggest');
  const pins = [];
  const rawPins = Array.isArray(source.pins) ? source.pins : [];
  for (const [i, pin] of rawPins.entries()) {
    if (pin == null || typeof pin !== 'object') {
      errors.push({ path: pointer('pins', i, 'url'), reason: 'unsafe-url' });
      continue;
    }
    const target = url(pin.url, pointer('pins', i, 'url'));
    if (target) {
      pins.push({
        title: pin.title == null ? '' : String(pin.title),
        url: target,
        highlight: highlight(pin.highlight),
      });
    }
  }
  const isMap = value => value != null && typeof value === 'object' && !Array.isArray(value);
  const aliases = isMap(source.aliases) ? source.aliases : {};
  const synonyms = isMap(source.synonyms) ? source.synonyms : {};
  const graph = buildGraph(aliases, synonyms, errors);
  if (Array.isArray(source.aliases)) errors.push({ path: '/aliases', reason: 'invalid-term' });
  if (Array.isArray(source.synonyms)) errors.push({ path: '/synonyms', reason: 'invalid-term' });
  const cycles = findCycles(graph).sort((a, b) => {
    const n = Math.min(a.length, b.length);
    for (let i = 0; i < n; i++) {
      const diff = compareNodes(a[i], b[i]);
      if (diff) return diff;
    }
    return a.length - b.length;
  });

  const cycleNodes = new Set();
  for (const cycle of cycles) for (const node of cycle) cycleNodes.add(node);

  const cleanMap = (map, isList) => {
    const result = {};
    for (const key of Object.keys(map)) {
      if (RESERVED.has(key) || cycleNodes.has(key)) continue;
      const value = map[key];
      if (isList) {
        if (!Array.isArray(value)) continue;
        const targets = [];
        for (const target of value) {
          if (typeof target !== 'string' || RESERVED.has(target)) continue;
          if (!targets.includes(target)) targets.push(target);
        }
        result[key] = targets;
      } else {
        if (typeof value !== 'string' || RESERVED.has(value)) continue;
        result[key] = value;
      }
    }
    return result;
  };

  const wildcards = [];
  const rawWildcards = Array.isArray(source.wildcards) ? source.wildcards : [];
  for (const [i, term] of rawWildcards.entries()) {
    const problem = wildcardProblem(term);
    if (problem) errors.push({ path: pointer('wildcards', i), reason: problem });
    else wildcards.push(term);
  }

  errors.sort((a, b) => compareNodes(a.path, b.path));
  return {
    suggest,
    pins,
    highlight: highlight(source.highlight),
    aliases: cleanMap(aliases, false),
    synonyms: cleanMap(synonyms, true),
    wildcards,
    cycles,
    errors,
  };
}

const SCRIPT_EXT = new Set(['js', 'mjs', 'cjs', 'jsx', 'ts', 'tsx', 'css']);

function splitExtension(rel) {
  const dot = rel.lastIndexOf('.');
  return dot < 0 ? '' : rel.slice(dot + 1).toLowerCase();
}

function validRelPath(value) {
  if (typeof value !== 'string' || value === '') return false;
  if (value.includes('\\')) return false;
  if (/[\u0000-\u001F\u007F]/.test(value)) return false;
  const segments = value.split('/');
  return segments.every(segment => segment !== '' && segment !== '.' && segment !== '..');
}

function walkDir(dir) {
  const entries = readdirSync(dir, { withFileTypes: true });
  const files = [];
  const subdirs = [];
  for (const entry of entries) {
    if (entry.isDirectory()) subdirs.push(entry.name);
    else if (entry.isFile()) files.push(entry.name);
  }
  let result = files.slice();
  for (const name of subdirs.sort(compareNodes)) {
    const nested = walkDir(join(dir, name));
    for (const rel of nested) result.push(name + '/' + rel);
  }
  return result;
}

function decodeVlq(input, state) {
  let index = 0;
  while (index < input.length) {
    let value = 0;
    let shift = 0;
    let cont = true;
    while (cont && index < input.length) {
      const ch = input[index++];
      const digit = BASE64_ALPHABET.indexOf(ch);
      if (digit < 0) return null;
      cont = digit & 32;
      value += (digit & 31) << shift;
      shift += 5;
    }
    const negative = value & 1;
    value >>= 1;
    state.push(negative ? -value : value);
  }
  return state;
}

function decodeMappings(text) {
  const lines = [];
  let genCol = 0;
  let src = 0;
  let srcLine = 0;
  let srcCol = 0;
  let name = 0;
  for (const rawLine of text.split(';')) {
    const segments = [];
    genCol = 0;
    if (rawLine !== '') {
      for (const rawSeg of rawLine.split(',')) {
        if (rawSeg === '') continue;
        const values = decodeVlq(rawSeg, []);
        if (!values || values.length === 0) return null;
        genCol += values[0];
        const seg = { col: genCol };
        if (values.length >= 4) {
          src += values[1];
          srcLine += values[2];
          srcCol += values[3];
          seg.src = src;
          seg.line = srcLine;
          seg.column = srcCol;
          if (values.length >= 5) {
            name += values[4];
            seg.name = name;
          }
        }
        segments.push(seg);
      }
    }
    lines.push(segments);
  }
  return lines;
}

function safeDecode(uri) {
  try { return decodeURIComponent(uri); } catch { return uri; }
}

function loadMap(root, token, assetRel, baseDir) {
  const assetDir = baseDir != null
    ? baseDir
    : (posix.dirname(assetRel) === '.' ? '' : posix.dirname(assetRel));
  let text;
  let dir = assetDir;
  try {
    if (/^data:/i.test(token)) {
      const comma = token.indexOf(',');
      if (comma < 0) return null;
      const meta = token.slice(5, comma);
      const payload = token.slice(comma + 1);
      if (/;base64/i.test(meta)) {
        const buffer = Buffer.from(safeDecode(payload), 'base64');
        text = buffer.toString('utf8');
      } else {
        text = safeDecode(payload);
      }
    } else {
      const bare = token.split('#')[0].split('?')[0];
      if (bare === '') return null;
      dir = bare.startsWith('/') ? '' : posix.dirname(posix.join(assetDir, bare));
      const target = bare.startsWith('/')
        ? join(root, bare.slice(1))
        : join(root, 'dist', assetDir, bare);
      text = readFileSync(target, 'utf8');
    }
  } catch {
    return null;
  }
  let map;
  try { map = JSON.parse(text); } catch { return null; }
  if (!map || typeof map !== 'object' || Array.isArray(map)) return null;
  return { map, dir: posix.normalize(dir) === '.' ? '' : posix.normalize(dir) };
}
function buildOriginal(map, mapDirRel, root, assetRel, mapDir) {
  const byLine = new Map();
  const pushSegment = (line, col, file, oline, ocol) => {
    if (!byLine.has(line)) byLine.set(line, []);
    byLine.get(line).push({ col, file, oline, ocol });
  };
  const sourceRoot = typeof map.sourceRoot === 'string' ? map.sourceRoot : '';
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const resolveSource = index => {
    if (index < 0 || index >= sources.length) return null;
    const source = sources[index];
    if (typeof source !== 'string' || source === '') return null;
    const combined = sourceRoot ? posix.join(sourceRoot, source) : source;
    return posix.normalize(posix.join('dist', mapDirRel, combined));
  };
  const ingest = (text, baseLine, baseCol, innerRoot, innerSources) => {
    const decoded = decodeMappings(text);
    if (!decoded) return false;
    for (let line = 0; line < decoded.length; line++) {
      const targetLine = baseLine + line;
      for (const seg of decoded[line]) {
        const genCol = line === 0 ? baseCol + seg.col : seg.col;
        if (seg.src == null) {
          pushSegment(targetLine, genCol, null, 0, 0);
          continue;
        }
        let file;
        if (innerSources) {
          const source = innerSources[seg.src];
          if (typeof source !== 'string' || source === '') return false;
          const combined = innerRoot ? posix.join(innerRoot, source) : source;
          file = posix.normalize(posix.join('dist', mapDirRel, combined));
        } else {
          file = resolveSource(seg.src);
          if (file == null) return false;
        }
        pushSegment(targetLine, genCol, file, seg.line, seg.column);
      }
    }
    return true;
  };
  if (typeof map.mappings === 'string') {
    if (!ingest(map.mappings, 0, 0, null, null)) return { error: true };
  } else if (Array.isArray(map.sections)) {
    for (const section of map.sections) {
      if (!section || typeof section !== 'object') continue;
      const offset = section.offset ?? {};
      const baseLine = Number.isInteger(offset.line) ? offset.line : 0;
      const baseCol = Number.isInteger(offset.column) ? offset.column : 0;
      const inner = section.map;
      if (typeof section.url === 'string' && inner == null) {
        const nested = loadMap(root, section.url, assetRel, mapDir);
        if (!nested) return { error: true };
        const built = buildOriginal(nested.map, nested.dir, root, assetRel, nested.dir);
        if (built.error) return { error: true };
        for (let line = 0; line <= built.maxLine; line++) {
          for (const seg of (built.byLine.get(line) ?? [])) {
            pushSegment(baseLine + line, line === 0 ? baseCol + seg.col : seg.col, seg.file, seg.oline, seg.ocol);
          }
        }
        continue;
      }
      if (!inner || typeof inner !== 'object' || typeof inner.mappings !== 'string') continue;
      const innerRoot = typeof inner.sourceRoot === 'string' ? inner.sourceRoot : '';
      const innerSources = Array.isArray(inner.sources) ? inner.sources : [];
      if (!ingest(inner.mappings, baseLine, baseCol, innerRoot, innerSources)) return { error: true };
    }
  } else {
    return { error: true };
  }
  for (const list of byLine.values()) list.sort((a, b) => a.col - b.col);
  let maxLine = -1;
  for (const line of byLine.keys()) if (line > maxLine) maxLine = line;
  return { byLine, maxLine };
}

function querySegment(byLine, line, column) {
  const list = byLine.get(line);
  if (!list || list.length === 0) return null;
  let lo = 0;
  let hi = list.length - 1;
  let best = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (list[mid].col <= column) { best = mid; lo = mid + 1; }
    else hi = mid - 1;
  }
  if (best < 0) return null;
  const seg = list[best];
  if (seg.file == null) return null;
  return { file: seg.file, line: seg.oline + 1, column: seg.ocol + 1 };
}

const MAP_DIRECTIVE_BLOCK = /\/\*[#@]\s*sourceMappingURL=([^\s*'"<>]+)\s*\*\/|\/\/[#@]\s*sourceMappingURL=([^\s'"<>]+)|<!--[#@]\s*sourceMappingURL=([^\s'"<>]+)\s*-->/g;
const TOKEN_PATTERN = /SEARCH_DEMO_[A-Z0-9]{12}(?![A-Z0-9])/g;

export function audit(root) {
  const manifest = readJson(join(root, 'release.json')) ?? {};
  const modules = manifest.modules != null && typeof manifest.modules === 'object' ? manifest.modules : {};
  const distFiles = walkDir(join(root, 'dist'));
  const distSet = new Set(distFiles);

  const declared = new Set();
  const missing = [];
  const moduleNames = Object.keys(modules);
  const missingDeps = [];
  const seenDeps = new Set();
  const depEdges = new Map();
  for (const name of moduleNames) depEdges.set(name, new Set());

  const requiredIntegrity = new Set();

  for (const module of moduleNames) {
    const config = modules[module] != null && typeof modules[module] === 'object' ? modules[module] : {};
    for (const kind of ['entry', 'dictionary']) {
      const value = config[kind];
      if (value == null) {
        missing.push({ module, kind, file: null });
        continue;
      }
      if (!validRelPath(value)) {
        missing.push({ module, kind, file: value });
        continue;
      }
      declared.add(value);
      if (!distSet.has(value)) missing.push({ module, kind, file: value });
      if (kind === 'entry') requiredIntegrity.add(value);
    }
    for (const kind of ['chunks', 'critical']) {
      const value = config[kind];
      if (value == null) continue;
      if (!Array.isArray(value)) {
        missing.push({ module, kind, file: null });
        continue;
      }
      for (const file of value) {
        if (!validRelPath(file)) {
          missing.push({ module, kind, file });
          continue;
        }
        declared.add(file);
        if (!distSet.has(file)) missing.push({ module, kind, file });
        if (kind === 'critical') requiredIntegrity.add(file);
      }
    }
    const deps = Array.isArray(config.deps) ? config.deps : [];
    for (const dependency of deps) {
      if (typeof dependency === 'string' && moduleNames.includes(dependency)) {
        depEdges.get(module).add(dependency);
        continue;
      }
      const key = module + '\u0000' + dependency;
      if (seenDeps.has(key)) continue;
      seenDeps.add(key);
      missingDeps.push({ module, dependency });
    }
  }

  missing.sort((a, b) => compareNodes(a.module, b.module) || compareNodes(a.kind, b.kind)
    || compareNodes(String(a.file), String(b.file)));
  missingDeps.sort((a, b) => compareNodes(a.module, b.module)
    || compareNodes(String(a.dependency), String(b.dependency)));

  const nodes = new Set(moduleNames);
  for (const [from, dests] of depEdges) for (const to of dests) nodes.add(to);
  const cycles = findCycles({ nodes, edges: depEdges }).sort((a, b) => {
    const n = Math.min(a.length, b.length);
    for (let i = 0; i < n; i++) {
      const diff = compareNodes(a[i], b[i]);
      if (diff) return diff;
    }
    return a.length - b.length;
  });

  const orphans = [];
  for (const file of distFiles) {
    if (file.endsWith('.map')) continue;
    if (declared.has(file)) continue;
    orphans.push(file);
  }
  orphans.sort(compareNodes);

  const integrityMap = manifest.integrity != null && typeof manifest.integrity === 'object' && !Array.isArray(manifest.integrity)
    ? manifest.integrity : {};
  const integrity = [];
  const integrityTargets = new Set(requiredIntegrity);
  for (const file of Object.keys(integrityMap)) integrityTargets.add(file);
  for (const file of [...integrityTargets].sort(compareNodes)) {
    const declaration = Object.prototype.hasOwnProperty.call(integrityMap, file) ? integrityMap[file] : undefined;
    let status = null;
    if (typeof declaration !== 'string') status = 'missing';
    else {
      const match = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+(?:=[A-Za-z0-9+/]*)?)$/.exec(declaration);
      if (!match) status = 'invalid';
      else if (!distSet.has(file)) status = 'missing-file';
      else {
        let content;
        try { content = readFileSync(join(root, 'dist', file)); } catch { content = null; }
        if (content == null) status = 'missing-file';
        else {
          const algorithm = match[1];
          const digest = createHash(algorithm).update(content).digest('base64');
          if (digest !== match[2]) status = 'mismatch';
        }
      }
    }
    if (status) integrity.push({ file, status });
  }

  const tokens = [];
  const mapErrors = [];
  const mapCache = new Map();
  const resolveMapping = (asset, text) => {
    const directive = [...text.matchAll(MAP_DIRECTIVE_BLOCK)].pop();
    if (!directive) return { mapping: null, broken: false, present: false };
    const token = directive[1] ?? directive[2] ?? directive[3];
    if (token == null) return { mapping: null, broken: false, present: true };
    const key = asset + '\u0000' + token;
    if (mapCache.has(key)) {
      const cached = mapCache.get(key);
      return { mapping: cached, broken: cached === null, present: true };
    }
    const loaded = loadMap(root, token, asset);
    if (!loaded) { mapCache.set(key, null); return { mapping: null, broken: true, present: true }; }
    const built = buildOriginal(loaded.map, loaded.dir, root, asset, loaded.dir);
    if (built.error) { mapCache.set(key, null); return { mapping: null, broken: true, present: true }; }
    mapCache.set(key, built.byLine);
    return { mapping: built.byLine, broken: false, present: true };
  };
  for (const asset of distFiles) {
    const ext = splitExtension(asset);
    if (!SCRIPT_EXT.has(ext)) continue;
    let text;
    try { text = readFileSync(join(root, 'dist', asset), 'utf8'); } catch { continue; }
    const matches = [...text.matchAll(TOKEN_PATTERN)];
    const resolved = resolveMapping(asset, text);
    if (resolved.broken) mapErrors.push(asset);
    if (matches.length === 0) continue;
    // Compute positions with UTF-16 line/column bookkeeping.
    let line = 1;
    let lineStart = 0;
    const positions = [];
    let cursor = 0;
    for (const match of matches) {
      const index = match.index;
      while (true) {
        const next = text.indexOf('\n', cursor);
        if (next < 0 || next >= index) break;
        line += 1;
        lineStart = next + 1;
        cursor = next + 1;
      }
      cursor = index;
      positions.push({ line, column: index - lineStart + 1, original: null });
    }
    if (!resolved.broken && resolved.mapping) {
      for (const position of positions) {
        const found = querySegment(resolved.mapping, position.line - 1, position.column - 1);
        if (found) position.original = found;
      }
    }
    for (const position of positions) {
      tokens.push({ file: asset, line: position.line, column: position.column, original: position.original });
    }
  }
  tokens.sort((a, b) => compareNodes(a.file, b.file) || a.line - b.line || a.column - b.column);
  mapErrors.sort(compareNodes);
  const uniqueMapErrors = [...new Set(mapErrors)];

  return { orphans, missing, missingDeps, cycles, integrity, tokens, mapErrors: uniqueMapErrors };
}

function encodeVlq(value) {
  let magnitude = value < 0 ? ((-value) << 1) | 1 : value << 1;
  let out = '';
  do {
    let digit = magnitude & 31;
    magnitude >>>= 5;
    if (magnitude > 0) digit |= 32;
    out += BASE64_ALPHABET[digit];
  } while (magnitude > 0);
  return out;
}

function makeConfig(index) {
  return {
    suggest: '/suggest?q=term' + index,
    pins: [
      { title: 'Card ' + index, url: '/handbook/term' + index, highlight: '<b>Term ' + index + '</b>' },
      { title: 'Remote ' + index, url: 'https://docs.example.com/t/' + index, highlight: '<mark>remote</mark>' },
      { title: 'Bad ' + index, url: 'https://10.0.0.' + (index % 200) + '/x', highlight: 'x' },
    ],
    highlight: 'Intro <mark>term' + index + '</mark> and <em>detail</em>',
    aliases: { ['alias' + index]: 'term' + index },
    synonyms: { ['term' + index]: ['variant' + index, 'alias' + index] },
    wildcards: ['term' + index + '-??', 'mode*'],
  };
}

function primeRelease(root, moduleCount) {
  mkdirSync(join(root, 'dist', 'maps'), { recursive: true });
  mkdirSync(join(root, 'dist', 'chunks'), { recursive: true });
  const modules = {};
  const integrity = {};
  for (let i = 0; i < moduleCount; i++) {
    const name = 'm' + i;
    const entry = 'chunks/e' + i + '.js';
    const dictionary = 'chunks/d' + i + '.dat';
    const chunk = 'chunks/c' + i + '.js';
    const entryCode = 'SEARCH_DEMO_' + ('E' + i).padStart(12, '0').slice(-12)
      + '.slice\nSEARCH_DEMO_' + ('F' + i).padStart(12, '0').slice(-12) + '.join\n'
      + '//# sourceMappingURL=../maps/e' + i + '.map\n';
    const chunkCode = 'SEARCH_DEMO_' + ('G' + i).padStart(12, '0').slice(-12) + '\n';
    writeFileSync(join(root, 'dist', entry), entryCode);
    writeFileSync(join(root, 'dist', chunk), chunkCode);
    writeFileSync(join(root, 'dist', dictionary), 'term' + i + '\n');
    const map = JSON.stringify({
      version: 3,
      sourceRoot: '../src',
      sources: ['file' + i + '.ts', 'other' + i + '.ts'],
      mappings: encodeVlq(0) + encodeVlq(0) + encodeVlq(0) + encodeVlq(i % 7)
        + ';' + encodeVlq(0) + encodeVlq(1) + encodeVlq(4) + encodeVlq(2),
    });
    writeFileSync(join(root, 'dist', 'maps', 'e' + i + '.map'), map);
    modules[name] = {
      entry,
      dictionary,
      chunks: [chunk],
      critical: i % 3 === 0 ? [chunk] : [],
      deps: i === 0 ? ['m' + (moduleCount - 1)] : ['m' + (i - 1)],
    };
    const algorithm = i % 3 === 0 ? 'sha256' : i % 3 === 1 ? 'sha384' : 'sha512';
    integrity[entry] = algorithm + '-' + createHash(algorithm).update(entryCode).digest('base64');
    if (i % 3 === 0) integrity[chunk] = 'sha256-' + createHash('sha256').update(chunkCode).digest('base64');
  }
  writeFileSync(join(root, 'dist', 'legacy.bin'), 'stale\n');
  writeFileSync(join(root, 'release.json'), JSON.stringify({ modules, integrity }));
}

function scratchDir() {
  const candidates = [process.env.TMPDIR, tmpdir(), process.cwd(), join(process.cwd(), '.scratch')]
    .filter((value, index, all) => value && all.indexOf(value) === index);
  for (const base of candidates) {
    let dir = null;
    try { dir = mkdtempSync(join(base, 'searchshield-bench-')); } catch (error) { void error; }
    if (dir == null) continue;
    try {
      const probe = join(dir, 'probe');
      writeFileSync(probe, 'ok');
      rmSync(probe, { force: true });
      return dir;
    } catch (error) {
      void error;
      try { rmSync(dir, { recursive: true, force: true }); } catch (cleanup) { void cleanup; }
    }
  }
  throw new Error('no writable scratch directory');
}

function bench() {
  const configs = 3200;
  const moduleCount = 180;
  const prepared = Array.from({ length: configs }, (_, index) => makeConfig(index));
  const dir = scratchDir();
  const root = join(dir, 'release');
  primeRelease(root, moduleCount);
  const started = process.hrtime.bigint();
  let orphanCount = 0;
  try {
    for (const config of prepared) clean(config);
    const result = audit(root);
    orphanCount = result.orphans.length;
  } finally {
    try { rmSync(dir, { recursive: true, force: true }); } catch (error) { void error; }
  }
  const seconds = Number(process.hrtime.bigint() - started) / 1e9;
  return {
    configs, modules: moduleCount, orphans: orphanCount, seconds,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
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
