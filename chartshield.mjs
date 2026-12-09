import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const urlFields = ['drillUrl', 'callbackUrl', 'resourceUrl'];
const templateFields = ['legendTemplate', 'tooltipTemplate'];
const protoKeys = new Set(['__proto__', 'constructor', 'prototype']);
const namedEntities = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'",
};

/* ------------------------------------------------------------------ */
/* shared decoding helpers                                             */
/* ------------------------------------------------------------------ */

function decodeEntities(input) {
  return input.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z]+);?/g, (match, body) => {
    if (body[0] === '#') {
      const code = body[1] === 'x' || body[1] === 'X'
        ? parseInt(body.slice(2), 16)
        : parseInt(body.slice(1), 10);
      if (Number.isFinite(code) && code >= 0 && code <= 0x10FFFF) {
        try {
          return String.fromCodePoint(code);
        } catch {
          return match;
        }
      }
      return match;
    }
    const named = namedEntities[body.toLowerCase()];
    return named === undefined ? match : named;
  });
}

function decodePercent(input) {
  if (!input.includes('%')) return input;
  const bytes = [];
  for (let i = 0; i < input.length; i++) {
    const ch = input[i];
    if (ch === '%') {
      const hex = input.slice(i + 1, i + 3);
      if (!/^[0-9a-fA-F]{2}$/.test(hex)) throw Error('malformed percent encoding');
      bytes.push(parseInt(hex, 16));
      i += 2;
    } else {
      const code = ch.codePointAt(0);
      if (code > 0x7F) {
        for (const b of Buffer.from(ch, 'utf8')) bytes.push(b);
      } else {
        bytes.push(code);
      }
    }
  }
  return Buffer.from(bytes).toString('utf8');
}

function fullyDecode(value) {
  let current = value;
  for (let round = 0; round < 20; round++) {
    const afterEntities = decodeEntities(current);
    const afterPercent = decodePercent(afterEntities);
    if (afterPercent === current) return current;
    current = afterPercent;
  }
  return current;
}

/* ------------------------------------------------------------------ */
/* URL address policy                                                  */
/* ------------------------------------------------------------------ */

const reservedTlds = new Set([
  'localhost', 'local', 'internal', 'home', 'corp', 'lan',
  'test', 'example', 'invalid', 'onion', 'i2p',
]);

function isPublicIPv4(parts) {
  if (parts.length !== 4 || parts.some(octet => octet < 0 || octet > 255)) return false;
  const [a, b] = parts;
  if (a === 0 || a === 10 || a === 127 || a >= 224) return false;
  if (a === 100 && b >= 64 && b <= 127) return false;
  if (a === 169 && b === 254) return false;
  if (a === 172 && b >= 16 && b <= 31) return false;
  if (a === 192 && (b === 0 || b === 168 || b === 18 || b === 19)) return false;
  if (a === 198 && (b === 18 || b === 19 || b === 51 || b === 52)) return false;
  if (a === 203 && b === 0) return false;
  return true;
}

function parseIPv4Literal(text) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(text);
  if (!m) return null;
  if (m.slice(1).some(octet => octet.length > 1 && octet[0] === '0')) return [];
  return m.slice(1).map(Number);
}

function isPublicIPv6(text) {
  if (text.includes('%')) return false;
  let head = text;
  let embedded = null;
  const v4 = /([0-9]{1,3}\.){3}[0-9]{1,3}$/.exec(head);
  if (v4) {
    embedded = parseIPv4Literal(v4[0]);
    if (!embedded || embedded.length !== 4 || !isPublicIPv4(embedded)) return false;
    head = head.slice(0, v4.index);
    if (head.endsWith(':')) head = head.slice(0, -1);
  }
  const doubleColon = (head.match(/::/g) || []).length;
  if (doubleColon > 1) return false;
  let groups;
  if (doubleColon === 1) {
    const [leftRaw, rightRaw] = head.split('::');
    const left = leftRaw === '' ? [] : leftRaw.split(':');
    const right = rightRaw === '' ? [] : rightRaw.split(':');
    const fill = 8 - left.length - right.length - (embedded ? 2 : 0);
    if (fill < 0) return false;
    groups = left.concat(Array(fill).fill('0'), right);
  } else {
    groups = head.split(':');
  }
  const numeric = groups.map(group => /^[0-9a-fA-F]{1,4}$/.test(group) ? parseInt(group, 16) : null);
  if (numeric.some(value => value === null)) return false;
  if (embedded) numeric.push((embedded[0] << 8) | embedded[1], (embedded[2] << 8) | embedded[3]);
  if (numeric.length !== 8) return false;

  if (numeric[0] === 0 && numeric.slice(0, 7).every(v => v === 0) && (numeric[7] === 0 || numeric[7] === 1)) return false;
  if ((numeric[0] & 0xffc0) === 0xfe80) return false;
  if ((numeric[0] & 0xfe00) === 0xfc00) return false;
  if ((numeric[0] & 0xff00) === 0xff00) return false;
  if (numeric[0] === 0x2001 && numeric[1] === 0x0db8) return false;
  return true;
}

