import { readFileSync, readdirSync } from 'node:fs';
import { join, isAbsolute } from 'node:path';
import { createHash } from 'node:crypto';

const [mode, configPath, exportDir] = process.argv.slice(2);
const manifestName = 'repo-portal-manifest.json';
const readJson = file => JSON.parse(readFileSync(file, 'utf8'));

/* ------------------------------------------------------------------ */
/* 通用工具                                                            */
/* ------------------------------------------------------------------ */

const CONTROL_RE = new RegExp('[\\u0000-\\u001F\\u007F]');
const hasControl = s => CONTROL_RE.test(s);

function safeDecode(s) {
  try {
    return decodeURIComponent(s);
  } catch {
    return null;
  }
}

function decodeLayered(input) {
  let current = input;
  for (let i = 0; i < 8; i++) {
    if (!current.includes('%')) break;
    const next = safeDecode(current);
    if (next === null) return null;
    current = next;
  }
  return current;
}

function decodedHasEscape(decoded) {
  if (hasControl(decoded) || decoded.includes('\\')) return true;
  const tail = decoded.split('?')[0].split('#')[0];
  return tail.split('/').some(segment => segment.includes('..'));
}

/* ------------------------------------------------------------------ */
/* IP / 主机边界                                                       */
/* ------------------------------------------------------------------ */

function looksIPv4Literal(host) {
  return /^(?:\d+|0x[a-fA-F0-9]+)(?:\.(?:\d+|0x[a-fA-F0-9]+))*$/.test(host);
}

function parseCanonicalIPv4(host) {
  const parts = host.split('.');
  if (parts.length !== 4) return null;
  const octets = [];
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    if (part.length > 1 && part[0] === '0') return null;
    const n = Number(part);
    if (n > 255) return null;
    octets.push(n);
  }
  return octets;
}

function isPublicIPv4(octets) {
  const [a, b] = octets;
  if (a === 0) return false;
  if (a === 10) return false;
  if (a === 127) return false;
  if (a === 169 && b === 254) return false;
  if (a === 172 && b >= 16 && b <= 31) return false;
  if (a === 192 && b === 168) return false;
  if (a === 100 && b >= 64 && b <= 127) return false;
  if (a === 192 && b === 0 && octets[2] === 0) return false;
  if (a === 198 && (b === 18 || b === 19)) return false;
  if (a === 198 && b === 51 && octets[2] === 100) return false;
  if (a === 203 && b === 0 && octets[2] === 113) return false;
  if (a >= 224) return false;
  return true;
}

function parseBracketedIPv6(host) {
  const inner = host.slice(1, -1);
  if (!/^[0-9a-fA-F:]+$/.test(inner)) return null;
  if (inner.includes('::')) {
    const at = inner.indexOf('::');
    const head = inner.slice(0, at);
    const tail = inner.slice(at + 2);
    const hp = head ? head.split(':') : [];
    const tp = tail ? tail.split(':') : [];
    const fill = 8 - hp.length - tp.length;
    if (fill < 0) return null;
    const groups = [...hp, ...Array(fill).fill('0'), ...tp];
    if (groups.length !== 8) return null;
    return groups.map(g => parseInt(g || '0', 16));
  }
  const groups = inner.split(':');
  if (groups.length !== 8) return null;
  return groups.map(g => parseInt(g, 16));
}

function isPublicIPv6(groups) {
  if (!groups || groups.some(g => Number.isNaN(g) || g < 0 || g > 0xffff)) return false;
  const [a, b, c] = groups;
  if (a === 0 && b === 0 && c === 0 && groups[3] === 0) {
    if (groups[4] === 0 && groups[5] === 0 && groups[6] === 0 && groups[7] === 0) return false;
    if (groups[4] === 0 && groups[5] === 0 && groups[6] === 0 && groups[7] === 1) return false;
    if (groups[4] === 0 && groups[5] === 0 && groups[6] === 0xffff) return false;
  }
  if ((a & 0xff00) === 0xff00) return false;
  if ((a & 0xffc0) === 0xfe80) return false;
  if ((a & 0xfe00) === 0xfc00) return false;
  if (a === 0x2001 && (b === 0xdb8 || (b === 0 && c === 0))) return false;
  return true;
}

const INTERNAL_SUFFIXES = [
  '.localhost', '.local', '.internal', '.intranet', '.lan', '.home',
  '.corp', '.test', '.example', '.invalid', '.ts.net', '.localdomain',
];

function isPublicHost(rawHost) {
  let host = rawHost;
  if (host.endsWith('.')) host = host.slice(0, -1);
  if (host.includes('@')) return false;
  if (host.startsWith('[') && host.endsWith(']')) {
    return isPublicIPv6(parseBracketedIPv6(host));
  }
  if (looksIPv4Literal(host)) {
    const octets = parseCanonicalIPv4(host);
    return octets !== null && isPublicIPv4(octets);
  }
  const lower = host.toLowerCase();
  if (lower === 'localhost') return false;
  if (INTERNAL_SUFFIXES.some(suffix => lower.endsWith(suffix))) return false;
  return true;
}

