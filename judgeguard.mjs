import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, realpathSync } from 'node:fs';
import { join, resolve, dirname, posix } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ============================ shared helpers ============================ */

const LANGS = new Set(['C11', 'CPP20', 'PYTHON3', 'RUST', 'GO', 'NODE20']);
const SIG_ALGS = new Set(['ed25519', 'hmac-sha256', 'hmac-sha512']);
const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

/** Fully percent-decode (multi-layer); null on malformed escape. */
function fullyDecode(s) {
  let cur = s;
  for (let i = 0; i < 10; i++) {
    if (!cur.includes('%')) break;
    let next = '';
    for (let j = 0; j < cur.length; j++) {
      const ch = cur[j];
      if (ch === '%') {
        if (j + 2 >= cur.length || !/^[0-9a-fA-F]{2}$/.test(cur.slice(j + 1, j + 3))) return null;
        next += String.fromCodePoint(parseInt(cur.slice(j + 1, j + 3), 16));
        j += 2;
      } else next += ch;
    }
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function parseIPv4(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return null;
  const parts = m.slice(1).map(Number);
  if (parts.some(p => p > 255)) return null;
  return parts;
}

function isPublicIPv4(parts) {
  const [a, b] = parts;
  if (a === 0) return false;
  if (a === 10) return false;
  if (a === 127) return false;
  if (a === 169 && b === 254) return false;
  if (a === 100 && b >= 64 && b <= 127) return false;
  if (a === 172 && b >= 16 && b <= 31) return false;
  if (a === 192 && b === 0) return false;
  if (a === 192 && b === 168) return false;
  if (a === 198 && (b === 18 || b === 19)) return false;
  if (a === 198 && b === 51 && parts[2] === 100) return false;
  if (a === 203 && b === 0 && parts[2] === 113) return false;
  if (a >= 224) return false;
  return true;
}

function parseIPv6Groups(raw) {
  let s = raw;
  if (s === '' || s.includes(':::') || (s.match(/::/g) || []).length > 1) return null;
  const lastColon = s.lastIndexOf(':');
  const tail = s.slice(lastColon + 1);
  if (tail.includes('.')) {
    const v4 = parseIPv4(tail);
    if (!v4) return null;
    s = s.slice(0, lastColon + 1) + (((v4[0] << 8) | v4[1]) >>> 0).toString(16) + ':' + (((v4[2] << 8) | v4[3]) >>> 0).toString(16);
  }
  const halves = s.split('::');
  let groups;
  if (halves.length === 1) {
    groups = halves[0].split(':');
  } else {
    const head = halves[0] === '' ? [] : halves[0].split(':');
    const tailG = halves[1] === '' ? [] : halves[1].split(':');
    const expand = 8 - head.length - tailG.length;
    if (expand < 0) return null;
    groups = head.concat(new Array(expand).fill('0')).concat(tailG);
  }
  if (groups.length !== 8) return null;
  const out = [];
  for (const g of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
    out.push(parseInt(g, 16));
  }
  return out;
}

function isPublicIPv6(g) {
  const isZero = (i) => g[i] === 0;
  if (g.every(x => x === 0)) return false;
  if ([0, 1, 2, 3, 4, 5, 6].every(isZero) && g[7] === 1) return false;
  const first = g[0];
  if (first === 0xff00) return false;
  if ((first & 0xffc0) === 0xfe80) return false;
  if ((first & 0xfe00) === 0xfc00) return false;
  if ((first & 0xffc0) === 0xfec0) return false;
  if (first === 0x2001 && g[1] === 0) return false;                   // Teredo 2001::/32
  if (first === 0x2001 && g[1] === 0x0db8) return false;              // documentation 2001:db8::/32
  if (first === 0x2001 && g[1] === 0x0002) return false;              // benchmarking 2001:2::/48
  if (first === 0x2001 && (g[1] & 0xfff0) === 0x0010) return false;   // ORCHID 2001:10::/28
  if (first === 0x2001 && (g[1] & 0xfff0) === 0x0020) return false;   // ORCHIDv2 2001:20::/28
  if (first === 0x2002) return false;                                 // 6to4
  if ([0, 1, 2, 3].every(isZero) && g[4] === 0xffff) return false;
  if ([0, 1, 2, 3].every(isZero) && g[4] === 0 && (g[5] === 0xffff || g[5] === 0xfffe)) return false;
  if (first === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0xff9b) return false;
  if (first === 0x0100 && g[1] === 0 && (g[2] === 0 || g[3] === 0)) return false;
  if ((first & 0xe000) === 0x2000) return true;                   // global unicast 2000::/3
  return false;
}

const LOCAL_SUFFIXES = [
  'localhost', 'local', 'localdomain', 'internal', 'intranet',
  'lan', 'home', 'corp', 'private', 'host', 'invalid', 'test', 'example',
];

function isLocalDomain(host) {
  const h = host.toLowerCase();
  if (h === 'localhost' || h.endsWith('.localhost')) return true;
  const lastDot = h.lastIndexOf('.');
  const tld = lastDot === -1 ? h : h.slice(lastDot + 1);
  return LOCAL_SUFFIXES.includes(tld);
}

function pathSegmentsOk(path) {
  if (path.includes('//') || path.includes('\\')) return false;
  const segs = path.split('/');
  for (let i = 0; i < segs.length; i++) {
    const p = segs[i];
    if (p === '.' || p === '..') return false;
  }
  return true;
}

/** mode: 'public' (https public only) | 'any' (https or safe relative). */
function safeEndpoint(value, mode) {
  if (typeof value !== 'string' || value === '') return false;
  // cheap reject: backslash, control/space, or any non-ASCII (covers zero-width/nbsp/C1)
  for (let i = 0; i < value.length; i++) {
    const cc = value.charCodeAt(i);
    if (cc === 0x5c || cc <= 0x20 || cc === 0x7f || cc >= 0x80) return false;
  }
  const needsDecode = value.includes('%');
  const decoded = needsDecode ? fullyDecode(value) : value;
  if (decoded === null) return false;
  if (needsDecode) {
    for (let i = 0; i < decoded.length; i++) {
      const cc = decoded.charCodeAt(i);
      if (cc === 0x5c || cc <= 0x20 || cc === 0x7f || cc >= 0x80) return false;
    }
  }
  if (value.charCodeAt(0) === 0x2f) {
    if (mode !== 'any' || value.charCodeAt(1) === 0x2f) return false;
    return pathSegmentsOk(decoded);
  }
  if (!value.startsWith('https://')) return false;
  const rest = value.slice(8);
  if (rest === '' || rest.includes('@')) return false;
  const slashAt = rest.search(/[/?#]/);
  const authority = slashAt === -1 ? rest : rest.slice(0, slashAt);
  const tail = slashAt === -1 ? '' : rest.slice(slashAt);
  if (authority === '') return false;
  let host = authority;
  const portIdx = authority.lastIndexOf(':');
  if (portIdx > 0 && !authority.startsWith('[')) host = authority.slice(0, portIdx);
  if (host.startsWith('[') && host.endsWith(']')) {
    const inner = host.slice(1, -1);
    if (inner === '' || inner.includes('%') || inner.includes('[')) return false;
    const g = parseIPv6Groups(inner);
    if (!g || !isPublicIPv6(g)) return false;
  } else if (host.includes(':')) {
    return false;
  } else if (/^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(host)) {
    const v4 = parseIPv4(host);
    if (!v4 || !isPublicIPv4(v4)) return false;
  } else {
    if (!/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$/i.test(host)) return false;
    if (isLocalDomain(host)) return false;
  }
  if (tail) {
    const decRest = decoded.slice(8);
    const cut2 = decRest.search(/[/?#]/);
    const decTail = cut2 === -1 ? '' : decRest.slice(cut2);
    const q = decTail.search(/[?#]/);
    const p = q === -1 ? decTail : decTail.slice(0, q);
    if (p && !pathSegmentsOk(p)) return false;
    // any double slash after the first path separator is rejected
    if (cut2 !== -1 && decRest.slice(cut2).includes('//')) return false;
  }
  return true;
}

/* ============================ HTML sanitization ========================= */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…',
  mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’',
  ldquo: '“', rdquo: '”', laquo: '«', raquo: '»',
  times: '×', divide: '÷', deg: '°', plusmn: '±',
  sect: '§', para: '¶', middot: '·', bull: '•',
  dagger: '†', Dagger: '‡', euro: '€', pound: '£',
  cent: '¢', yen: '¥', fnof: 'ƒ', iexcl: '¡',
  iquest: '¿', szlig: 'ß', agrave: 'à', aacute: 'á',
  acirc: 'â', atilde: 'ã', auml: 'ä', aring: 'å',
  aeelig: 'æ', ccedil: 'ç', egrave: 'è', eacute: 'é',
  ecirc: 'ê', euml: 'ë', igrave: 'ì', iacute: 'í',
  icirc: 'î', iuml: 'ï', eth: 'ð', ntilde: 'ñ',
  ograve: 'ò', oacute: 'ó', ocirc: 'ô', otilde: 'õ',
  ouml: 'ö', ugrave: 'ù', uacute: 'ú', ucirc: 'û',
  uuml: 'ü', yacute: 'ý', thorn: 'þ', yuml: 'ÿ',
  oeelig: 'œ', oelig: 'œ', scaron: 'š', yuml2: 'Ÿ',
  circ: 'ˆ', tilde: '˜', ensp: ' ', emsp: ' ',
  thinsp: ' ', zwnj: '‌', zwj: '‍', lrm: '‎',
  rlm: '‏', shy: '­',
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]{0,20});?/g, (m, body) => {
    if (body[0] === '#') {
      let cp;
      if (body[1] === 'x' || body[1] === 'X') cp = parseInt(body.slice(2), 16);
      else cp = parseInt(body.slice(1), 10);
      if (!Number.isFinite(cp) || cp < 0 || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) return '�';
      try { return String.fromCodePoint(cp); } catch { return '�'; }
    }
    const named = NAMED_ENTITIES[body.toLowerCase()];
    return named === undefined ? m : named;
  });
}

function decodeToFixedPoint(s) {
  if (!s.includes('&')) return s;
  let cur = s;
  for (let i = 0; i < 10; i++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const HTML_ALLOWED_TAGS = new Set([
  'a', 'abbr', 'b', 'blockquote', 'br', 'cite', 'code', 'dd', 'del', 'div',
  'dl', 'dt', 'em', 'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4', 'h5',
  'h6', 'hr', 'i', 'img', 'ins', 'kbd', 'li', 'mark', 'ol', 'p', 'pre',
  'q', 's', 'samp', 'small', 'span', 'strong', 'sub', 'sup', 'table',
  'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul', 'var', 'wbr',
]);
const VOID_TAGS = new Set(['br', 'hr', 'img', 'wbr']);
const DANGEROUS_TAGS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'link', 'meta',
  'form', 'input', 'button', 'base', 'title', 'head', 'html', 'body',
  'svg', 'math', 'template', 'noscript', 'frame', 'frameset', 'applet',
  'audio', 'video', 'source', 'track', 'canvas', 'details', 'dialog',
]);
const SAFE_ATTRS = new Set(['class', 'id', 'title', 'alt', 'colspan', 'rowspan', 'href', 'src']);

const TOKEN_RE = /<!--[\s\S]*?-->|<!\[CDATA\[[\s\S]*?\]\]>|<![^>]*>|<\/?[a-zA-Z][^>]*>|[^<]+/g;
const TAG_RE = /^<(\/)?([a-zA-Z][a-zA-Z0-9-]*)\s*([\s\S]*?)>$/;
const ATTR_RE = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*(?:=\s*("[\s\S]*?"|'[\s\S]*?'|[^\s"'>]+))?/g;

function escapeText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function escapeAttr(s) {
  return escapeText(s).replace(/"/g, '&quot;');
}

/**
 * Fast sanitizer for the common case: only whitelisted tags, no comments/CDATA,
 * no entities, no dangerous attributes. Returns null if any assumption breaks
 * so the caller falls back to the full tokenizer.
 */
const FAST_TAG_RE = /<(\/?)([a-zA-Z][a-zA-Z0-9-]*)((?:\s+[a-zA-Z_:][-a-zA-Z0-9_:.]*(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s">]+))?)*)\s*(\/?)>/g;
const FAST_GUARD_RE = /<!--|<!\[|<(?:script|style|iframe|object|embed|link|meta|form|input|button|base|title|head|html|body|svg|math|template|noscript|frame|frameset|applet|audio|video|source|track|canvas|details|dialog)\b|\s(?:on[a-z]+|style)\s*=/i;
function fastSanitize(s) {
  let out = '';
  let cursor = 0;
  let m;
  FAST_TAG_RE.lastIndex = 0;
  const openStack = [];
  while ((m = FAST_TAG_RE.exec(s)) !== null) {
    if (m.index > cursor) {
      const text = s.slice(cursor, m.index);
      if (text.includes('<')) return null;
      out += escapeText(text);
    }
    cursor = FAST_TAG_RE.lastIndex;
    const closing = m[1] === '/';
    const tag = m[2].toLowerCase();
    if (!HTML_ALLOWED_TAGS.has(tag)) return null;
    if (closing) {
      if (VOID_TAGS.has(tag)) return null;
      while (openStack.length && openStack[openStack.length - 1] !== tag) openStack.pop();
      if (openStack.length === 0) return null;
      openStack.pop();
      out += `</${tag}>`;
      continue;
    }
    const selfClosing = m[5] === '/';
    let attrStr = '';
    let am;
    ATTR_RE.lastIndex = 0;
    while ((am = ATTR_RE.exec(m[3] || '')) !== null) {
      const name = am[1].toLowerCase();
      let val = am[2];
      if (val === undefined) val = '';
      else if (val[0] === '"' || val[0] === "'") val = val.slice(1, -1);
      if (!SAFE_ATTRS.has(name)) continue;
      if (name === 'href') {
        if (tag === 'a') {
          const t = val.trim();
          if (/^#[\w.-]+$/.test(t)) attrStr += ` href="${escapeAttr(t)}"`;
          else if (safeEndpoint(val, 'any')) attrStr += ` href="${escapeAttr(val)}"`;
        }
        continue;
      }
      if (name === 'src') {
        if (tag === 'img' && safeEndpoint(val, 'any')) attrStr += ` src="${escapeAttr(val)}"`;
        continue;
      }
      attrStr += ` ${name}="${escapeAttr(val)}"`;
    }
    out += `<${tag}${attrStr}>`;
    if (!VOID_TAGS.has(tag) && !selfClosing) openStack.push(tag);
  }
  if (cursor < s.length) {
    const tail = s.slice(cursor);
    if (tail.includes('<')) return null;
    out += escapeText(tail);
  }
  if (openStack.length) return null;
  return out;
}

function sanitizeHtml(input) {
  let s = decodeToFixedPoint(String(input));
  s = s.replace(/[\u0000-\u001f\u007f]/g, ch => (ch === '\n' || ch === '\t' || ch === '\r' ? ch : ''));
  // fast path: plain text with no markup
  if (!s.includes('<')) return escapeText(s);
  // structural fast path: no comments/CDATA/declarations, no dangerous tags,
  // no event/style attributes, no entities remaining -> deterministic safe pass
  if (!s.includes('&') && !FAST_GUARD_RE.test(s)) {
    FAST_GUARD_RE.lastIndex = 0;
    const fast = fastSanitize(s);
    if (fast !== null) return fast;
  }
  const root = { tag: '#root', attrs: {}, children: [] };
  const stack = [root];
  const skipStack = [];
  let last = 0;
  const pushText = (txt) => {
    if (txt !== '' && skipStack.length === 0) stack[stack.length - 1].children.push({ text: txt });
  };
  let m;
  TOKEN_RE.lastIndex = 0;
  while ((m = TOKEN_RE.exec(s)) !== null) {
    const tok = m[0];
    if (m.index > last) pushText(s.slice(last, m.index));
    last = TOKEN_RE.lastIndex;
    if (tok[0] !== '<') { pushText(tok); continue; }
    if (tok.startsWith('<!--') || tok.startsWith('<![CDATA[') || tok.startsWith('<!')) continue;
    const tm = TAG_RE.exec(tok);
    if (!tm) continue;
    const closing = tm[1] === '/';
    const tag = tm[2].toLowerCase();
    if (closing) {
      if (skipStack.length) {
        // pop up to and including the matching open tag in the skipped subtree
        for (let i = skipStack.length - 1; i >= 0; i--) {
          if (skipStack[i] === tag) { skipStack.length = i; break; }
        }
      } else {
        for (let i = stack.length - 1; i > 0; i--) {
          if (stack[i].tag === tag) { stack.length = i; break; }
        }
      }
      continue;
    }
    const selfClosing = /\/\s*$/.test(tm[3] || '');
    if (DANGEROUS_TAGS.has(tag) || !HTML_ALLOWED_TAGS.has(tag)) {
      if (!VOID_TAGS.has(tag)) skipStack.push(tag);
      continue;
    }
    if (skipStack.length) {
      if (!VOID_TAGS.has(tag)) skipStack.push(tag);
      continue;
    }
    const attrs = {};
    const attrSrc = tm[3] || '';
    let am;
    ATTR_RE.lastIndex = 0;
    while ((am = ATTR_RE.exec(attrSrc)) !== null) {
      const name = am[1].toLowerCase();
      let val = am[2];
      if (val === undefined) val = '';
      else if (val[0] === '"' || val[0] === "'") val = val.slice(1, -1);
      if (!SAFE_ATTRS.has(name)) continue;
      if (name === 'href') {
        if (tag === 'a') {
          const t = val.trim();
          if (/^#[\w.-]+$/.test(t)) attrs[name] = t;
          else if (safeEndpoint(val, 'any')) attrs[name] = val;
        }
        continue;
      }
      if (name === 'src') {
        if (tag === 'img' && safeEndpoint(val, 'any')) attrs[name] = val;
        continue;
      }
      attrs[name] = val;
    }
    const node = { tag, attrs, children: [] };
    stack[stack.length - 1].children.push(node);
    if (!VOID_TAGS.has(tag) && !selfClosing) stack.push(node);
  }
  if (last < s.length) pushText(s.slice(last));
  const ser = (node) => {
    if (node.text !== undefined) return escapeText(node.text);
    let out = node.tag === '#root' ? '' : `<${node.tag}`;
    if (node.tag !== '#root') {
      for (const [k, v] of Object.entries(node.attrs)) out += ` ${k}="${escapeAttr(v)}"`;
      out += '>';
    }
    for (const c of node.children) out += ser(c);
    if (node.tag !== '#root' && !VOID_TAGS.has(node.tag)) out += `</${node.tag}>`;
    return out;
  };
  return ser(root);
}

/* ============================= CSS sanitizer ============================ */

const CSS_ALLOWED_PROPS = new Set([
  'color', 'background-color', 'background', 'border', 'border-color',
  'border-width', 'border-style', 'border-radius', 'border-top',
  'border-bottom', 'border-left', 'border-right', 'border-collapse',
  'border-spacing', 'font', 'font-family', 'font-size', 'font-weight',
  'font-style', 'line-height', 'text-align', 'text-decoration',
  'text-indent', 'text-transform', 'letter-spacing', 'white-space',
  'word-spacing', 'margin', 'margin-top', 'margin-bottom', 'margin-left',
  'margin-right', 'padding', 'padding-top', 'padding-bottom',
  'padding-left', 'padding-right', 'width', 'height', 'max-width',
  'min-width', 'max-height', 'min-height', 'display', 'position',
  'top', 'left', 'right', 'bottom', 'float', 'clear', 'overflow',
  'vertical-align', 'opacity', 'box-shadow', 'outline', 'list-style',
  'list-style-type', 'content', 'caption-side', 'empty-cells',
  'table-layout', 'z-index', 'flex', 'gap',
]);

function decodeCssEscapes(s) {
  return s.replace(/\\([0-9a-fA-F]{1,6})\s?/g, (_m, hex) => String.fromCodePoint(parseInt(hex, 16)));
}

function sanitizeCss(input) {
  let s = String(input);
  if (s.includes('/*')) s = s.replace(/\/\*[\s\S]*?\*\//g, '');
  if (s.includes('\\')) s = decodeCssEscapes(s);
  if (s.includes('{') || s.includes('}')) return '';
  const kept = [];
  for (const part of s.split(';')) {
    const decl = part.trim();
    if (!decl) continue;
    const ci = decl.indexOf(':');
    if (ci === -1) continue;
    const prop = decl.slice(0, ci).trim().toLowerCase();
    const val = decl.slice(ci + 1).trim().toLowerCase();
    if (!CSS_ALLOWED_PROPS.has(prop) || !val) continue;
    // cheap substring checks before the regex; at-rules such as @import are dropped
    if (decl.includes('@') || val.includes('url(') || val.includes('expression(')
        || val.includes('image-set(') || val.includes('-moz-binding')
        || val.includes('javascript:') || val.includes('vbscript:')
        || val.includes('data:') || val.includes('@import')) continue;
    kept.push(`${prop}: ${val}`);
  }
  return kept.join('; ');
}

/* ============================ recursive cleaner ========================= */

function cleanHeaders(val, rem) {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return null;
  const rawKeys = Object.keys(val);
  // fast path: no reserved keys, no case collisions, all strings, no CRLF/NUL
  let collisions = false;
  const seenNames = new Map();
  for (const k of rawKeys) {
    if (RESERVED_KEYS.has(k)) { collisions = false; break; }
    const lk = k.toLowerCase();
    if (seenNames.has(lk)) { collisions = true; break; }
    seenNames.set(lk, true);
  }
  if (!collisions && rawKeys.every(k => !RESERVED_KEYS.has(k)
      && typeof val[k] === 'string' && !/[\r\n\0]/.test(k) && !/[\r\n\0]/.test(val[k]))) {
    const out = {};
    for (const k of rawKeys) out[k] = val[k];
    return out;
  }
  const entries = [];
  for (const k of rawKeys) {
    if (RESERVED_KEYS.has(k)) { rem.keys++; continue; }
    entries.push([k, val[k]]);
  }
  const nameCount = new Map();
  for (const [k] of entries) {
    const lk = k.toLowerCase();
    nameCount.set(lk, (nameCount.get(lk) || 0) + 1);
  }
  const out = {};
  for (const [k, v] of entries) {
    if (nameCount.get(k.toLowerCase()) > 1) { rem.headers++; continue; }
    if (typeof v !== 'string' || /[\r\n\0]/.test(k) || /[\r\n\0]/.test(v)) { rem.headers++; continue; }
    out[k] = v;
  }
  return out;
}

function cleanNode(v, rem) {
  if (Array.isArray(v)) {
    const out = [];
    for (const item of v) {
      const c = cleanNode(item, rem);
      if (c !== undefined) out.push(c);
    }
    return out;
  }
  if (v === null || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (RESERVED_KEYS.has(k)) { rem.keys++; continue; }
    if (k === 'verdictCallbackUrl') {
      if (safeEndpoint(val, 'public')) out[k] = val;
      else rem.addresses++;
    } else if (k === 'editorialUrl' || k === 'sampleArchiveUrl') {
      if (safeEndpoint(val, 'any')) out[k] = val;
      else rem.addresses++;
    } else if (k === 'allowedRuntimes') {
      if (!Array.isArray(val)) { rem.runtimes++; continue; }
      const seen = new Set();
      const list = [];
      for (const it of val) {
        const up = typeof it === 'string' ? it.trim().toUpperCase() : '';
        if (LANGS.has(up)) {
          if (!seen.has(up)) { seen.add(up); list.push(up); }
        } else rem.runtimes++;
      }
      out[k] = list;
    } else if (k === 'verdictSigAlg') {
      if (typeof val !== 'string') { rem.policies++; continue; }
      const norm = val.trim().toLowerCase();
      if (SIG_ALGS.has(norm)) out[k] = norm;
      else rem.policies++;
    } else if (k === 'sandboxHeaders') {
      const h = cleanHeaders(val, rem);
      if (h !== null) out[k] = h;
    } else if ((k === 'statementHtml' || k === 'hintHtml') && typeof val === 'string') {
      out[k] = sanitizeHtml(val);
    } else if (k === 'problemCss' && typeof val === 'string') {
      out[k] = sanitizeCss(val);
    } else {
      const c = cleanNode(val, rem);
      if (c !== undefined) out[k] = c;
    }
  }
  return out;
}

function normalizeSlug(slug) {
  return String(slug).trim().replace(/\s+/g, '-').replace(/-+/g, '-').toLowerCase();
}

/** All simple directed cycles, each rotated to smallest node, deduplicated and sorted. */
function findCycles(adj) {
  const cycles = new Map();
  const nodes = [...adj.keys()].sort();
  const dfs = (start, cur, path, onPath) => {
    for (const nb of adj.get(cur) || []) {
      if (nb === start) {
        const cyc = path.slice();
        let mi = 0;
        for (let i = 1; i < cyc.length; i++) if (cyc[i] < cyc[mi]) mi = i;
        const rot = cyc.slice(mi).concat(cyc.slice(0, mi));
        cycles.set(rot.join('>'), rot);
      } else if (!onPath.has(nb) && nb >= start) {
        onPath.add(nb);
        path.push(nb);
        dfs(start, nb, path, onPath);
        path.pop();
        onPath.delete(nb);
      }
    }
  };
  for (const s of nodes) dfs(s, s, [s], new Set([s]));
  return [...cycles.keys()].sort().map(k => cycles.get(k));
}

export function cleanJudgeConfig(val) {
  const removed = { addresses: 0, runtimes: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanNode(val, removed);

  const problems = Array.isArray(config?.problems) ? config.problems : [];
  const slugMap = new Map();
  const contestNodes = new Map();
  for (const p of problems) {
    if (!p || typeof p !== 'object') continue;
    const contest = typeof p.contest === 'string' ? p.contest : '';
    const pid = p.problemId;
    if (!contestNodes.has(contest)) contestNodes.set(contest, new Map());
    if (pid !== undefined) contestNodes.get(contest).set(pid, p);
    if (typeof p.slug === 'string' && pid !== undefined) {
      const norm = normalizeSlug(p.slug);
      const key = contest + '\u0000' + norm;
      if (!slugMap.has(key)) slugMap.set(key, { contest, slug: norm, problemIds: [] });
      slugMap.get(key).problemIds.push(pid);
    }
  }
  const duplicate_slugs = [...slugMap.values()]
    .filter(d => d.problemIds.length > 1)
    .sort((a, b) => (a.contest < b.contest ? -1 : a.contest > b.contest ? 1 : a.slug < b.slug ? -1 : a.slug > b.slug ? 1 : 0));

  const unlock_cycles = [];
  for (const [contest, nodeMap] of contestNodes) {
    const adj = new Map();
    for (const id of nodeMap.keys()) adj.set(id, new Set());
    for (const [id, p] of nodeMap) {
      for (const r of Array.isArray(p.unlockRequires) ? p.unlockRequires : []) {
        if (typeof r === 'string' && r !== id && nodeMap.has(r)) adj.get(id).add(r);
      }
    }
    for (const cyc of findCycles(adj)) unlock_cycles.push({ contest, cycle: cyc });
  }
  unlock_cycles.sort((a, b) => {
    if (a.contest !== b.contest) return a.contest < b.contest ? -1 : 1;
    const x = a.cycle, y = b.cycle;
    const n = Math.min(x.length, y.length);
    for (let i = 0; i < n; i++) {
      if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
    }
    return x.length - y.length;
  });

  return { ok: true, config, removed, duplicate_slugs, unlock_cycles };
}

/* ============================ frontend audit ============================= */

function walkDir(root) {
  const out = [];
  const stack = [''];
  while (stack.length) {
    const rel = stack.pop();
    const abs = rel === '' ? root : join(root, rel);
    let ents;
    try { ents = readdirSync(abs, { withFileTypes: true }); } catch { continue; }
    for (const e of ents) {
      const child = rel === '' ? e.name : rel + '/' + e.name;
      if (e.isDirectory()) stack.push(child);
      else if (e.isFile()) out.push(child);
    }
  }
  return out;
}

function inside(root, abs) {
  const r = root.endsWith('/') ? root : root + '/';
  return abs === root || abs.startsWith(r);
}

function resolveRel(root, rel) {
  if (typeof rel !== 'string' || rel === '') return null;
  const norm = rel.split('\\').join('/').replace(/\/+/g, '/');
  const abs = resolve(root, norm);
  if (!inside(root, abs)) return null;
  return { abs, norm };
}

function normRel(rel) {
  return String(rel).split('\\').join('/').replace(/\/+/g, '/');
}

const B64STD = /^[A-Za-z0-9+/]+={0,2}$/;

function checkIntegrity(spec, buf) {
  if (!spec.integrity) return 'missing';
  const s = String(spec.integrity).trim();
  const dash = s.indexOf('-');
  if (dash === -1) return 'malformed';
  const alg = s.slice(0, dash);
  const b64 = s.slice(dash + 1);
  if (!['sha256', 'sha384', 'sha512'].includes(alg)) return 'weak_algorithm';
  const lengths = { sha256: 32, sha384: 48, sha512: 64 };
  if (!b64 || !B64STD.test(b64) || b64.length % 4 !== 0) return 'malformed';
  let expected;
  try {
    expected = Buffer.from(b64, 'base64');
  } catch { return 'malformed'; }
  if (expected.length !== lengths[alg]) return 'malformed';
  // canonical re-encoding catches non-canonical base64 as malformed
  if (expected.toString('base64') !== b64) return 'malformed';
  const digest = createHash(alg).update(buf).digest();
  if (digest.toString('base64') !== expected.toString('base64')) return 'mismatch';
  return null;
}

/* ------------------------------- SourceMap ------------------------------ */

const B64CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64IDX = new Map([...B64CHARS].map((c, i) => [c, i]));

function decodeVlqSegment(str, pos) {
  let result = 0, shift = 0, cont = 1;
  while (cont) {
    if (pos >= str.length) throw new Error('truncated vlq');
    const digit = B64IDX.get(str[pos]);
    if (digit === undefined) throw new Error('bad vlq char');
    pos++;
    cont = digit & 32;
    result += (digit & 31) << shift;
    shift += 5;
  }
  const neg = result & 1;
  result >>= 1;
  return { value: neg ? -result : result, next: pos };
}

/** Parse mappings; a single bad line is quarantined but never aborts parsing. */
function parseMappings(mappings) {
  const lines = [];
  let genCol = 0, src = 0, srcLine = 0, srcCol = 0, name = 0;
  for (const line of String(mappings).split(';')) {
    const entries = [];
    let ok = true;
    if (line !== '') {
      for (const seg of line.split(',')) {
        if (seg === '') { ok = false; break; }
        let p = 0;
        try {
          const g = decodeVlqSegment(seg, p); p = g.next; genCol += g.value;
          let sIdx = null, sLine = null, sCol = null;
          if (p < seg.length) {
            const r1 = decodeVlqSegment(seg, p); p = r1.next; src += r1.value; sIdx = src;
            const r2 = decodeVlqSegment(seg, p); p = r2.next; srcLine += r2.value; sLine = srcLine;
            const r3 = decodeVlqSegment(seg, p); p = r3.next; srcCol += r3.value; sCol = srcCol;
            if (p < seg.length) {
              const r4 = decodeVlqSegment(seg, p); p = r4.next; name += r4.value;
            }
            if (p !== seg.length) throw new Error('trailing segment fields');
          }
          entries.push({ genCol, src: sIdx, srcLine: sLine, srcCol: sCol });
        } catch {
          ok = false;
          break;
        }
      }
    }
    lines.push({ ok, entries });
    genCol = 0;
  }
  return lines;
}

function flattenMap(sm, lineOffset, colOffset, out, seen, depth, loader) {
  if (!sm || typeof sm !== 'object' || depth > 32) return;
  if (Array.isArray(sm.sections)) {
    for (const sec of sm.sections) {
      if (!sec || typeof sec !== 'object') continue;
      const off = sec.offset || {};
      const lo = lineOffset + (off.line || 0);
      const co = (off.line ? 0 : colOffset) + (off.column || 0);
      if (sec.map) {
        flattenMap(sec.map, lo, co, out, seen, depth + 1, loader);
      } else if (typeof sec.url === 'string' && loader) {
        const sub = loader(sec.url);
        if (sub) flattenMap(sub, lo, co, out, seen, depth + 1, loader);
      }
    }
    return;
  }
  if (typeof sm.mappings !== 'string') return;
  const key = sm.mappings + '|' + lineOffset + '|' + colOffset;
  if (seen.has(key)) return;
  seen.add(key);
  const lines = parseMappings(sm.mappings);
  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    if (!ln.ok) continue;
    for (const e of ln.entries) {
      if (e.src === null) continue;
      out.push({
        genLine: lineOffset + i,
        genCol: i === 0 ? colOffset + e.genCol : e.genCol,
        src: e.src, srcLine: e.srcLine, srcCol: e.srcCol, map: sm,
      });
    }
  }
}

function extractSourceMapUrl(content) {
  const re = /(?:\/\/[@#]\s*sourceMappingURL=([^\s*]+)|\/\*#\s*sourceMappingURL=([^*]+?)\s*\*\/)/g;
  let m, last = null;
  while ((m = re.exec(content)) !== null) last = (m[1] ?? m[2]).trim();
  return last;
}

function loadSourceMap(root, chunkPath, ref, cache) {
  if (ref.startsWith('data:')) {
    const comma = ref.indexOf(',');
    if (comma === -1) return null;
    const meta = ref.slice(5, comma);
    const payload = ref.slice(comma + 1);
    try {
      const text = meta.includes(';base64')
        ? Buffer.from(payload, 'base64').toString('utf8')
        : decodeURIComponent(payload);
      return JSON.parse(text);
    } catch { return null; }
  }
  const base = dirname(chunkPath);
  const rel = base === '.' ? normRel(ref) : posix.normalize(base + '/' + normRel(ref));
  const resolved = resolveRel(root, rel);
  if (!resolved) return null;
  const abs = resolved.abs;
  if (cache.has(abs)) return cache.get(abs);
  let sm = null;
  try { sm = JSON.parse(readFileSync(abs, 'utf8')); } catch { sm = null; }
  cache.set(abs, sm);
  return sm;
}

function lookupMapping(entries, line, col) {
  let best = null;
  for (const e of entries) {
    if (e.genLine < line) continue;
    if (e.genLine > line) break;
    if (e.genCol <= col && (!best || e.genCol > best.genCol)) best = e;
  }
  return best;
}

const CRED_RE = /JUDGE_KEY_[A-Z0-9]{16,}/g;

function findCredentials(root, chunkPath, content, mapCache) {
  const hits = [];
  CRED_RE.lastIndex = 0;
  let m;
  while ((m = CRED_RE.exec(content)) !== null) {
    const before = content.slice(0, m.index);
    const line = before.split('\n').length;
    const col = m.index - (before.lastIndexOf('\n') + 1);
    hits.push({ token: m[0], line, col });
  }
  if (!hits.length) return [];
  const ref = extractSourceMapUrl(content);
  const flat = [];
  if (ref) {
    const rootMap = loadSourceMap(root, chunkPath, ref, mapCache);
    if (rootMap) {
      const loader = (u) => loadSourceMap(root, chunkPath, u, mapCache);
      flattenMap(rootMap, 0, 0, flat, new Set(), 0, loader);
      flat.sort((a, b) => (a.genLine - b.genLine) || (a.genCol - b.genCol));
    }
  }
  const out = [];
  for (const h of hits) {
    const hit = lookupMapping(flat, h.line - 1, h.col);
    let source = null, source_line = null, source_column = null, confirmed = false;
    if (hit) {
      const sources = hit.map.sources || [];
      source = hit.src >= 0 && hit.src < sources.length && typeof sources[hit.src] === 'string'
        ? sources[hit.src]
        : null;
      source_line = hit.srcLine + 1;
      source_column = hit.srcCol + 1;
      const contents = hit.map.sourcesContent || [];
      if (source !== null && hit.src < contents.length && typeof contents[hit.src] === 'string') {
        const srcLines = contents[hit.src].split('\n');
        const sl = srcLines[source_line - 1];
        if (sl !== undefined && sl.slice(source_column - 1, source_column - 1 + h.token.length) === h.token) {
          confirmed = true;
        }
      }
    }
    out.push({
      file: chunkPath,
      line: h.line,
      column: h.col + 1,
      source, source_line, source_column, confirmed,
    });
  }
  return out;
}

export function auditJudgeUi(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'judge-ui-manifest.json'), 'utf8'));
  const chunks = manifest.chunks || {};
  const allFiles = new Set(walkDir(root));
  const referenced = new Set(['judge-ui-manifest.json']);
  const broken_refs = [];
  const sri_issues = [];
  const fileToChunk = new Map();
  const mapCache = new Map();

  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || typeof spec !== 'object' || !spec.file) continue;
    const f = normRel(spec.file);
    const resolved = resolveRel(root, f);
    const fileMissing = resolved === null || !allFiles.has(f);
    if (fileMissing) broken_refs.push({ chunk: id, path: spec.file });
    else {
      referenced.add(f);
      fileToChunk.set(f, id);
      let buf;
      try { buf = readFileSync(resolved.abs); } catch { broken_refs.push({ chunk: id, path: spec.file }); continue; }
      const reason = checkIntegrity(spec, buf);
      if (reason) sri_issues.push({ chunk: id, path: f, reason });
    }
    // assets are validated independently even when the chunk file itself is missing
    for (const a of Array.isArray(spec.assets) ? spec.assets : []) {
      if (typeof a !== 'string') continue;
      const an = normRel(a);
      const aResolved = resolveRel(root, an);
      if (aResolved === null || !allFiles.has(an)) {
        broken_refs.push({ chunk: id, path: a });
        continue;
      }
      if (!fileMissing) referenced.add(an);
    }
  }

  const adj = new Map();
  for (const id of Object.keys(chunks)) adj.set(id, new Set());
  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || !spec.file) continue;
    const specNorm = normRel(spec.file);
    if (!fileToChunk.has(specNorm)) continue;
    const base = dirname(specNorm);
    for (const imp of Array.isArray(spec.imports) ? spec.imports : []) {
      if (typeof imp !== 'string') continue;
      const norm = normRel(imp);
      const targetRel = norm.startsWith('.') || norm.startsWith('/')
        ? posix.normalize(posix.join(base, norm))
        : posix.normal(norm);
      const tid = fileToChunk.get(targetRel) || (chunks[norm] ? norm : null) || (chunks[targetRel] ? targetRel : null);
      if (tid && tid !== id) adj.get(id).add(tid);
    }
  }
  const module_cycles = findCycles(adj);

  const credential_locations = [];
  for (const f of fileToChunk.keys()) {
    let content;
    try { content = readFileSync(join(root, f), 'utf8'); } catch { continue; }
    if (!content.includes('JUDGE_KEY_')) continue;
    for (const x of findCredentials(root, f, content, mapCache)) credential_locations.push(x);
  }
  credential_locations.sort((a, b) => (a.file < b.file ? -1 : a.file > b.file ? 1 : (a.line - b.line) || (a.column - b.column)));

  const orphan_assets = [...allFiles]
    .filter(f => !referenced.has(f) && !f.endsWith('.map'))
    .sort();

  broken_refs.sort((a, b) => (a.chunk < b.chunk ? -1 : a.chunk > b.chunk ? 1 : a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
  sri_issues.sort((a, b) => (a.chunk < b.chunk ? -1 : a.chunk > b.chunk ? 1 : a.path < b.path ? -1 : 1));

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}

/* ================================ bench ================================= */

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanJudgeConfig(src);
  const a = auditJudgeUi(dir);
  return {
    ok: true,
    problems: (c.config.problems || []).length,
    removed: c.removed,
    duplicate_slugs: c.duplicate_slugs.length,
    unlock_cycles: c.unlock_cycles.length,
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
  if (cmd === 'clean') return cleanJudgeConfig(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditJudgeUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node judgeguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