function hostAllowed(host) {
  if (host.startsWith('[')) {
    if (!host.endsWith(']')) return false;
    return isPublicIPv6(host.slice(1, -1));
  }
  const v4 = parseIPv4Literal(host);
  if (v4) {
    if (v4.length !== 4) return false;
    return isPublicIPv4(v4);
  }
  const trailingDot = host.endsWith('.');
  const trimmed = trailingDot ? host.slice(0, -1) : host;
  if (trimmed === '') return false;
  const labels = trimmed.split('.');
  if (labels.some(label => label === '' || !/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/i.test(label))) return false;
  if (labels.length === 1) return false;
  const tld = labels[labels.length - 1].toLowerCase();
  if (reservedTlds.has(tld)) return false;
  const apex = labels.slice(-2).map(label => label.toLowerCase()).join('.');
  if (apex === 'example.com' || apex === 'example.net' || apex === 'example.org') return false;
  return true;
}

function safeUrl(raw) {
  if (typeof raw !== 'string' || raw === '') return false;
  if (/[\u0000-\u001f\u007f]/.test(raw) || raw.includes('\\')) return false;
  let decoded;
  try {
    decoded = fullyDecode(raw);
  } catch {
    return false;
  }
  if (/[\u0000-\u001f\u007f]/.test(decoded) || decoded.includes('\\')) return false;

  let rest;
  if (/^https:\/\//i.test(decoded)) rest = decoded.slice(8);
  else if (decoded.startsWith('/')) {
    if (decoded.startsWith('//')) return false;
    rest = decoded;
  } else return false;

  const hashAt = rest.indexOf('#');
  if (hashAt !== -1) rest = rest.slice(0, hashAt);
  const queryAt = rest.indexOf('?');
  const pathPart = queryAt === -1 ? rest : rest.slice(0, queryAt);

  let authority = '';
  let pathname = '';
  if (decoded.startsWith('/')) {
    pathname = pathPart;
  } else {
    const slash = pathPart.indexOf('/');
    if (slash === -1) {
      authority = pathPart;
      pathname = '';
    } else {
      authority = pathPart.slice(0, slash);
      pathname = pathPart.slice(slash);
    }
    if (authority === '' || authority.includes('@')) return false;
    let host = authority;
    if (authority.startsWith('[')) {
      const close = authority.indexOf(']');
      if (close === -1) return false;
      host = authority.slice(0, close + 1);
      const tail = authority.slice(close + 1);
      if (tail.length) {
        if (!tail.startsWith(':')) return false;
        const port = tail.slice(1);
        if (!/^[0-9]{1,5}$/.test(port) || Number(port) === 0) return false;
      }
    } else if (authority.includes(':')) {
      const portAt = authority.lastIndexOf(':');
      const port = authority.slice(portAt + 1);
      host = authority.slice(0, portAt);
      if (!/^[0-9]{1,5}$/.test(port) || Number(port) === 0) return false;
    }
    if (!hostAllowed(host)) return false;
  }
  const segments = pathname.split('/');
  for (const segment of segments) {
    if (segment === '..') return false;
  }
  return true;
}

/* ------------------------------------------------------------------ */
/* HTML template sanitizer                                             */
/* ------------------------------------------------------------------ */

const allowedTags = new Set(['p', 'span', 'strong', 'em', 'b', 'i', 'br', 'ul', 'ol', 'li', 'a', 'code']);
const forbiddenTags = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'svg', 'math', 'template', 'form',
  'textarea', 'video', 'audio', 'canvas', 'applet', 'frame', 'frameset', 'portal',
  'noscript', 'noembed', 'noframes', 'xmp', 'plaintext',
]);
const rawTextTags = new Set(['script', 'style', 'textarea', 'xmp']);
const noSwallowTags = new Set(['embed', 'frame']);
const voidTags = new Set(['br']);