/* ------------------------------------------------------------------ */
/* URL 准入                                                            */
/* ------------------------------------------------------------------ */

function pathPart(raw) {
  const q = raw.indexOf('?');
  const h = raw.indexOf('#');
  let end = raw.length;
  if (q !== -1) end = Math.min(end, q);
  if (h !== -1) end = Math.min(end, h);
  return raw.slice(0, end);
}

function isSafeSitePath(value) {
  if (typeof value !== 'string') return false;
  if (value !== value.trim()) return false;
  if (hasControl(value) || value.includes('\\')) return false;
  if (!value.startsWith('/') || value.startsWith('//')) return false;
  const decoded = decodeLayered(pathPart(value));
  if (decoded === null || decodedHasEscape(decoded)) return false;
  return true;
}

function isSafeAbsoluteHttps(value) {
  if (typeof value !== 'string') return false;
  if (value !== value.trim()) return false;
  if (hasControl(value) || value.includes('\\')) return false;
  let url;
  try {
    url = new URL(value);
  } catch {
    return false;
  }
  if (url.protocol !== 'https:') return false;
  if (url.username !== '' || url.password !== '') return false;
  if (url.port !== '') return false;
  const rawHost = url.hostname;
  if (!rawHost || rawHost.includes('%')) return false;
  if (!isPublicHost(rawHost)) return false;
  const origin = url.origin;
  const rawPath = value.slice(origin.length);
  const decoded = decodeLayered(pathPart(rawPath));
  if (decoded === null || decodedHasEscape(decoded)) return false;
  return true;
}

const URL_RULES = {
  harvestUrl: v => isSafeAbsoluteHttps(v),
  landingUrl: v => isSafeAbsoluteHttps(v) || isSafeSitePath(v),
  downloadUrl: v => isSafeAbsoluteHttps(v) || isSafeSitePath(v),
};

/* ------------------------------------------------------------------ */
/* 许可证 / 校验算法 / 原型污染 / 镜像头                                */
/* ------------------------------------------------------------------ */

const ALLOWED_LICENSES = new Set(['MIT', 'APACHE-2.0', 'CC-BY-4.0', 'CC0-1.0', 'BSD-3-CLAUSE']);
const ALLOWED_CHECKSUM = new Set(['sha256', 'sha384', 'sha512', 'blake2b']);
const PROTO_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

function purgeProtoKeys(node, removed) {
  if (Array.isArray(node)) {
    for (const item of node) purgeProtoKeys(item, removed);
    return;
  }
  if (node && typeof node === 'object') {
    for (const key of Object.keys(node)) {
      if (PROTO_KEYS.has(key)) {
        delete node[key];
        removed.keys++;
      } else {
        purgeProtoKeys(node[key], removed);
      }
    }
  }
}

function sanitizeMirrorHeaders(headers, removed) {
  if (!headers || typeof headers !== 'object' || Array.isArray(headers)) return {};
  const seen = new Set();
  const out = {};
  for (const [name, value] of Object.entries(headers)) {
    if (typeof value !== 'string' ||
        !/^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/.test(name) ||
        /[\r\n\0]/.test(name) || /[\r\n\0]/.test(value)) {
      removed.headers++;
      continue;
    }
    const lower = name.toLowerCase();
    if (seen.has(lower)) {
      removed.headers++;
      continue;
    }
    seen.add(lower);
    out[name] = value;
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* HTML / CSS 净化                                                     */
/* ------------------------------------------------------------------ */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”', laquo: '«', raquo: '»',
  times: '×', divide: '÷', deg: '°', micro: 'µ', sect: '§', para: '¶',
  middot: '·', bull: '•', dagger: '†', Dagger: '‡', euro: '€', pound: '£',
  cent: '¢', yen: '¥', alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ',
  epsilon: 'ε', pi: 'π', sigma: 'σ', tau: 'τ', phi: 'φ', omega: 'ω',
};

function decodeEntities(input) {
  return input.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]+);?/g, (match, body) => {
    if (body[0] === '#') {
      let code;
      if (body[1] === 'x' || body[1] === 'X') code = parseInt(body.slice(2), 16);
      else code = parseInt(body.slice(1), 10);
      if (Number.isInteger(code) && code >= 0 && code <= 0x10ffff) {
        try { return String.fromCodePoint(code); } catch { return match; }
      }
      return match;
    }
    const lower = body.toLowerCase();
    if (Object.hasOwn(NAMED_ENTITIES, lower)) return NAMED_ENTITIES[lower];
    if (Object.hasOwn(NAMED_ENTITIES, body)) return NAMED_ENTITIES[body];
    return match;
  });
}

