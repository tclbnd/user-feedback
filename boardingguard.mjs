import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, statSync, realpathSync } from 'node:fs';
import { dirname, join, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ============================== helpers ============================== */

const CHANNELS = new Set(['KIOSK', 'MOBILE', 'WEB', 'COUNTER', 'TRANSFER']);
const SIG_ALGS = new Set(['ed25519', 'es256', 'es384']);
const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

// raw-input check: whitespace, C0/C1 controls, DEL, zero-width/bidi marks, BOM, backslash
const FORBIDDEN_CHAR_RE = /[\s\x00-\x1f\x7f\x80-\x9f\u200b-\u200f\u2028-\u2029\u2060\ufeff\ufff9-\uffff\\]/;
// decoded-path check runs on properly UTF-8 decoded text, so only controls and marks apply
const FORBIDDEN_PATH_RE = /[\s\x00-\x1f\x7f\x80-\x9f\u200b-\u200f\u2028-\u2029\u2060\ufeff\ufff9-\uffff\\]/;

function percentDecodeFixed(s, maxRounds = 6) {
  let cur = s;
  for (let i = 0; i < maxRounds; i++) {
    const next = cur.replace(/%[0-9A-Fa-f]{2}/g, m => String.fromCharCode(parseInt(m.slice(1), 16)));
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

// UTF-8 aware single decode: percent-escaped bytes are decoded as UTF-8 text,
// so valid multibyte paths stay intact while overlong/invalid sequences throw.
function percentDecodeUtf8(s) {
  const re = /%[0-9A-Fa-f]{2}/g;
  if (!re.test(s)) return s;
  re.lastIndex = 0;
  const bytes = [];
  let last = 0;
  let m;
  while ((m = re.exec(s)) !== null) {
    for (let k = last; k < m.index; k++) bytes.push(s.charCodeAt(k) & 0xff);
    bytes.push(parseInt(m[0].slice(1), 16));
    last = m.index + 3;
  }
  for (let k = last; k < s.length; k++) bytes.push(s.charCodeAt(k) & 0xff);
  return new TextDecoder('utf-8', { fatal: true }).decode(Buffer.from(bytes));
}

function containsForbidden(s) {
  return FORBIDDEN_CHAR_RE.test(s);
}

/* ------------------------------ IP checks ---------------------------- */

function parseIPv4Octets(host) {
  if (!/^[0-9.]+$/.test(host)) return null;
  const parts = host.split('.');
  if (parts.length < 2 || parts.length > 4) return null;
  const octets = [];
  for (let i = 0; i < parts.length; i++) {
    const p = parts[i];
    if (p === '' || !/^[0-9]+$/.test(p)) return null;
    if (p.length > 1 && p[0] === '0') return null; // leading zero / octal style
    const n = Number(p);
    if (i < parts.length - 1) {
      if (n > 255) return null;
      octets.push(n);
    } else {
      const remaining = 4 - octets.length;
      if (remaining === 1) {
        if (n > 255) return null;
        octets.push(n);
      } else {
        if (n >= 256 ** remaining) return null;
        for (let k = remaining - 1; k >= 0; k--) octets.push((n >>> (8 * k)) & 0xff);
      }
    }
  }
  return octets.length === 4 ? octets : null;
}

function isPrivateIPv4(o) {
  if (o[0] === 10) return true;
  if (o[0] === 127) return true;                                   // loopback
  if (o[0] === 0) return true;                                     // zero / this network
  if (o[0] === 169 && o[1] === 254) return true;                   // link-local
  if (o[0] === 172 && o[1] >= 16 && o[1] <= 31) return true;       // private
  if (o[0] === 192 && o[1] === 168) return true;                   // private
  if (o[0] === 100 && o[1] >= 64 && o[1] <= 127) return true;      // CGNAT
  if (o[0] === 192 && o[1] === 0 && (o[2] === 0 || o[2] === 2)) return true;
  if (o[0] === 198 && (o[1] === 18 || o[1] === 19)) return true;   // benchmarking
  if (o[0] === 198 && o[1] === 51 && o[2] === 100) return true;    // TEST-NET-2
  if (o[0] === 203 && o[1] === 0 && o[2] === 113) return true;     // TEST-NET-3
  if (o[0] === 192 && o[1] === 88 && o[2] === 99) return true;     // 6to4 relay anycast
  if (o[0] >= 224) return true;                                    // multicast / reserved
  return false;
}

function parseIPv6BigInt(host) {
  if (host.includes('.')) return null; // embedded IPv4 forms are rejected
  if (!/^[0-9A-Fa-f:]+$/.test(host)) return null;
  if ((host.match(/::/g) || []).length > 1) return null;
  let groups;
  if (host.includes('::')) {
    const [l, r] = host.split('::');
    const left = l === '' ? [] : l.split(':');
    const right = r === '' ? [] : r.split(':');
    if (left.length + right.length > 7) return null;
    groups = left.concat(new Array(8 - left.length - right.length).fill('0'), right);
  } else {
    groups = host.split(':');
    if (groups.length !== 8) return null;
  }
  let value = 0n;
  for (const g of groups) {
    if (g === '' || !/^[0-9A-Fa-f]{1,4}$/.test(g)) return null;
    value = (value << 16n) | BigInt(parseInt(g, 16));
  }
  return value;
}

function isPublicIPv6(v) {
  if (v === 0n || v === 1n) return false;                          // :: / ::1
  if (v >> 32n === 0xffffn) return false;                          // ::ffff:0:0/96 mapped
  if (v >> 32n === 0x0064ff9bn) return false;                      // NAT64 64:ff9b::/96
  if (v >> 112n === 0x2002n) return false;                         // 6to4 2002::/16
  if (v >> 96n === 0x20010000n) return false;                      // Teredo 2001::/32
  if (v >> 96n === 0x20010db8n) return false;                      // documentation 2001:db8::/32
  if (v >> 96n === 0x20010020n) return false;                      // ORCHID v1 2001:10::/28
  if (v >> 96n === 0x20010002n) return false;                      // benchmark 2001:2::/48
  if (v >> 121n === 0x1fn || v >> 121n === 0x1en) return false;    // ULA fc00::/7
  const top10 = Number(v >> 118n);
  if (top10 === 0x3fa || top10 === 0x3fb) return false;            // fe80::/10, fec0::/10
  if (v >> 120n === 0xffn) return false;                           // multicast ff00::/8
  return v >> 125n === 1n;                                         // global unicast 2000::/3
}

const LOCAL_SUFFIXES = new Set([
  'local', 'localhost', 'internal', 'private', 'corp', 'home', 'lan',
  'intranet', 'test', 'example', 'invalid', 'localdomain',
]);

function isPublicHost(host) {
  if (!host || host.length > 253) return false;
  let h = host;
  if (h.startsWith('[')) {
    if (!h.endsWith(']')) return false;
    h = h.slice(1, -1);
  }
  if (h.includes(':')) {
    const v = parseIPv6BigInt(h);
    return v !== null && isPublicIPv6(v);
  }
  if (/^[0-9.]+$/.test(h)) {
    const o = parseIPv4Octets(h);
    return o !== null && !isPrivateIPv4(o);
  }
  const labels = h.split('.');
  if (labels.length < 2) return false;
  if (LOCAL_SUFFIXES.has(labels[labels.length - 1].toLowerCase())) return false;
  for (const label of labels) {
    if (label.length === 0 || label.length > 63) return false;
    if (label.startsWith('-') || label.endsWith('-')) return false;
    if (!/^[A-Za-z0-9-]+$/.test(label)) return false;
    if (/^0x/i.test(label) || /^\d+$/.test(label)) return false; // hex/numeric disguise
  }
  return true;
}

/* --------------------------- endpoint checks ------------------------- */

function pathHasTraversal(path) {
  // proper UTF-8 decode: fatal error on overlong or invalid byte sequences
  let decoded;
  try {
    decoded = percentDecodeUtf8(path);
  } catch {
    return true;
  }
  if (FORBIDDEN_PATH_RE.test(decoded)) return true;
  // multi-layer encoding: fully percent-decode to a fixed point and re-check
  const deep = percentDecodeFixed(path);
  const candidates = deep !== decoded ? [decoded, deep] : [decoded];
  const dotSeg = /(^|\/)\.\.?(?=\/|$)/;
  const dotSuffix = /(^|\/)[^/]*\.\.(?=\/|$)/;
  for (const cand of candidates) {
    const norm = cand.replace(/\\/g, '/');
    if (dotSeg.test(norm) || dotSuffix.test(norm)) return true;
  }
  const all = decoded.includes('\\') ? decoded.split(/[\\/]/) : decoded.split('/');
  for (const s0 of all) {
    const s = s0.split(';')[0]; // strip matrix/session path parameters
    if (s === '..' || s === '.') return true;
  }
  return false;
}

export function isSafeRelativeUrl(v) {
  if (typeof v !== 'string' || v === '' || containsForbidden(v)) return false;
  if (!v.startsWith('/') || v.startsWith('//') || v.includes('//')) return false;
  const q = v.search(/[?#]/);
  const path = q === -1 ? v : v.slice(0, q);
  return !pathHasTraversal(path);
}

export function isSafeHttpsUrl(v) {
  if (typeof v !== 'string' || v === '' || containsForbidden(v)) return false;
  if (!v.startsWith('https://')) return false;
  const rest = v.slice('https://'.length);
  if (rest.includes('//')) return false;
  // validate the raw path before URL() can normalize /../ away
  const authorityEnd = rest.search(/[/?#]/);
  const authority = authorityEnd === -1 ? rest : rest.slice(0, authorityEnd);
  const rawPath = authorityEnd === -1 ? '' : rest.slice(authorityEnd).split(/[?#]/)[0];
  if (authority.includes('@') || pathHasTraversal(rawPath)) return false;
  let u;
  try {
    u = new URL(v);
  } catch {
    return false;
  }
  if (u.protocol !== 'https:' || u.username !== '' || u.password !== '') return false;
  if (containsForbidden(u.hostname)) return false;
  if (!isPublicHost(u.hostname)) return false;
  if (pathHasTraversal(u.pathname)) return false;
  return true;
}

function isDcsEndpoint(v) {
  return isSafeHttpsUrl(v);
}
function isPageEndpoint(v) {
  return isSafeHttpsUrl(v) || isSafeRelativeUrl(v);
}

/* ============================ HTML sanitizer ========================= */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'",
  nbsp: String.fromCharCode(160), copy: String.fromCharCode(169),
  reg: String.fromCharCode(174), trade: String.fromCharCode(8482),
  hellip: String.fromCharCode(8230), mdash: String.fromCharCode(8212),
  ndash: String.fromCharCode(8211), lsquo: String.fromCharCode(8216),
  rsquo: String.fromCharCode(8217), ldquo: String.fromCharCode(8220),
  rdquo: String.fromCharCode(8221), laquo: String.fromCharCode(171),
  raquo: String.fromCharCode(187), times: String.fromCharCode(215),
  divide: String.fromCharCode(247), deg: String.fromCharCode(176),
};

function decodeEntities(s, maxRounds = 8) {
  let cur = s;
  for (let i = 0; i < maxRounds; i++) {
    const next = cur.replace(/&(#x?[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]*);?/g, (m, body) => {
      if (body[0] === '#') {
        let cp;
        if (body[1] === 'x' || body[1] === 'X') cp = parseInt(body.slice(2), 16);
        else cp = parseInt(body.slice(1), 10);
        if (!Number.isFinite(cp) || cp < 0 || cp > 0x10ffff) return m;
        try { return String.fromCodePoint(cp); } catch { return m; }
      }
      const named = NAMED_ENTITIES[body.toLowerCase()];
      return named !== undefined ? named : m;
    });
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const HTML_WHITELIST = new Set([
  'a', 'b', 'i', 'em', 'strong', 'u', 's', 'small', 'sub', 'sup',
  'p', 'br', 'hr', 'span', 'div', 'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption', 'colgroup', 'col',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'pre', 'code',
  'img', 'figure', 'figcaption', 'abbr', 'cite', 'mark', 'time', 'address',
]);
const HTML_VOID = new Set(['br', 'hr', 'img', 'col']);
const HTML_DANGEROUS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'link', 'meta', 'base',
  'form', 'input', 'button', 'textarea', 'select', 'option', 'svg', 'math',
  'noscript', 'template', 'applet', 'frame', 'frameset', 'title', 'head',
  'audio', 'video', 'source', 'track', 'canvas', 'details', 'dialog',
]);
const SAFE_ATTRS = new Set(['class', 'id', 'title', 'alt', 'href', 'src']);

function parseAttrs(str) {
  const attrs = [];
  const re = /([^\s=\/>]+)(\s*=\s*("([^"]*)"|'([^']*)'|[^\s>]+))?/g;
  let m;
  while ((m = re.exec(str)) !== null) {
    if (m[1] === '/' || m[1] === '') continue;
    const name = m[1].toLowerCase();
    let val = '';
    if (m[2] !== undefined) {
      val = m[4] !== undefined ? m[4] : (m[5] !== undefined ? m[5] : (m[3] || ''));
    }
    attrs.push([name, decodeEntities(val)]);
  }
  return attrs;
}

function escapeText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function escapeAttr(s) {
  return escapeText(s).replace(/"/g, '&quot;');
}

export function sanitizeHtml(input) {
  const decoded = decodeEntities(String(input));
  const cleaned = decoded
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/<!\[CDATA\[[\s\S]*?\]\]>/g, '')
    .replace(/<\?[\s\S]*?\?>/g, '')
    .replace(/<![^>]*>/g, '');

  const root = { tag: null, children: [], attrs: null };
  const stack = [root];
  let i = 0;
  const n = cleaned.length;

  while (i < n) {
    const lt = cleaned.indexOf('<', i);
    if (lt === -1) {
      stack[stack.length - 1].children.push({ text: cleaned.slice(i) });
      break;
    }
    if (lt > i) stack[stack.length - 1].children.push({ text: cleaned.slice(i, lt) });
    const gt = cleaned.indexOf('>', lt + 1);
    if (gt === -1) {
      stack[stack.length - 1].children.push({ text: cleaned.slice(lt) });
      break;
    }
    const raw = cleaned.slice(lt + 1, gt);
    i = gt + 1;
    if (raw === '') {
      stack[stack.length - 1].children.push({ text: '<>' });
      continue;
    }
    if (raw[0] === '/') {
      const name = raw.slice(1).trim().split(/\s/)[0].toLowerCase();
      for (let k = stack.length - 1; k >= 1; k--) {
        if (stack[k].tag === name) {
          stack.length = k;
          break;
        }
      }
      continue;
    }
    const nameMatch = /^([A-Za-z][A-Za-z0-9-]*)/.exec(raw);
    if (!nameMatch) continue;
    const tag = nameMatch[1].toLowerCase();
    const attrStr = raw.slice(nameMatch[0].length);
    const selfClose = /\/\s*$/.test(attrStr);

    if (HTML_DANGEROUS.has(tag)) {
      if (!HTML_VOID.has(tag) && !selfClose) {
        const closeRe = new RegExp(`</\\s*${tag}[\\s>]`, 'i');
        const cm = closeRe.exec(cleaned.slice(i));
        if (cm) {
          const abs = i + cm.index;
          const end = cleaned.indexOf('>', abs);
          i = end === -1 ? n : end + 1;
        } else {
          i = n;
        }
      }
      continue;
    }
    if (!HTML_WHITELIST.has(tag)) continue; // unwrap non-whitelisted elements

    const node = { tag, attrs: {}, children: [] };
    for (const [an, av] of parseAttrs(attrStr)) {
      if (!SAFE_ATTRS.has(an)) continue;
      if (an === 'href') {
        if (tag === 'a' && (/^#[\w.-]+$/.test(av) || isPageEndpoint(av))) node.attrs.href = av;
        continue;
      }
      if (an === 'src') {
        if (tag === 'img' && isPageEndpoint(av)) node.attrs.src = av;
        continue;
      }
      node.attrs[an] = av;
    }
    stack[stack.length - 1].children.push(node);
    if (!HTML_VOID.has(tag) && !selfClose) stack.push(node);
  }

  const serialize = (node) => {
    if (node.text !== undefined) return escapeText(node.text);
    if (!node.tag) return node.children.map(serialize).join('');
    let out = `<${node.tag}`;
    for (const [k, v] of Object.entries(node.attrs)) out += ` ${k}="${escapeAttr(v)}"`;
    out += '>';
    if (!HTML_VOID.has(node.tag)) {
      out += node.children.map(serialize).join('');
      out += `</${node.tag}>`;
    }
    return out;
  };
  return root.children.map(serialize).join('');
}

/* ============================= CSS sanitizer ========================= */

const CSS_ALLOWED_PROPS = new Set([
  'color', 'background-color', 'background', 'font', 'font-family', 'font-size',
  'font-style', 'font-weight', 'line-height', 'text-align', 'text-decoration',
  'text-transform', 'letter-spacing', 'white-space', 'vertical-align',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'border', 'border-width', 'border-style', 'border-color', 'border-radius',
  'border-top', 'border-right', 'border-bottom', 'border-left',
  'width', 'height', 'min-width', 'min-height', 'max-width', 'max-height',
  'display', 'visibility', 'opacity', 'overflow', 'box-sizing',
  'list-style', 'list-style-type', 'gap', 'flex', 'flex-direction',
  'justify-content', 'align-items', 'text-indent', 'word-spacing',
  'border-collapse', 'border-spacing', 'caption-side', 'table-layout',
  'content', 'quotes',
]);
const CSS_DENY_VALUE = /url\s*\(|image-set\s*\(|expression\s*\(|javascript:|vbscript:|data:|@import|behavior|-moz-binding|binding\s*:/i;

function splitDeclarations(css) {
  const decls = [];
  let buf = '';
  let quote = '';
  let depth = 0;
  for (let i = 0; i < css.length; i++) {
    const c = css[i];
    if (quote) {
      buf += c;
      if (c === quote && css[i - 1] !== '\\') quote = '';
      continue;
    }
    if (c === '"' || c === "'") { quote = c; buf += c; continue; }
    if (c === '(') { depth++; buf += c; continue; }
    if (c === ')') { depth = Math.max(0, depth - 1); buf += c; continue; }
    if (c === ';' && depth === 0) { decls.push(buf); buf = ''; continue; }
    buf += c;
  }
  if (buf.trim() !== '') decls.push(buf);
  return decls;
}

export function sanitizeCss(input) {
  let css = String(input);
  css = css.replace(/\/\*[\s\S]*?\*\//g, '');
  css = css.replace(/\\(?:([0-9A-Fa-f]{1,6})\s?|([\s\S]))/g, (m, hex, lit) =>
    hex ? String.fromCodePoint(parseInt(hex, 16)) : lit);
  const kept = [];
  for (const raw of splitDeclarations(css)) {
    const d = raw.trim();
    if (d === '' || d.startsWith('@')) continue;
    const ci = d.indexOf(':');
    if (ci === -1) continue;
    const prop = d.slice(0, ci).trim().toLowerCase();
    const value = d.slice(ci + 1).trim();
    if (!/^[a-z-]+$/.test(prop) || !CSS_ALLOWED_PROPS.has(prop)) continue;
    if (CSS_DENY_VALUE.test(value)) continue;
    kept.push(`${prop}: ${value.replace(/\s+/g, ' ').trim()}`);
  }
  return kept.join('; ');
}

/* ======================= recursive config cleaning =================== */

function normalizeGate(code) {
  return String(code).trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function cleanDcsHeaders(val, rem) {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return {};
  const entries = Object.entries(val);
  const lowerCount = new Map();
  for (const [k] of entries) {
    const lk = String(k).toLowerCase();
    lowerCount.set(lk, (lowerCount.get(lk) || 0) + 1);
  }
  const out = {};
  for (const [k, v] of entries) {
    if (RESERVED_KEYS.has(k)) { rem.keys++; continue; }
    if (typeof k !== 'string' || k.trim() === '') { rem.headers++; continue; }
    if (lowerCount.get(String(k).toLowerCase()) > 1) { rem.headers++; continue; }
    if (typeof v !== 'string') { rem.headers++; continue; }
    if (/[\r\n\0]/.test(v)) { rem.headers++; continue; }
    out[k] = v;
  }
  return out;
}

function walk(v, rem) {
  if (Array.isArray(v)) {
    const out = [];
    for (const item of v) out.push(walk(item, rem));
    return out;
  }
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (RESERVED_KEYS.has(k)) { rem.keys++; continue; }
    if (k === 'dcsWebhookUrl') {
      if (isDcsEndpoint(val)) out[k] = val;
      else rem.endpoints++;
    } else if (k === 'boardingPassUrl' || k === 'baggageTagUrl') {
      if (isPageEndpoint(val)) out[k] = val;
      else rem.endpoints++;
    } else if (k === 'allowedChannels' && Array.isArray(val)) {
      const seen = new Set();
      const list = [];
      for (const it of val) {
        const up = typeof it === 'string' ? it.trim().toUpperCase() : '';
        if (CHANNELS.has(up)) {
          if (!seen.has(up)) { seen.add(up); list.push(up); }
        } else rem.channels++;
      }
      out[k] = list;
    } else if (k === 'bcbpSigAlg') {
      if (typeof val === 'string' && SIG_ALGS.has(val.trim().toLowerCase())) {
        out[k] = val.trim().toLowerCase();
      } else rem.policies++;
    } else if (k === 'dcsHeaders') {
      out[k] = cleanDcsHeaders(val, rem);
    } else if ((k === 'boardingNoticeHtml' || k === 'gateAlertHtml') && typeof val === 'string') {
      out[k] = sanitizeHtml(val);
    } else if (k === 'passCardCss' && typeof val === 'string') {
      out[k] = sanitizeCss(val);
    } else {
      out[k] = walk(val, rem);
    }
  }
  return out;
}

/* --------------------------- topology checks ------------------------- */

function rotateMin(cyc) {
  let best = 0;
  for (let i = 1; i < cyc.length; i++) if (cyc[i] < cyc[best]) best = i;
  return cyc.slice(best).concat(cyc.slice(0, best));
}

function findSimpleCycles(graph) {
  const nodes = [...graph.keys()].sort();
  const pos = new Map(nodes.map((x, i) => [x, i]));
  const cycles = new Map();

  const dfs = (start, u, path, onPath) => {
    for (const w of graph.get(u) || []) {
      if (!pos.has(w) || pos.get(w) < pos.get(start)) continue;
      if (w === start) {
        const cyc = rotateMin(path.slice());
        cycles.set(cyc.join(''), cyc);
        continue;
      }
      if (onPath.has(w)) continue;
      onPath.add(w);
      path.push(w);
      dfs(start, w, path, onPath);
      path.pop();
      onPath.delete(w);
    }
  };

  for (const s of nodes) dfs(s, s, [s], new Set([s]));
  return [...cycles.values()].sort((a, b) => {
    const x = a.join(''), y = b.join('');
    return x < y ? -1 : x > y ? 1 : 0;
  });
}

function extractEdges(links) {
  const edges = [];
  if (!Array.isArray(links)) return edges;
  for (const item of links) {
    if (Array.isArray(item) && item.length >= 2 && typeof item[0] === 'string' && typeof item[1] === 'string') {
      edges.push([item[0], item[1]]);
    } else if (item && typeof item === 'object') {
      const from = item.from ?? item.source ?? item.src;
      const to = item.to ?? item.target ?? item.dst;
      if (typeof from === 'string' && typeof to === 'string') edges.push([from, to]);
    }
  }
  return edges;
}

function topology(flights) {
  const gateGroups = new Map();
  const carrierGraphs = new Map();

  for (const f of flights || []) {
    if (!f || typeof f !== 'object') continue;
    const carrier = typeof f.carrier === 'string' ? f.carrier : '';
    if (typeof f.gateCode === 'string' && f.gateCode.trim() !== '') {
      const g = normalizeGate(f.gateCode);
      if (!gateGroups.has(carrier)) gateGroups.set(carrier, new Map());
      const gm = gateGroups.get(carrier);
      if (!gm.has(g)) gm.set(g, new Set());
      gm.get(g).add(String(f.flightId ?? ''));
    }
    const edges = extractEdges(f.transferLinks);
    if (edges.length) {
      if (!carrierGraphs.has(carrier)) carrierGraphs.set(carrier, new Map());
      const g = carrierGraphs.get(carrier);
      for (const [a, b] of edges) {
        if (!g.has(a)) g.set(a, new Set());
        g.get(a).add(b);
        if (!g.has(b)) g.set(b, new Set());
      }
    }
  }

  const duplicate_gates = [];
  for (const [carrier, gm] of gateGroups) {
    for (const [gateCode, ids] of gm) {
      if (ids.size > 1) duplicate_gates.push({ carrier, gateCode, flightIds: [...ids].sort() });
    }
  }
  duplicate_gates.sort((a, b) =>
    a.carrier < b.carrier ? -1 : a.carrier > b.carrier ? 1
      : a.gateCode < b.gateCode ? -1 : a.gateCode > b.gateCode ? 1 : 0);

  const transfer_cycles = [];
  for (const [carrier, graph] of carrierGraphs) {
    for (const cycle of findSimpleCycles(graph)) transfer_cycles.push({ carrier, cycle });
  }
  transfer_cycles.sort((a, b) => {
    if (a.carrier !== b.carrier) return a.carrier < b.carrier ? -1 : 1;
    const x = a.cycle.join(''), y = b.cycle.join('');
    return x < y ? -1 : x > y ? 1 : 0;
  });

  return { duplicate_gates, transfer_cycles };
}

export function cleanBoardingConfig(val) {
  const removed = { endpoints: 0, channels: 0, headers: 0, keys: 0, policies: 0 };
  const config = walk(val ?? {}, removed);
  const topo = topology(Array.isArray(config?.flights) ? config.flights : []);
  return { ok: true, config, removed, ...topo };
}

/* ========================= static kiosk UI audit ===================== */

const SRI_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/;
const SRI_LEN = { sha256: 32, sha384: 48, sha512: 64 };
const SCRIPT_RE = /\.(mjs|js|cjs)$/i;
const SRI_KNOWN = new Set(['sha256', 'sha384', 'sha512']);

function walkDir(root) {
  const out = [];
  const stack = ['.'];
  while (stack.length) {
    const relp = stack.pop();
    const abs = relp === '.' ? root : join(root, relp);
    let st;
    try { st = statSync(abs); } catch { continue; }
    if (st.isDirectory()) {
      for (const name of readdirSync(abs)) {
        stack.push(relp === '.' ? name : `${relp}/${name}`);
      }
    } else if (st.isFile()) {
      out.push(relp);
    }
  }
  return out;
}

function normalizeRel(p) {
  if (typeof p !== 'string' || p === '') return null;
  const n = p.split(sep).join('/').replace(/\\/g, '/');
  if (n.startsWith('/') || /^[A-Za-z]:/.test(n)) return null;
  const parts = [];
  for (const seg of n.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      if (!parts.length) return null;
      parts.pop();
    } else parts.push(seg);
  }
  return parts.join('/') || null;
}

function decodeB64(s) {
  if (!/^[A-Za-z0-9+/]*={0,2}$/.test(s)) return null;
  try { return Buffer.from(s, 'base64'); } catch { return null; }
}

function classifySri(sri, buf) {
  if (sri === undefined || sri === null || sri === '') return 'missing';
  if (typeof sri !== 'string') return 'malformed';
  const trimmed = sri.trim();
  const m = SRI_RE.exec(trimmed);
  if (!m) {
    const head = trimmed.split('-')[0].toLowerCase();
    if (/^[a-z0-9]+$/.test(head) && !SRI_KNOWN.has(head)) return 'weak_algorithm';
    return 'malformed';
  }
  const [, alg, b64] = m;
  const digest = decodeB64(b64);
  if (digest === null || digest.length !== SRI_LEN[alg]) return 'malformed';
  return createHash(alg).update(buf).digest().equals(digest) ? null : 'mismatch';
}

/* --------------------- source map / VLQ handling --------------------- */

const B64CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64MAP = new Map([...B64CHARS].map((c, i) => [c, i]));

function decodeVlqToken(buf) {
  let result = 0;
  let shift = 0;
  for (const ch of buf) {
    const digit = B64MAP.get(ch);
    if (digit === undefined) throw new Error('bad vlq');
    result += (digit & 31) << shift;
    shift += 5;
    if (!(digit & 32)) {
      const neg = result & 1;
      result >>= 1;
      return neg ? -result : result;
    }
  }
  throw new Error('unterminated vlq');
}

function decodeSegment(segStr) {
  const nums = [];
  let buf = '';
  for (const ch of segStr) {
    buf += ch;
    const d = B64MAP.get(ch);
    if (d !== undefined && !(d & 32)) {
      nums.push(decodeVlqToken(buf));
      buf = '';
    }
  }
  if (buf !== '') throw new Error('bad segment');
  return nums;
}

function parseMappings(mappings) {
  const lines = [];
  let prevCol = 0, src = 0, srcLine = 0, srcCol = 0;
  for (const line of String(mappings).split(';')) {
    if (line === '') { lines.push([]); continue; }
    let tempCol = prevCol;
    let tSrc = src, tSrcLine = srcLine, tSrcCol = srcCol;
    const segs = [];
    let ok = true;
    for (const segStr of line.split(',')) {
      if (segStr === '') { ok = false; break; }
      let nums;
      try { nums = decodeSegment(segStr); } catch { ok = false; break; }
      try {
        tempCol += nums[0];
        if (nums.length >= 4) {
          tSrc += nums[1];
          tSrcLine += nums[2];
          tSrcCol += nums[3];
          segs.push({ col: tempCol, src: tSrc, srcLine: tSrcLine, srcCol: tSrcCol, has: true });
        } else {
          segs.push({ col: tempCol, has: false });
        }
      } catch { ok = false; break; }
    }
    if (ok) {
      prevCol = tempCol; src = tSrc; srcLine = tSrcLine; srcCol = tSrcCol;
      lines.push(segs);
    } else {
      lines.push(null); // corrupted line isolated, prior state retained
    }
  }
  return lines;
}

function flattenMap(map, depth = 0) {
  if (!map || typeof map !== 'object' || depth > 64) return null;
  if (Array.isArray(map.sections)) {
    const flat = { sources: [], sourcesContent: [], _lines: [] };
    for (const sec of map.sections) {
      const sub = flattenMap(sec.map, depth + 1);
      if (!sub) continue;
      const offLine = sec.offset?.line || 0;
      const offCol = sec.offset?.column || 0;
      const baseSources = flat.sources.length;
      for (let i = 0; i < sub.sources.length; i++) {
        flat.sources.push(sub.sources[i]);
        flat.sourcesContent.push(sub.sourcesContent ? sub.sourcesContent[i] : null);
      }
      for (let li = 0; li < sub._lines.length; li++) {
        const target = offLine + li;
        while (flat._lines.length <= target) flat._lines.push([]);
        const ln = sub._lines[li];
        if (!ln) { flat._lines[target] = null; continue; }
        const shifted = ln.filter(s => s.has).map(s => ({
          col: s.col + offCol,
          src: s.src + baseSources,
          srcLine: s.srcLine,
          srcCol: s.srcCol,
          has: true,
        }));
        flat._lines[target] = (flat._lines[target] || []).concat(shifted);
      }
    }
    return flat;
  }
  if (typeof map.mappings !== 'string' || !Array.isArray(map.sources)) return null;
  return {
    sources: map.sources,
    sourcesContent: Array.isArray(map.sourcesContent) ? map.sourcesContent : [],
    _lines: parseMappings(map.mappings),
  };
}

function locateInMap(flat, line, col) {
  const ln = flat._lines[line];
  if (!ln) return null;
  let chosen = null;
  for (const s of ln) {
    if (s.has && s.col <= col && (!chosen || s.col > chosen.col)) chosen = s;
  }
  if (!chosen) return null;
  return {
    source: flat.sources[chosen.src] ?? null,
    source_line: chosen.srcLine + 1,
    source_column: chosen.srcCol + 1,
    content: flat.sourcesContent[chosen.src] ?? null,
  };
}

const CRED_RE = /DCS_KEY_[A-Z0-9]{16,}/g;
const MAP_URL_RE = /\/\/[#@]\s*sourceMappingURL=([^\s*]+)/g;

function findLastMappingUrl(code) {
  let last = null;
  let m;
  MAP_URL_RE.lastIndex = 0;
  while ((m = MAP_URL_RE.exec(code)) !== null) last = m[1];
  return last;
}

function loadMapFromRef(ref, scriptPath, root) {
  if (ref.startsWith('data:')) {
    const m = /^data:application\/json(?:;charset=[^;,]+)?(;base64)?,([\s\S]*)$/.exec(ref);
    if (!m || !m[1]) return null;
    const buf = decodeB64(m[2]);
    if (!buf) return null;
    try { return JSON.parse(buf.toString('utf8')); } catch { return null; }
  }
  const norm = normalizeRel(ref);
  if (!norm) return null;
  const base = dirname(scriptPath);
  const target = normalizeRel(base === '.' ? norm : `${base}/${norm}`);
  if (!target) return null;
  try {
    return JSON.parse(readFileSync(join(root, target), 'utf8'));
  } catch { return null; }
}

export function auditKioskUi(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'kiosk-ui-manifest.json'), 'utf8'));
  const allFiles = walkDir(root);
  const fileSet = new Set(allFiles);

  const broken_refs = [];
  const sri_issues = [];
  const used = new Set(['kiosk-ui-manifest.json']);
  const depGraph = new Map();
  const scriptFiles = [];

  const checkRef = (bundle, p) => {
    const norm = normalizeRel(p);
    if (!norm || !fileSet.has(norm)) {
      broken_refs.push({ bundle, path: p });
      return null;
    }
    return norm;
  };

  for (const id of Object.keys(manifest.bundles || {}).sort()) {
    const spec = manifest.bundles[id] || {};
    if (!depGraph.has(id)) depGraph.set(id, new Set());

    const entryNorm = spec.entry ? checkRef(id, spec.entry) : null;
    if (entryNorm) {
      used.add(entryNorm);
      if (SCRIPT_RE.test(entryNorm)) scriptFiles.push(entryNorm);
      const buf = readFileSync(join(root, entryNorm));
      const reason = classifySri(spec.sri, buf);
      if (reason) sri_issues.push({ bundle: id, path: entryNorm, reason });
    }

    for (const dep of Array.isArray(spec.deps) ? spec.deps : []) {
      if (typeof dep !== 'string') continue;
      depGraph.get(id).add(dep);
      const norm = checkRef(id, dep);
      if (norm) { used.add(norm); if (SCRIPT_RE.test(norm)) scriptFiles.push(norm); }
    }
    for (const asset of Array.isArray(spec.assets) ? spec.assets : []) {
      if (typeof asset !== 'string') continue;
      const norm = checkRef(id, asset);
      if (norm) { used.add(norm); if (SCRIPT_RE.test(norm)) scriptFiles.push(norm); }
    }
  }

  broken_refs.sort((a, b) =>
    a.bundle < b.bundle ? -1 : a.bundle > b.bundle ? 1
      : a.path < b.path ? -1 : a.path > b.path ? 1 : 0);
  sri_issues.sort((a, b) =>
    a.bundle < b.bundle ? -1 : a.bundle > b.bundle ? 1
      : a.path < b.path ? -1 : a.path > b.path ? 1 : 0);

  const orphan_assets = allFiles.filter(f => !used.has(f) && !f.endsWith('.map')).sort();

  const graph0 = new Map();
  for (const [id, deps] of depGraph) {
    graph0.set(id, new Set([...deps].filter(d => depGraph.has(d))));
  }
  const module_cycles = findSimpleCycles(graph0);

  const credential_locations = [];
  const seenScripts = new Set();
  for (const sp of [...new Set(scriptFiles)].sort()) {
    if (seenScripts.has(sp)) continue;
    seenScripts.add(sp);
    let code;
    try { code = readFileSync(join(root, sp), 'utf8'); } catch { continue; }
    const mapRef = findLastMappingUrl(code);
    let flat = null;
    if (mapRef) {
      const rawMap = loadMapFromRef(mapRef, sp, root);
      if (rawMap) flat = flattenMap(rawMap);
    }
    CRED_RE.lastIndex = 0;
    let cm;
    while ((cm = CRED_RE.exec(code)) !== null) {
      const upto = code.slice(0, cm.index);
      const line = upto.split('\n').length - 1;
      const lastNl = upto.lastIndexOf('\n');
      const column = lastNl === -1 ? cm.index : cm.index - lastNl - 1;
      const loc = flat ? locateInMap(flat, line, column) : null;
      let confirmed = false;
      if (loc && typeof loc.content === 'string') {
        const sl = loc.content.split('\n')[loc.source_line - 1];
        if (sl !== undefined) {
          const sc = loc.source_column - 1;
          if (sl.slice(sc, sc + cm[0].length) === cm[0]) confirmed = true;
        }
      }
      credential_locations.push({
        file: sp,
        line: line + 1,
        column: column + 1,
        source: loc ? loc.source : null,
        source_line: loc ? loc.source_line : null,
        source_column: loc ? loc.source_column : null,
        confirmed,
      });
    }
  }

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}

/* ============================= benchmark/CLI ========================= */

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanBoardingConfig(src);
  const a = auditKioskUi(dir);
  return {
    ok: true,
    flights: (c.config.flights || []).length,
    removed: c.removed,
    duplicate_gates: c.duplicate_gates.length,
    transfer_cycles: c.transfer_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanBoardingConfig(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditKioskUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node boardingguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2)), null, 2));
}