function parseTag(raw) {
  const selfClose = /\/\s*>$/.test(raw);
  const inner = selfClose ? raw.slice(1, -2).trim() : raw.slice(1, -1).trim();
  const nameMatch = /^[a-zA-Z][a-zA-Z0-9-]*/.exec(inner);
  if (!nameMatch) return null;
  const tagName = nameMatch[0].toLowerCase();
  const attrs = [];
  const seen = new Set();
  const body = inner.slice(nameMatch[0].length);
  const attrPattern = /^\s+([a-zA-Z_:][a-zA-Z0-9_.:-]*)(?:\s*=\s*("([^"]*)"|'([^']*)'|([^\s"'>]+)))?/;
  let rest = body;
  while (rest.length) {
    const match = attrPattern.exec(rest);
    if (!match) {
      rest = rest.slice(1);
      continue;
    }
    const attrName = match[1].toLowerCase();
    const attrValue = match[3] !== undefined ? match[3]
      : match[4] !== undefined ? match[4]
      : match[5] !== undefined ? match[5] : '';
    if (!seen.has(attrName)) {
      seen.add(attrName);
      attrs.push([attrName, attrValue]);
    }
    rest = rest.slice(match[0].length);
  }
  return { tagName, attrs, selfClose };
}

function escapeAttribute(value) {
  const decoded = decodeEntities(value);
  return decoded.replace(/&/g, '&amp;').replace(/"/g, '&quot;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function sanitizeTemplate(source) {
  let out = '';
  const stack = [];
  let i = 0;
  while (i < source.length) {
    const lt = source.indexOf('<', i);
    if (lt === -1) {
      out += source.slice(i).replace(/</g, '&lt;');
      break;
    }
    if (lt > i) out += source.slice(i, lt);
    const nextLt = source.indexOf('<', lt + 1);
    const gt = source.indexOf('>', lt + 1);
    if (gt === -1 || (nextLt !== -1 && nextLt < gt)) {
      out += '&lt;';
      i = lt + 1;
      continue;
    }
    const raw = source.slice(lt, gt + 1);
    const content = raw.slice(1, -1).trim();
    if (content.startsWith('!--')) {
      i = gt + 1;
      continue;
    }
    if (content.startsWith('!') || content.startsWith('?')) {
      i = gt + 1;
      continue;
    }
    if (content.startsWith('/')) {
      const closeName = content.slice(1).trim().toLowerCase().replace(/\/$/, '');
      if (allowedTags.has(closeName) && stack.includes(closeName)) {
        while (stack.length) {
          const top = stack.pop();
          out += `</${top}>`;
          if (top === closeName) break;
        }
      }
      i = gt + 1;
      continue;
    }
    const tag = parseTag(raw);
    if (!tag) {
      out += '&lt;';
      i = lt + 1;
      continue;
    }
    const { tagName, attrs, selfClose } = tag;

    if (tagName === 'plaintext') {
      i = source.length;
      break;
    }
    if (forbiddenTags.has(tagName)) {
      if (noSwallowTags.has(tagName) || selfClose) {
        i = gt + 1;
        continue;
      }
      if (rawTextTags.has(tagName)) {
        const closer = new RegExp(`</${tagName}\\s*>`, 'i');
        const found = closer.exec(source.slice(gt + 1));
        i = found ? gt + 1 + found.index + found[0].length : source.length;
      } else {
        let depth = 1;
        let scan = gt + 1;
        const openRe = new RegExp(`<${tagName}(?=[\\s>/])`, 'gi');
        const closeRe = new RegExp(`</${tagName}\\s*>`, 'gi');
        while (scan < source.length && depth > 0) {
          openRe.lastIndex = scan;
          closeRe.lastIndex = scan;
          const openMatch = openRe.exec(source);
          const closeMatch = closeRe.exec(source);
          if (!closeMatch) {
            scan = source.length;
            break;
          }
          if (openMatch && openMatch.index < closeMatch.index) {
            depth++;
            scan = openMatch.index + openMatch[0].length;
          } else {
            depth--;
            scan = closeMatch.index + closeMatch[0].length;
          }
        }
        i = scan;
      }
      continue;
    }

    if (allowedTags.has(tagName)) {
      const kept = [];
      for (const [attrName, attrValue] of attrs) {
        if (attrName === 'title') {
          kept.push(`title="${escapeAttribute(attrValue)}"`);
        } else if (attrName === 'href' && tagName === 'a') {
          if (safeUrl(attrValue)) kept.push(`href="${escapeAttribute(attrValue)}"`);
        }
      }
      const attrText = kept.length ? ' ' + kept.join(' ') : '';
      if (voidTags.has(tagName) || selfClose) {
        out += `<${tagName}${attrText}>`;
      } else {
        out += `<${tagName}${attrText}>`;
        stack.push(tagName);
      }
      i = gt + 1;
      continue;
    }
    i = gt + 1;
  }
  while (stack.length) out += `</${stack.pop()}>`;
  return out;
}

/* ------------------------------------------------------------------ */
/* watermark style policy                                              */
/* ------------------------------------------------------------------ */

const colorNames = new Set([
  'black', 'white', 'gray', 'grey', 'red', 'blue', 'green', 'navy', 'teal', 'transparent',
]);

function normalizeStyle(source) {
  let text = source;
  text = text.replace(/\/\*[\s\S]*?\*\//g, ' ');
  text = text.replace(/\\([0-9a-fA-F]{1,6})\s?/g, (match, hex) => {
    const code = parseInt(hex, 16);
    try {
      return String.fromCodePoint(code);
    } catch {
      return ' ';
    }
  });
  text = text.replace(/\\(.)/g, '$1');
  const kept = [];
  for (const declaration of text.split(';')) {
    if (!declaration.trim()) continue;
    const colon = declaration.indexOf(':');
    if (colon === -1) continue;
    const name = declaration.slice(0, colon).trim().toLowerCase();
    const value = declaration.slice(colon + 1).trim().toLowerCase();
    let valid = false;
    if (name === 'color') {
      valid = (colorNames.has(value))
        || /^#[0-9a-fA-F]{3}$/.test(value)
        || /^#[0-9a-fA-F]{6}$/.test(value);
    } else if (name === 'opacity') {
      valid = /^(?:0(?:\.\d+)?|1(?:\.0+)?)$/.test(value);
    } else if (name === 'font-size') {
      if (/^(\d+(?:\.\d+)?)px$/.test(value)) {
        const size = Number(value.slice(0, -2));
        valid = size > 0 && size <= 72;
      }
    } else if (name === 'font-weight') {
      valid = value === 'normal' || value === 'bold'
        || (/^[1-9]00$/.test(value) && Number(value) >= 100 && Number(value) <= 900);
    } else if (name === 'text-align') {
      valid = value === 'left' || value === 'center' || value === 'right';
    }
    if (valid) kept.push(`${name}:${value}`);
  }
  return kept.join(';');
}

/* ------------------------------------------------------------------ */
/* dashboard cleaning                                                  */
/* ------------------------------------------------------------------ */

export function cleanDashboard(config) {
  if (!config || typeof config !== 'object' || Array.isArray(config)) throw Error('Expected a dashboard object');
  const removed = { keys: 0, urls: 0, templates: 0, styles: 0 };

  function visit(value) {
    if (Array.isArray(value)) return value.map(visit);
    if (!value || typeof value !== 'object') return value;
    const pairs = [];
    for (const [key, old] of Object.entries(value)) {
      if (protoKeys.has(key)) {
        removed.keys++;
        continue;
      }
      if (urlFields.includes(key)) {
        if (typeof old === 'string' && safeUrl(old)) {
          pairs.push([key, old]);
        } else {
          removed.urls++;
        }
        continue;
      }
      if (typeof old === 'string' && templateFields.includes(key)) {
        const next = sanitizeTemplate(old);
        if (next !== old) removed.templates++;
        pairs.push([key, next]);
        continue;
      }
      if (typeof old === 'string' && key === 'watermarkStyle') {
        const next = normalizeStyle(old);
        if (next !== old) removed.styles++;
        pairs.push([key, next]);
        continue;
      }
      pairs.push([key, visit(old)]);
    }
    return Object.fromEntries(pairs);
  }
  return { ok: true, dashboard: visit(config), removed };
}

/* ------------------------------------------------------------------ */
/* build audit                                                         */
/* ------------------------------------------------------------------ */

function isRegularFile(root, rel) {
  try {
    return fs.statSync(path.join(root, rel)).isFile();
  } catch {
    return false;
  }
}

function validRecordPath(rel) {
  if (typeof rel !== 'string' || rel === '') return false;
  if (rel.includes('\\')) return false;
  const segments = rel.split('/');
  if (segments.some(segment => segment === '' || segment === '.' || segment === '..')) return false;
  return true;
}

function collectFiles(root, subdir) {
  const base = path.join(root, subdir);
  const found = [];
  const walk = (dir, prefix) => {
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      if (entry.isSymbolicLink()) continue;
      const rel = prefix === '' ? entry.name : `${prefix}/${entry.name}`;
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(full, rel);
      } else if (entry.isFile()) {
        found.push(rel);
      }
    }
  };
  walk(base, subdir);
  return found;
}