function escapeText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeAttr(s) {
  return escapeText(s).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

const HTML_VOID = new Set(['br', 'hr', 'img', 'wbr']);
const HTML_ACTIVE = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'input',
  'button', 'link', 'meta', 'base', 'title', 'svg', 'math', 'canvas',
  'audio', 'video', 'source', 'track', 'noscript', 'template', 'slot',
]);
const HTML_ALLOWED = new Set([
  'p', 'br', 'hr', 'span', 'div', 'section', 'article', 'header', 'footer',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'blockquote', 'pre', 'code', 'em', 'strong', 'b', 'i', 'u', 's', 'sub',
  'sup', 'small', 'abbr', 'cite', 'q', 'mark', 'figure', 'figcaption',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption', 'colgroup',
  'col', 'a', 'img', 'picture', 'details', 'summary', 'wbr',
]);
const GLOBAL_HTML_ATTRS = new Set(['class', 'title', 'lang', 'dir']);
const ANCHOR_ATTRS = new Set(['class', 'title', 'lang', 'dir', 'href']);
const IMG_ATTRS = new Set(['class', 'title', 'lang', 'dir', 'alt', 'src']);

function isSafeEmbeddedUrl(raw) {
  const value = decodeEntities(String(raw)).trim();
  if (!value || hasControl(value) || value.includes('\\')) return false;
  if (value.startsWith('#')) return true;
  if (isSafeSitePath(value)) return true;
  if (value.startsWith('//')) return false;
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(value)) {
    return isSafeAbsoluteHttps(value);
  }
  if (value.includes('..')) return false;
  return true;
}

function parseAttrs(text) {
  const attrs = [];
  const re = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
  let m;
  while ((m = re.exec(text)) !== null) {
    attrs.push([m[1].toLowerCase(), m[2] ?? m[3] ?? m[4] ?? '']);
  }
  return attrs;
}

function sanitizeHtml(input) {
  if (typeof input !== 'string') return '';
  const text = decodeEntities(input).replace(/\u0000/g, '');
  let out = '';
  const stack = [];
  let activeDepth = 0;
  let i = 0;
  const n = text.length;
  while (i < n) {
    const lt = text.indexOf('<', i);
    if (lt === -1) {
      out += escapeText(text.slice(i));
      break;
    }
    if (lt > i) out += escapeText(text.slice(i, lt));
    const gt = text.indexOf('>', lt + 1);
    if (gt === -1) {
      out += escapeText(text.slice(lt));
      break;
    }
    const rawTag = text.slice(lt + 1, gt);
    i = gt + 1;
    if (rawTag.startsWith('!')) continue;
    if (rawTag.startsWith('?')) continue;
    const isClose = rawTag.startsWith('/');
    const body = isClose ? rawTag.slice(1) : rawTag;
    const nameMatch = /^([a-zA-Z][-a-zA-Z0-9:_]*)/.exec(body.trim());
    if (!nameMatch) continue;
    const tag = nameMatch[1].toLowerCase();
    const selfClose = body.trim().endsWith('/');
    if (isClose) {
      if (HTML_ACTIVE.has(tag) && activeDepth > 0) {
        activeDepth--;
        continue;
      }
      if (activeDepth > 0) continue;
      const idx = stack.lastIndexOf(tag);
      if (idx !== -1) {
        for (let k = stack.length - 1; k >= idx; k--) {
          out += `</${stack[k]}>`;
          stack.pop();
        }
      }
      continue;
    }
    if (HTML_ACTIVE.has(tag)) {
      if (!HTML_VOID.has(tag)) activeDepth++;
      continue;
    }
    if (activeDepth > 0) continue;
    if (!HTML_ALLOWED.has(tag)) continue;
    const attrs = parseAttrs(body.slice(nameMatch[0].length));
    const allowed = tag === 'a' ? ANCHOR_ATTRS : tag === 'img' ? IMG_ATTRS : GLOBAL_HTML_ATTRS;
    const kept = [];
    for (const [attr, val] of attrs) {
      if (!allowed.has(attr)) continue;
      if (attr === 'href' || attr === 'src') {
        if (!isSafeEmbeddedUrl(val)) continue;
      }
      kept.push(`${attr}="${escapeAttr(val)}"`);
    }
    out += `<${tag}${kept.length ? ' ' + kept.join(' ') : ''}>`;
    if (!HTML_VOID.has(tag) && !selfClose) stack.push(tag);
  }
  for (let k = stack.length - 1; k >= 0; k--) out += `</${stack[k]}>`;
  return out;
}