const sriSpec = {
  256: 43,
  384: 64,
  512: 86,
};

function evaluateSri(root, rel, sri, requireStrong) {
  const failures = [];
  const m = /^(sha256|sha384|sha512)-(.+)$/.exec(typeof sri === 'string' ? sri : '');
  const strong = m && (m[1] === 'sha384' || m[1] === 'sha512')
    && /^[A-Za-z0-9+/]+={0,2}$/.test(m[2]) && m[2].length === sriSpec[m[1] === 'sha256' ? 256 : m[1] === 'sha384' ? 384 : 512];
  if (requireStrong && !strong) failures.push('weak_or_missing_sri');
  if (m && isRegularFile(root, rel)) {
    const bits = m[1] === 'sha256' ? 256 : m[1] === 'sha384' ? 384 : 512;
    const expectedLength = sriSpec[bits];
    if (/^[A-Za-z0-9+/]+={0,2}$/.test(m[2]) && m[2].length === expectedLength) {
      const digest = crypto.createHash(m[1]).update(fs.readFileSync(path.join(root, rel))).digest('base64');
      if (digest !== m[2]) failures.push('mismatch');
    }
  }
  return failures;
}

function findCycles(graph) {
  const cycles = new Set();
  const nodes = Object.keys(graph).sort();
  for (const start of nodes) {
    const stack = [];
    const onStack = new Set();
    const dfs = (node) => {
      stack.push(node);
      onStack.add(node);
      for (const neighbor of graph[node]) {
        if (neighbor === start) {
          const sequence = stack.concat(start);
          const rotated = rotateCycle(sequence);
          cycles.add(rotated.join('>'));
        } else if (!onStack.has(neighbor) && graph[neighbor] && neighbor > start) {
          dfs(neighbor);
        }
      }
      stack.pop();
      onStack.delete(node);
    };
    dfs(start);
  }
  return Array.from(cycles).map(encoded => encoded.split('>'));
}

function rotateCycle(sequence) {
  const ring = sequence.slice(0, -1);
  let smallest = 0;
  for (let i = 1; i < ring.length; i++) {
    if (ring[i] < ring[smallest]) smallest = i;
  }
  const rotated = ring.slice(smallest).concat(ring.slice(0, smallest));
  return rotated.concat(rotated[0]);
}

function findCredentials(root, candidates) {
  const marker = /(?<![A-Za-z0-9_])chart_demo_[0-9A-F]{16}(?![A-Za-z0-9_])/g;
  const results = [];
  for (const rel of candidates) {
    if (!rel.endsWith('.js') && !rel.endsWith('.mjs') && !rel.endsWith('.cjs')) continue;
    if (!isRegularFile(root, rel)) continue;
    const text = fs.readFileSync(path.join(root, rel), 'utf8');
    marker.lastIndex = 0;
    let match;
    while ((match = marker.exec(text))) {
      const before = text.slice(0, match.index);
      const line = before.split('\n').length;
      const lineStart = before.lastIndexOf('\n') + 1;
      const column = text.slice(lineStart, match.index).length + 1;
      const sourcePosition = resolveSourcePosition(root, rel, line, column, text);
      results.push({
        generated_file: rel,
        generated_line: line,
        generated_column: column,
        source: sourcePosition.source,
        source_line: sourcePosition.line,
        source_column: sourcePosition.column,
      });
    }
  }
  return dedupeRecords(results);
}