const CSS_PROP_ALLOWLIST = new Set([
  'font', 'font-family', 'font-size', 'font-style', 'font-weight', 'font-variant',
  'line-height', 'letter-spacing', 'word-spacing', 'text-align', 'text-decoration',
  'text-transform', 'text-indent', 'white-space', 'vertical-align', 'color',
  'background-color', 'background', 'width', 'height', 'min-width', 'min-height',
  'max-width', 'max-height', 'margin', 'margin-top', 'margin-right', 'margin-bottom',
  'margin-left', 'padding', 'padding-top', 'padding-right', 'padding-bottom',
  'padding-left', 'border', 'border-width', 'border-style', 'border-color',
  'border-radius', 'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-collapse', 'border-spacing', 'box-sizing', 'display', 'overflow',
  'object-fit', 'opacity', 'font-size-adjust',
]);
const CSS_FUNCS = new Set(['rgb', 'rgba', 'hsl', 'hsla', 'calc', 'min', 'max', 'clamp', 'var']);
const CSS_BARE_VALUE = new RegExp('^[-a-zA-Z0-9#.,%_ ()+/\'\"\\u00A0-\\uFFFF]+$');

function safeCssValue(value) {
  if (/[\\{};@<>]|\/\*|\*\//.test(value)) return false;
  const funcRe = /([a-zA-Z-]+)\s*\(/g;
  let m;
  while ((m = funcRe.exec(value)) !== null) {
    if (!CSS_FUNCS.has(m[1].toLowerCase())) return false;
  }
  if (!CSS_BARE_VALUE.test(value)) return false;
  return true;
}

function sanitizeCss(input) {
  if (typeof input !== 'string') return '';
  let css = decodeEntities(input).replace(/\u0000/g, '');
  css = css.replace(/\/\*[\s\S]*?\*\//g, '');
  const kept = [];
  for (const part of css.split('}').join(';').split(';')) {
    const decl = part.trim();
    if (!decl || !decl.includes(':')) continue;
    const at = decl.indexOf(':');
    const prop = decl.slice(0, at).trim().toLowerCase();
    const value = decl.slice(at + 1).trim();
    if (!CSS_PROP_ALLOWLIST.has(prop)) continue;
    if (!safeCssValue(value)) continue;
    kept.push(`${prop}: ${value}`);
  }
  return kept.join('; ');
}

/* ------------------------------------------------------------------ */
/* DOI 归一化与引用图                                                   */
/* ------------------------------------------------------------------ */

function normalizeDoi(raw) {
  if (typeof raw !== 'string') return '';
  let doi = raw.trim();
  if (!doi) return '';
  doi = doi.replace(/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//, '');
  doi = doi.replace(/^(?:dx\.)?doi\.org\//i, '');
  doi = doi.replace(/^doi:/i, '');
  return doi.trim().toLowerCase();
}

function canonicalLoop(nodes) {
  const k = nodes.length;
  let best = 0;
  for (let i = 1; i < k; i++) {
    if (nodes[i] < nodes[best]) best = i;
  }
  const rotated = [];
  for (let i = 0; i < k; i++) rotated.push(nodes[(best + i) % k]);
  rotated.push(rotated[0]);
  return rotated;
}

function findCycles(adj) {
  const nodes = [...adj.keys()].sort();
  const cycles = [];
  const seen = new Set();
  function dfs(start, current, path, onPath) {
    for (const next of adj.get(current) || []) {
      if (next < start) continue;
      if (next === start) {
        const loop = canonicalLoop(path);
        const key = loop.join('>');
        if (!seen.has(key)) {
          seen.add(key);
          cycles.push(loop);
        }
      } else if (!onPath.has(next)) {
        onPath.add(next);
        path.push(next);
        dfs(start, next, path, onPath);
        path.pop();
        onPath.delete(next);
      }
    }
  }
  for (const start of nodes) {
    const onPath = new Set([start]);
    dfs(start, start, [start], onPath);
  }
  cycles.sort((a, b) => {
    const ka = a.join('>');
    const kb = b.join('>');
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });
  return cycles;
}

function buildCitationReports(datasets) {
  const groups = new Map();
  for (const row of datasets) {
    const consortium = row.consortium == null ? '' : String(row.consortium);
    if (!groups.has(consortium)) groups.set(consortium, []);
    groups.get(consortium).push(row);
  }
  const duplicate_dois = [];
  const citation_cycles = [];
  const consortiumNames = [...groups.keys()].sort();
  for (const consortium of consortiumNames) {
    const rows = groups.get(consortium);
    const byKey = new Map();
    const byDoi = new Map();
    for (const row of rows) {
      if (row.recordKey != null) byKey.set(String(row.recordKey), row);
      const doi = normalizeDoi(row.doi);
      if (doi) {
        if (!byDoi.has(doi)) byDoi.set(doi, []);
        byDoi.get(doi).push(row);
      }
    }
    for (const [doi, holders] of [...byDoi.entries()].sort((a, b) => (a[0] < b[0] ? -1 : 1))) {
      if (holders.length > 1) {
        duplicate_dois.push({
          consortium,
          doi,
          records: holders.map(r => (r.recordKey == null ? '' : String(r.recordKey))).sort(),
        });
      }
    }
    const adj = new Map();
    const nodeOf = row => (row.recordKey == null ? '' : String(row.recordKey));
    for (const row of rows) {
      const source = nodeOf(row);
      if (!source) continue;
      if (!adj.has(source)) adj.set(source, new Set());
      const cites = Array.isArray(row.cites) ? row.cites : [];
      for (const ref of cites) {
        if (ref == null) continue;
        const refStr = String(ref);
        let target = null;
        if (byKey.has(refStr)) target = nodeOf(byKey.get(refStr));
        if (!target) {
          const doi = normalizeDoi(refStr);
          const holders = doi ? byDoi.get(doi) : null;
          if (holders && holders.length === 1) target = nodeOf(holders[0]);
        }
        if (target) adj.get(source).add(target);
      }
    }
    for (const loop of findCycles(adj)) {
      citation_cycles.push({ consortium, loop });
    }
  }
  duplicate_dois.sort((a, b) => {
    if (a.consortium !== b.consortium) return a.consortium < b.consortium ? -1 : 1;
    return a.doi < b.doi ? -1 : a.doi > b.doi ? 1 : 0;
  });
  citation_cycles.sort((a, b) => {
    if (a.consortium !== b.consortium) return a.consortium < b.consortium ? -1 : 1;
    const ka = a.loop.join('>');
    const kb = b.loop.join('>');
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });
  return { duplicate_dois, citation_cycles };
}

/* ------------------------------------------------------------------ */
/* clean                                                               */
/* ------------------------------------------------------------------ */

function clean(catalog) {
  const removed = { urls: 0, licenses: 0, policies: 0, headers: 0, keys: 0 };
  if (!catalog || typeof catalog !== 'object' || !Array.isArray(catalog.datasets)) {
    throw new Error('invalid catalog: datasets array required');
  }
  purgeProtoKeys(catalog, removed);
  for (const row of catalog.datasets) {
    if (!row || typeof row !== 'object') continue;
    for (const [field, rule] of Object.entries(URL_RULES)) {
      if (Object.hasOwn(row, field)) {
        if (!rule(row[field])) {
          delete row[field];
          removed.urls++;
        }
      }
    }
    if (Object.hasOwn(row, 'licenseIds')) {
      if (!Array.isArray(row.licenseIds)) {
        row.licenseIds = [];
        removed.licenses++;
      } else {
        const kept = [];
        const seen = new Set();
        for (const item of row.licenseIds) {
          if (typeof item !== 'string') {
            removed.licenses++;
            continue;
          }
          const norm = item.trim().toUpperCase();
          if (!ALLOWED_LICENSES.has(norm)) {
            removed.licenses++;
            continue;
          }
          if (seen.has(norm)) continue;
          seen.add(norm);
          kept.push(norm);
        }
        row.licenseIds = kept;
      }
    }
    if (Object.hasOwn(row, 'checksumAlg')) {
      const alg = typeof row.checksumAlg === 'string' ? row.checksumAlg.trim().toLowerCase() : '';
      if (!ALLOWED_CHECKSUM.has(alg)) {
        delete row.checksumAlg;
        removed.policies++;
      } else if (alg !== row.checksumAlg) {
        row.checksumAlg = alg;
      }
    }
    if (Object.hasOwn(row, 'mirrorHeaders')) {
      row.mirrorHeaders = sanitizeMirrorHeaders(row.mirrorHeaders, removed);
    }
    if (Object.hasOwn(row, 'abstractHtml')) row.abstractHtml = sanitizeHtml(row.abstractHtml);
    if (Object.hasOwn(row, 'citationHtml')) row.citationHtml = sanitizeHtml(row.citationHtml);
    if (Object.hasOwn(row, 'portalCss')) row.portalCss = sanitizeCss(row.portalCss);
  }
  const { duplicate_dois, citation_cycles } = buildCitationReports(catalog.datasets);
  return { ok: true, catalog, removed, duplicate_dois, citation_cycles };
}

/* ------------------------------------------------------------------ */
/* 门户发布包：遍历、断链、SRI、孤儿、模块环                             */
/* ------------------------------------------------------------------ */

function walkFiles(directory) {
  const result = [];
  const stack = ['.'];
  while (stack.length) {
    const rel = stack.pop();
    const abs = rel === '.' ? directory : join(directory, rel);
    let entries;
    try {
      entries = readdirSync(abs, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      if (entry.isSymbolicLink()) continue;
      const childRel = rel === '.' ? entry.name : `${rel}/${entry.name}`;
      if (entry.isDirectory()) {
        stack.push(childRel);
      } else if (entry.isFile()) {
        result.push(childRel);
      }
    }
  }
  return result.sort();
}

function normalizeRef(ref) {
  if (typeof ref !== 'string' || ref === '') return null;
  if (isAbsolute(ref) || ref.includes('\\') || hasControl(ref)) return null;
  const parts = ref.split('/');
  const out = [];
  for (const part of parts) {
    if (part === '' || part === '.') continue;
    if (part === '..') return null;
    out.push(part);
  }
  return out.join('/');
}

const SRI_STRENGTH = { 'sha256': 256, 'sha384': 384, 'sha512': 512 };
const SRI_B64_RE = /^[A-Za-z0-9+/]+={0,2}$/;

function canonicalBase64(value, bytes) {
  if (!SRI_B64_RE.test(value)) return false;
  if (value.length !== Math.ceil(bytes / 3) * 4) return false;
  if (value.includes('=')) {
    const pad = value.length - value.indexOf('=');
    if (pad > 2 || value.slice(value.length - pad) !== '='.repeat(pad)) return false;
    if (value.slice(0, value.length - pad).includes('=')) return false;
  }
  let decoded;
  try {
    decoded = Buffer.from(value, 'base64');
  } catch {
    return false;
  }
  return decoded.length === bytes && decoded.toString('base64') === value;
}

function verifySri(digest, content) {
  if (typeof digest !== 'string' || digest.trim() === '') return 'malformed';
  const tokens = digest.trim().split(/\s+/);
  let strongest = 0;
  let malformed = false;
  let weak = false;
  const strong = [];
  for (const token of tokens) {
    const dash = token.indexOf('-');
    if (dash <= 0) {
      malformed = true;
      continue;
    }
    const alg = token.slice(0, dash).toLowerCase();
    const value = token.slice(dash + 1);
    if (!Object.hasOwn(SRI_STRENGTH, alg)) {
      weak = true;
      continue;
    }
    const bits = SRI_STRENGTH[alg];
    if (!canonicalBase64(value, bits / 8)) {
      malformed = true;
      continue;
    }
    strongest = Math.max(strongest, bits);
    strong.push([alg, bits, value]);
  }
  if (strong.length === 0) return malformed ? 'malformed' : weak ? 'weak_algorithm' : 'malformed';
  let matched = false;
  for (const [alg, bits, value] of strong) {
    if (bits !== strongest) continue;
    const actual = createHash(alg).update(content).digest('base64');
    if (actual === value) matched = true;
  }
  if (!matched) return 'mismatch';
  if (malformed) return 'malformed';
  if (weak) return 'weak_algorithm';
  return null;
}

function findModuleCycles(shards) {
  const adj = new Map();
  for (const [name, spec] of Object.entries(shards)) {
    if (!adj.has(name)) adj.set(name, new Set());
    if (!Array.isArray(spec.dependsOn)) continue;
    for (const dep of spec.dependsOn) {
      if (typeof dep === 'string' && Object.hasOwn(shards, dep)) adj.get(name).add(dep);
    }
  }
  return findCycles(adj);
}

/* ------------------------------------------------------------------ */
/* SourceMap v3                                                        */
/* ------------------------------------------------------------------ */

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_INDEX = new Map([...B64].map((c, i) => [c, i]));

function decodeVlqSegment(segment) {
  const fields = [];
  let shift = 0;
  let value = 0;
  for (const ch of segment) {
    const digit = B64_INDEX.get(ch);
    if (digit === undefined) throw new Error('bad vlq');
    const cont = digit & 32;
    value += (digit & 31) << shift;
    if (cont) {
      shift += 5;
    } else {
      const negative = value & 1;
      value >>= 1;
      fields.push(negative ? -value : value);
      value = 0;
      shift = 0;
    }
  }
  if (shift !== 0) throw new Error('truncated vlq');
  return fields;
}

function parseOneMappings(mappings, sources, sourcesContent) {
  const outLines = [];
  const rawLines = mappings.split(';');
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  for (let li = 0; li < rawLines.length; li++) {
    let genCol = 0;
    const segs = [];
    const raw = rawLines[li];
    if (raw) {
      for (const segment of raw.split(',')) {
        if (!segment) continue;
        let fields;
        try {
          fields = decodeVlqSegment(segment);
        } catch {
          continue;
        }
        if (fields.length < 1) continue;
        genCol += fields[0];
        const seg = { genCol };
        if (fields.length >= 4) {
          srcIdx += fields[1];
          srcLine += fields[2];
          srcCol += fields[3];
          seg.srcLine = srcLine;
          seg.srcCol = srcCol;
          seg.source = sources[srcIdx] != null ? String(sources[srcIdx]) : null;
          const content = sourcesContent ? sourcesContent[srcIdx] : undefined;
          seg.sourceContent = typeof content === 'string' ? content : null;
          if (fields.length >= 5) seg.nameIdx = fields[4];
        }
        segs.push(seg);
      }
    }
    outLines.push(segs);
  }
  return outLines;
}

function flattenMappings(map) {
  const lines = [];
  const place = (lineNo, segs, colOffset) => {
    if (!lines[lineNo]) lines[lineNo] = [];
    for (const seg of segs) {
      lines[lineNo].push(colOffset ? { ...seg, genCol: seg.genCol + colOffset } : { ...seg });
    }
  };
  if (Array.isArray(map.sections)) {
    for (const section of map.sections) {
      if (!section || !section.map || !section.offset) continue;
      const offLine = section.offset.line || 0;
      const offCol = section.offset.column || 0;
      const sub = flattenMappings(section.map);
      for (let li = 0; li < sub.length; li++) {
        if (!sub[li] || sub[li].length === 0) continue;
        place(li + offLine, sub[li], li === 0 ? offCol : 0);
      }
    }
    for (const line of lines) if (line) line.sort((a, b) => a.genCol - b.genCol);
    return lines;
  }
  if (typeof map.mappings === 'string') {
    const sources = Array.isArray(map.sources) ? map.sources : [];
    const sourcesContent = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
    const parsed = parseOneMappings(map.mappings, sources, sourcesContent);
    for (let li = 0; li < parsed.length; li++) place(li, parsed[li], 0);
  }
  for (const line of lines) if (line) line.sort((a, b) => a.genCol - b.genCol);
  return lines;
}

function parseDataUrl(url) {
  const m = /^data:([^,]*),(.*)$/s.exec(url);
  if (!m) return null;
  const meta = m[1];
  const payload = m[2];
  try {
    if (/base64/i.test(meta)) {
      const json = Buffer.from(payload, 'base64').toString('utf8');
      return JSON.parse(json);
    }
    return JSON.parse(decodeURIComponent(payload));
  } catch {
    return null;
  }
}

function findSourceMapUrl(content) {
  const reLine = /\/\/[#@]\s*sourceMappingURL=([^\r\n*]+)/g;
  const reBlock = /\/\*[#@]\s*sourceMappingURL=([^*]+?)\s*\*\//g;
  let last = null;
  let m;
  while ((m = reLine.exec(content)) !== null) last = m[1].trim();
  while ((m = reBlock.exec(content)) !== null) last = m[1].trim();
  return last;
}

function loadSourceMap(bundleRel, bundleContent, directory, fileSet) {
  const ref = findSourceMapUrl(bundleContent);
  if (!ref) return null;
  if (ref.startsWith('data:')) return parseDataUrl(ref);
  const baseDir = bundleRel.includes('/') ? bundleRel.slice(0, bundleRel.lastIndexOf('/')) : '';
  const target = normalizeRef(baseDir ? `${baseDir}/${ref}` : ref);
  if (!target || !fileSet.has(target)) return null;
  try {
    return JSON.parse(readFileSync(join(directory, target), 'utf8'));
  } catch {
    return null;
  }
}

const TOKEN_RE = /(?<![A-Za-z0-9_])REPO_TOKEN_[A-Z0-9]{16,}(?![A-Za-z0-9_])/g;
const SCRIPT_STYLE_EXT = new Set(['.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx', '.css']);

function scanTokenOrigins(directory, targets, fileSet) {
  const reports = [];
  for (const bundleRel of targets) {
    const ext = bundleRel.slice(bundleRel.lastIndexOf('.')).toLowerCase();
    if (!SCRIPT_STYLE_EXT.has(ext)) continue;
    let content;
    try {
      content = readFileSync(join(directory, bundleRel), 'utf8');
    } catch {
      continue;
    }
    const map = loadSourceMap(bundleRel, content, directory, fileSet);
    const flatLines = map ? flattenMappings(map) : [];
    const textLines = content.split('\n');
    for (let lineIdx = 0; lineIdx < textLines.length; lineIdx++) {
      const line = textLines[lineIdx];
      TOKEN_RE.lastIndex = 0;
      let hit;
      while ((hit = TOKEN_RE.exec(line)) !== null) {
        const token = hit[0];
        const genLine = lineIdx + 1;
        const genCol = hit.index + 1;
        let original_source = null;
        let original_line = null;
        let original_column = null;
        let confirmed = false;
        const segLine = flatLines[lineIdx];
        if (segLine) {
          let chosen = null;
          for (const seg of segLine) {
            if (seg.genCol <= hit.index) chosen = seg;
            else break;
          }
          if (chosen && chosen.srcLine !== undefined) {
            original_source = chosen.source;
            original_line = chosen.srcLine + 1;
            original_column = chosen.srcCol + 1;
            const srcText = chosen.sourceContent;
            if (typeof srcText === 'string') {
              const srcLines = srcText.split('\n');
              const ol = chosen.srcLine;
              const oc = chosen.srcCol;
              if (srcLines[ol] && srcLines[ol].slice(oc, oc + token.length) === token) {
                confirmed = true;
              }
            }
          }
        }
        reports.push({
          bundle: bundleRel,
          generated_line: genLine,
          generated_column: genCol,
          original_source,
          original_line,
          original_column,
          confirmed,
        });
      }
    }
  }
  reports.sort((a, b) => {
    if (a.bundle !== b.bundle) return a.bundle < b.bundle ? -1 : 1;
    if (a.generated_line !== b.generated_line) return a.generated_line - b.generated_line;
    return a.generated_column - b.generated_column;
  });
  return reports;
}

/* ------------------------------------------------------------------ */
/* audit                                                               */
/* ------------------------------------------------------------------ */

function audit(directory) {
  const manifest = readJson(join(directory, manifestName));
  if (!manifest || typeof manifest !== 'object' || !manifest.shards || typeof manifest.shards !== 'object') {
    throw new Error('invalid manifest: shards object required');
  }
  const shards = manifest.shards;
  const files = walkFiles(directory);
  const fileSet = new Set(files);
  const broken_refs = [];
  const sri_issues = [];
  const found = new Set([manifestName]);
  const scanTargets = [];
  const shardNames = Object.keys(shards).sort();
  for (const shard of shardNames) {
    const spec = shards[shard];
    if (!spec || typeof spec !== 'object') continue;
    const entryNorm = normalizeRef(spec.entry);
    if (entryNorm && fileSet.has(entryNorm)) {
      found.add(entryNorm);
      scanTargets.push(entryNorm);
      let content;
      try {
        content = readFileSync(join(directory, entryNorm));
      } catch {
        content = null;
      }
      if (content !== null) {
        if (!Object.hasOwn(spec, 'digest') || spec.digest == null) {
          sri_issues.push({ shard, resource: entryNorm, problem: 'missing' });
        } else {
          const problem = verifySri(spec.digest, content);
          if (problem) sri_issues.push({ shard, resource: entryNorm, problem });
        }
      }
    } else {
      broken_refs.push({ shard, resource: spec.entry });
    }
    if (Array.isArray(spec.resources)) {
      for (const resource of spec.resources) {
        const norm = normalizeRef(resource);
        if (norm && fileSet.has(norm)) {
          found.add(norm);
          scanTargets.push(norm);
        } else {
          broken_refs.push({ shard, resource });
        }
      }
    }
  }
  broken_refs.sort((a, b) => {
    if (a.shard !== b.shard) return a.shard < b.shard ? -1 : 1;
    return String(a.resource) < String(b.resource) ? -1 : String(a.resource) > String(b.resource) ? 1 : 0;
  });
  const orphan_files = files
    .filter(file => !found.has(file) && !file.endsWith('.map'))
    .sort();
  const module_cycles = findModuleCycles(shards);
  const token_origins = scanTokenOrigins(directory, [...new Set(scanTargets)].sort(), fileSet);
  return {
    ok: true,
    shard_count: shardNames.length,
    broken_refs,
    orphan_files,
    sri_issues,
    module_cycles,
    token_origins,
  };
}

/* ------------------------------------------------------------------ */
/* bench 与 CLI                                                        */
/* ------------------------------------------------------------------ */

function bench() {
  const start = process.hrtime.bigint();
  const cleanResult = clean(readJson(configPath));
  const auditResult = audit(exportDir);
  const counts = {
    duplicate_dois: cleanResult.duplicate_dois.length,
    citation_cycles: cleanResult.citation_cycles.length,
    broken_refs: auditResult.broken_refs.length,
    orphan_files: auditResult.orphan_files.length,
    sri_issues: auditResult.sri_issues.length,
    module_cycles: auditResult.module_cycles.length,
    token_origins: auditResult.token_origins.length,
  };
  return {
    ok: true,
    dataset_count: cleanResult.catalog.datasets.length,
    shard_count: auditResult.shard_count,
    removed: cleanResult.removed,
    ...counts,
    elapsed_seconds: Number(process.hrtime.bigint() - start) / 1e9,
    peak_rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

const commands = {
  clean: () => clean(readJson(configPath)),
  audit: () => audit(configPath),
  bench: () => bench(),
};
if (Object.hasOwn(commands, mode)) {
  console.log(JSON.stringify(commands[mode]()));
} else {
  console.error('用法：node repoguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
  process.exitCode = 1;
}