function extractSourceMappingURL(text) {
  const lines = text.split('\n');
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i];
    let match = /^\s*\/\/[#@]\s*sourceMappingURL=(.*?)\s*$/.exec(line);
    if (match) return match[1].trim();
    match = /^\s*\/\*[#@]\s*sourceMappingURL=(.*?)\s*\/\s*\*\/\s*$/.exec(line);
    if (match) return match[1].trim();
  }
  return null;
}

const mapCache = new Map();

function loadMap(root, generatedRel, reference) {
  const cacheKey = `${generatedRel}\u0000${reference}`;
  if (mapCache.has(cacheKey)) return mapCache.get(cacheKey);
  let map = null;
  try {
    let jsonText;
    if (/^data:/i.test(reference)) {
      const comma = reference.indexOf(',');
      const meta = reference.slice(0, comma).toLowerCase();
      const payload = reference.slice(comma + 1);
      if (meta.includes(';base64')) {
        jsonText = Buffer.from(payload, 'base64').toString('utf8');
      } else {
        jsonText = decodeURIComponent(payload);
      }
    } else {
      const cleanRef = reference.split('#')[0].split('?')[0];
      const generatedDir = generatedRel.includes('/') ? generatedRel.slice(0, generatedRel.lastIndexOf('/')) : '';
      const mapRel = normalizePosix(generatedDir === '' ? cleanRef : `${generatedDir}/${cleanRef}`);
      jsonText = fs.readFileSync(path.join(root, mapRel), 'utf8');
    }
    map = JSON.parse(jsonText);
  } catch {
    map = null;
  }
  mapCache.set(cacheKey, map);
  return map;
}

function resolveSourcePosition(root, generatedRel, line, column, text) {
  const missing = { source: null, line: null, column: null };
  const reference = extractSourceMappingURL(text);
  if (!reference) return missing;
  const map = loadMap(root, generatedRel, reference);
  if (!map || typeof map !== 'object') return missing;
  const resolved = lookupMap(root, generatedRel, map, line - 1, column - 1);
  if (!resolved) return missing;
  return {
    source: resolved.source,
    line: resolved.line === null ? null : resolved.line + 1,
    column: resolved.column === null ? null : resolved.column + 1,
  };
}

function lookupMap(root, generatedRel, map, line, column) {
  if (Array.isArray(map.sections)) {
    let chosen = null;
    for (const section of map.sections) {
      const offset = section && section.offset;
      if (!offset || typeof offset.line !== 'number' || typeof offset.column !== 'number') continue;
      if (offset.line < line || (offset.line === line && offset.column <= column)) {
        if (!chosen || offset.line > chosen.offset.line
          || (offset.line === chosen.offset.line && offset.column > chosen.offset.column)) {
          chosen = section;
        }
      }
    }
    if (!chosen) return null;
    const localLine = line - chosen.offset.line;
    const localColumn = column - (line === chosen.offset.line ? chosen.offset.column : 0);
    if (chosen.map) {
      return lookupMap(root, generatedRel, chosen.map, localLine, localColumn);
    }
    if (chosen.url) {
      const sub = loadMap(root, generatedRel, chosen.url);
      if (sub) return lookupMap(root, generatedRel, sub, localLine, localColumn);
    }
    return null;
  }
  const mappings = parseMappings(map.mappings);
  if (!mappings) return null;
  const lineMappings = mappings[line];
  let segment = null;
  if (lineMappings) {
    for (const candidate of lineMappings) {
      if (candidate[0] <= column) segment = candidate;
      else break;
    }
  }
  if (!segment) {
    for (let l = line - 1; l >= 0 && !segment; l--) {
      const row = mappings[l];
      if (!row) continue;
      for (let k = row.length - 1; k >= 0; k--) {
        if (row[k].length >= 4) {
          segment = row[k];
          break;
        }
      }
    }
  }
  if (!segment || segment.length < 4) return null;
  const sourceIndex = segment[1];
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const sourceName = sources[sourceIndex];
  if (typeof sourceName !== 'string') return null;
  const sourceRoot = typeof map.sourceRoot === 'string' ? map.sourceRoot : '';
  return {
    source: joinSourcePath(sourceRoot, sourceName),
    line: segment[2],
    column: segment[3],
  };
}

const b64Chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function decodeVLQ(segment) {
  const values = [];
  let accumulator = 0;
  let shift = 0;
  for (const ch of segment) {
    const digit = b64Chars.indexOf(ch);
    if (digit === -1) throw Error('bad vlq');
    const continuation = digit & 32;
    accumulator += (digit & 31) << shift;
    if (continuation) {
      shift += 5;
    } else {
      const negative = accumulator & 1;
      const magnitude = accumulator >> 1;
      values.push(negative ? -magnitude : magnitude);
      accumulator = 0;
      shift = 0;
    }
  }
  if (shift !== 0) throw Error('dangling vlq');
  return values;
}

function parseMappings(mappings) {
  if (typeof mappings !== 'string') return null;
  try {
    const lines = mappings.split(';');
    const result = [];
    let genColumn = 0;
    let sourceIndex = 0;
    let sourceLine = 0;
    let sourceColumn = 0;
    let nameIndex = 0;
    for (const line of lines) {
      const segments = [];
      if (line !== '') {
        genColumn = 0;
        for (const piece of line.split(',')) {
          if (piece === '') throw Error('empty segment');
          const values = decodeVLQ(piece);
          genColumn += values[0];
          const segment = [genColumn];
          if (values.length >= 4) {
            sourceIndex += values[1];
            sourceLine += values[2];
            sourceColumn += values[3];
            segment.push(sourceIndex, sourceLine, sourceColumn);
            if (values.length >= 5) {
              nameIndex += values[4];
              segment.push(nameIndex);
            }
          }
          segments.push(segment);
        }
      }
      result.push(segments);
    }
    return result;
  } catch {
    return null;
  }
}

function joinSourcePath(sourceRoot, sourceName) {
  if (/^[a-z]+:\/\//i.test(sourceName) || sourceName.startsWith('/')) return sourceName;
  const combined = sourceRoot === '' ? sourceName : `${sourceRoot.replace(/\/$/, '')}/${sourceName}`;
  return normalizePosix(combined);
}

function normalizePosix(rel) {
  const stack = [];
  for (const segment of rel.split('/')) {
    if (segment === '' || segment === '.') continue;
    if (segment === '..') stack.pop();
    else stack.push(segment);
  }
  return stack.join('/');
}

function dedupeRecords(records) {
  const seen = new Set();
  const output = [];
  for (const record of records) {
    const key = JSON.stringify(record);
    if (!seen.has(key)) {
      seen.add(key);
      output.push(record);
    }
  }
  return output;
}

function sortRecords(records, fields) {
  return records.sort((a, b) => {
    for (const field of fields) {
      const av = a[field];
      const bv = b[field];
      if (av === bv) continue;
      if (av === null) return -1;
      if (bv === null) return 1;
      return av < bv ? -1 : 1;
    }
    return 0;
  });
}

export function auditBuild(root) {
  mapCache.clear();
  const manifestPath = path.join(root, 'chart-package.json');
  let manifest;
  try {
    manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  } catch (error) {
    throw Error('Invalid chart-package.json manifest');
  }
  if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest)
    || !manifest.plugins || typeof manifest.plugins !== 'object' || Array.isArray(manifest.plugins)) {
    throw Error('Invalid manifest: plugins must be an object');
  }

  const broken_refs = [];
  const sri_failures = [];
  const declared = new Set();
  const graph = {};

  const checkFileRecord = (owner, record) => {
    if (!record || typeof record !== 'object' || Array.isArray(record)) {
      broken_refs.push({ owner, ref: '', reason: 'missing_file' });
      return;
    }
    const rel = record.file;
    if (!validRecordPath(rel) || !isRegularFile(root, rel)) {
      broken_refs.push({ owner, ref: typeof rel === 'string' ? rel : '', reason: 'missing_file' });
      return;
    }
    declared.add(rel);
    return rel;
  };

  for (const [id, plugin] of Object.entries(manifest.plugins)) {
    if (!plugin || typeof plugin !== 'object' || Array.isArray(plugin)) {
      throw Error(`Invalid plugin record: ${id}`);
    }
    graph[id] = [];
    const entryRel = checkFileRecord(`${id}:entry`, plugin.entry);
    if (entryRel) {
      for (const reason of evaluateSri(root, entryRel, plugin.entry.sri, true)) {
        sri_failures.push({ owner: `${id}:entry`, file: entryRel, reason });
      }
    }
    if (plugin.chunks !== undefined) {
      if (!Array.isArray(plugin.chunks)) throw Error(`Invalid chunks for plugin: ${id}`);
      plugin.chunks.forEach((chunk) => {
        const owner = `${id}:chunk`;
        const rel = checkFileRecord(owner, chunk);
        if (rel && chunk && typeof chunk === 'object' && 'sri' in chunk) {
          for (const reason of evaluateSri(root, rel, chunk.sri, false)) {
            sri_failures.push({ owner, file: rel, reason });
          }
        }
      });
    }
    if (plugin.requires !== undefined) {
      if (!Array.isArray(plugin.requires) || plugin.requires.some(name => typeof name !== 'string')) {
        throw Error(`Invalid requires for plugin: ${id}`);
      }
      for (const dependency of plugin.requires) {
        graph[id].push(dependency);
        if (!Object.prototype.hasOwnProperty.call(manifest.plugins, dependency)) {
          broken_refs.push({ owner: id, ref: dependency, reason: 'missing_plugin' });
        }
      }
    }
  }

  if (manifest.assets !== undefined) {
    if (!Array.isArray(manifest.assets)) throw Error('Invalid manifest: assets must be an array');
    for (const asset of manifest.assets) {
      checkFileRecord('asset', asset);
    }
  }

  const discovered = ['assets', 'plugins', 'chunks'].flatMap(subdir => collectFiles(root, subdir));
  const orphan_assets = discovered
    .filter(rel => !rel.endsWith('.map') && !declared.has(rel))
    .sort();

  const dependency_cycles = findCycles(graph);

  const candidateFiles = new Set(discovered);
  for (const rel of declared) candidateFiles.add(rel);
  const credential_locations = findCredentials(root, Array.from(candidateFiles));

  return {
    ok: true,
    orphan_assets,
    broken_refs: sortRecords(dedupeRecords(broken_refs), ['owner', 'ref', 'reason']),
    sri_failures: sortRecords(dedupeRecords(sri_failures), ['owner', 'file', 'reason']),
    dependency_cycles,
    credential_locations: sortRecords(credential_locations, [
      'generated_file', 'generated_line', 'generated_column',
      'source', 'source_line', 'source_column',
    ]),
  };
}

/* ------------------------------------------------------------------ */
/* command line                                                        */
/* ------------------------------------------------------------------ */

function main([mode, first, second, ...extra]) {
  const config = () => cleanDashboard(JSON.parse(fs.readFileSync(first, 'utf8')));
  if (extra.length || !first) throw Error('Expected a command and input path');
  if (mode === 'clean' && second === undefined) return config();
  if (mode === 'audit' && second === undefined) return auditBuild(first);
  if (mode === 'inspect' && second !== undefined) return { configuration: config(), build: auditBuild(second) };
  throw Error('Usage: chartshield.mjs clean|audit|inspect INPUT [BUILD]');
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
