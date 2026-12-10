import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const TRACKS = new Set(['EXEMPT', 'EXPEDITED', 'FULL_BOARD', 'AMENDMENT', 'ANNUAL']);
const ARCHIVE_LEVELS = new Set(['public-meta', 'campus-only', 'sealed-10y']);
const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

function hasControlOrZeroWidth(s) {
  for (let i = 0; i < s.length; i += 1) {
    const c = s.charCodeAt(i);
    if (c <= 0x1f || c === 0x7f || c === 0x200b || c === 0x200c || c === 0x200d ||
        (c >= 0x200e && c <= 0x200f) || c === 0x2028 || c === 0x2029 || c === 0xfeff) return true;
  }
  return false;
}
function hasHeaderBadChar(s) {
  for (let i = 0; i < s.length; i += 1) {
    const c = s.charCodeAt(i);
    if (c <= 0x1f || c === 0x7f) return true;
  }
  return false;
}

// ---------------------------------------------------------------------------
// Endpoint safety: differentiated policies for hook / doc URLs
// ---------------------------------------------------------------------------

function decodePercentOnce(s) {
  try {
    return decodeURIComponent(s);
  } catch {
    return s.replace(/%([0-9a-fA-F]{2})/g, (_m, h) => String.fromCharCode(parseInt(h, 16)));
  }
}

function deepPercentDecode(s) {
  let cur = String(s);
  for (let i = 0; i < 12; i += 1) {
    const next = decodePercentOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function pathSegmentHasTraversal(pathPart) {
  const decoded = deepPercentDecode(pathPart);
  if (decoded.includes('\\') || decoded.includes('//')) return true;
  return decoded.split(/[\\/]/).some((seg) => seg === '.' || seg === '..');
}

// Safe in-site path: single leading slash, no protocol-relative //, no raw
// backslash / control / zero-width, and no decoded . / .. traversal segment.
export function isSafeSitePath(s) {
  if (typeof s !== 'string' || s.length === 0) return false;
  if (hasControlOrZeroWidth(s)) return false;
  if (!s.startsWith('/') || s.startsWith('//')) return false;
  if (s.includes('\\') || s.includes('//')) return false;
  const cut = s.search(/[?#]/);
  const pathPart = cut >= 0 ? s.slice(0, cut) : s;
  return !pathSegmentHasTraversal(pathPart);
}

function numericLiteralPart(p) {
  if (/^0[xX][0-9a-fA-F]+$/.test(p)) return Number.parseInt(p, 16);
  if (/^0[0-7]+$/.test(p)) return Number.parseInt(p, 8);
  if (/^\d+$/.test(p)) return Number.parseInt(p, 10);
  return null;
}

// Returns { value } for a numeric IPv4-shaped host (inet_aton deformations),
// { malformed: true } for an IP-shaped but invalid host, or null for a DNS name.
function parseIpv4Host(host) {
  const h = host.replace(/\.$/, '');
  const parts = h.split('.');
  if (parts.length < 1 || parts.length > 4) return null;
  const nums = [];
  for (const p of parts) {
    if (p === '') return { malformed: true };
    const n = numericLiteralPart(p);
    if (n === null) return null;
    if (!Number.isSafeInteger(n) || n < 0) return { malformed: true };
    nums.push(n);
  }
  let value;
  if (parts.length === 1) {
    if (nums[0] > 0xffffffff) return { malformed: true };
    value = nums[0] >>> 0;
  } else if (parts.length === 2) {
    if (nums[0] > 0xff || nums[1] > 0xffffff) return { malformed: true };
    value = (nums[0] * 0x1000000 + nums[1]) >>> 0;
  } else if (parts.length === 3) {
    if (nums[0] > 0xff || nums[1] > 0xff || nums[2] > 0xffff) return { malformed: true };
    value = (nums[0] * 0x1000000 + nums[1] * 0x10000 + nums[2]) >>> 0;
  } else {
    if (nums.some((n) => n > 0xff)) return { malformed: true };
    value = (nums[0] * 0x1000000 + nums[1] * 0x10000 + nums[2] * 0x100 + nums[3]) >>> 0;
  }
  return { value };
}

const IPV4_BLOCK_RANGES = [
  [0xff000000, 0x00000000], // 0.0.0.0/8   zero network
  [0xff000000, 0x0a000000], // 10.0.0.0/8  private
  [0xffc00000, 0x64400000], // 100.64.0.0/10 CGNAT
  [0xff000000, 0x7f000000], // 127.0.0.0/8 loopback
  [0xffff0000, 0xa9fe0000], // 169.254.0.0/16 link-local
  [0xfff00000, 0xac100000], // 172.16.0.0/12 private
  [0xffffff00, 0xc0000000], // 192.0.0.0/24 IETF assignments
  [0xffffff00, 0xc0000200], // 192.0.2.0/24 TEST-NET-1
  [0xffff0000, 0xc0a80000], // 192.168.0.0/16 private
  [0xfffe0000, 0xc6120000], // 198.18.0.0/15 benchmarking
  [0xffffff00, 0xc6336400], // 198.51.100.0/24 TEST-NET-2
  [0xffffff00, 0xcb007100], // 203.0.113.0/24 TEST-NET-3
  [0xffffff00, 0xc0586300], // 192.88.99.0/24 6to4 relay anycast
  [0xf0000000, 0xe0000000], // 224.0.0.0/4 multicast
  [0xf0000000, 0xf0000000], // 240.0.0.0/4 reserved
];

export function isPublicIpv4(value) {
  const v = value >>> 0;
  return !IPV4_BLOCK_RANGES.some(([mask, target]) => ((v & mask) >>> 0) === target);
}

function parseHextet(g) {
  if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
  return Number.parseInt(g, 16);
}

// Parses an IPv6 literal (without brackets), supporting embedded IPv4 and
// compressed notation. Returns eight hextets or null when malformed.
function parseIpv6(raw) {
  let s = String(raw);
  const pct = s.indexOf('%');
  if (pct >= 0) s = s.slice(0, pct); // strip zone identifier
  const lastColon = s.lastIndexOf(':');
  const tail = lastColon >= 0 ? s.slice(lastColon + 1) : '';
  if (tail.includes('.')) {
    const v4 = parseIpv4Host(tail);
    if (!v4 || v4.malformed) return null;
    const value = v4.value >>> 0;
    s = `${s.slice(0, lastColon + 1)}${((value >>> 16) & 0xffff).toString(16)}:${(value & 0xffff).toString(16)}`;
  }
  const dd = s.indexOf('::');
  if (dd >= 0) {
    if (s.indexOf('::', dd + 2) >= 0) return null;
    const head = s.slice(0, dd);
    const body = s.slice(dd + 2);
    const h = head ? head.split(':') : [];
    const b = body ? body.split(':') : [];
    const fill = 8 - h.length - b.length;
    if (fill < 0) return null;
    const groups = [...h, ...new Array(fill).fill('0'), ...b];
    if (groups.length !== 8) return null;
    return groups.map(parseHextet);
  }
  const groups = s.split(':');
  if (groups.length !== 8) return null;
  return groups.map(parseHextet);
}

export function isPublicIpv6(raw) {
  const g = parseIpv6(raw);
  if (!g || g.some((x) => x === null)) return false;
  const [h0, h1, h2, h3, h4, h5, h6, h7] = g;
  if (g.every((x) => x === 0)) return false; // unspecified ::
  if (h0 === 0 && h1 === 0 && h2 === 0 && h3 === 0 && h4 === 0 && h5 === 0 && h6 === 0 && h7 === 1) return false; // ::1
  if ((h0 & 0xff00) === 0xff00) return false; // ff00::/8 multicast
  if ((h0 & 0xffc0) === 0xfe80) return false; // fe80::/10 link-local
  if ((h0 & 0xfe00) === 0xfc00) return false; // fc00::/7 unique local
  if (h0 === 0x2001 && h1 === 0x0db8) return false; // 2001:db8::/32 documentation
  if (h0 === 0x0100 && h1 === 0 && h2 === 0 && h3 === 0 && h4 === 0 && h5 === 0) return false; // 100::/64 discard
  const v4Of = (hi, lo) => ((hi * 0x10000 + lo) >>> 0);
  if (h0 === 0 && h1 === 0 && h2 === 0 && h3 === 0 && h4 === 0 && h5 === 0xffff) {
    return isPublicIpv4(v4Of(h6, h7)); // ::ffff:a.b.c.d mapped
  }
  if (h0 === 0 && h1 === 0 && h2 === 0 && h3 === 0 && h4 === 0 && h5 === 0) {
    return isPublicIpv4(v4Of(h6, h7)); // IPv4-compatible ::a.b.c.d
  }
  if (h0 === 0x0064 && h1 === 0xff9b && h2 === 0 && h3 === 0 && h4 === 0 && h5 === 0) {
    return isPublicIpv4(v4Of(h6, h7)); // 64:ff9b::/96 NAT64
  }
  if (h0 === 0x0064 && h1 === 0xff9b && h2 === 0x0001) return false; // 64:ff9b:1::/48 local-use NAT64
  if (h0 === 0x2002) return isPublicIpv4(v4Of(h1, h2)); // 2002::/16 6to4
  if (h0 === 0x2001 && h1 === 0x0000) return isPublicIpv4(v4Of(h2, h3)); // 2001:0000::/32 Teredo
  return true;
}

function leadingQuadPrefix(host) {
  const labels = host.replace(/\.$/, '').split('.');
  if (labels.length < 4) return null;
  const four = labels.slice(0, 4);
  const nums = four.map(numericLiteralPart);
  if (nums.some((n) => n === null || n > 0xff)) return null;
  return (nums[0] * 0x1000000 + nums[1] * 0x10000 + nums[2] * 0x100 + nums[3]) >>> 0;
}

function isSafePublicHost(host) {
  if (typeof host !== 'string' || host.length === 0) return false;
  const whole = parseIpv4Host(host);
  if (whole) return 'malformed' in whole ? false : isPublicIpv4(whole.value);
  const quad = leadingQuadPrefix(host);
  if (quad !== null) return isPublicIpv4(quad); // 127.0.0.1.nip.io style
  const h = host.toLowerCase().replace(/\.$/, '');
  if (h === 'localhost' || h.endsWith('.localhost')) return false;
  if (h === 'local' || h.endsWith('.local')) return false;
  if (h === 'internal' || h.endsWith('.internal')) return false;
  if (h === 'home.arpa' || h.endsWith('.home.arpa')) return false;
  const labels = h.split('.');
  if (labels.some((l) => l.length === 0 || l.length > 63)) return false;
  if (!/^[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?(?:\.[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?)*$/.test(h)) return false;
  return true;
}

// Strict safe public https URL: exact (case-insensitive) https scheme, no
// credentials, public host (IP deformations / IPv6 transitions classified),
// and no encoded or raw path traversal segments.
export function isSafeHttpsUrl(s) {
  if (typeof s !== 'string' || s.length === 0) return false;
  if (hasControlOrZeroWidth(s)) return false;
  const scheme = /^https:\/\//i.exec(s);
  if (!scheme) return false;
  const rest = s.slice(scheme[0].length);
  const cut = rest.search(/[/?#]/);
  const authority = cut >= 0 ? rest.slice(0, cut) : rest;
  const tail = cut >= 0 ? rest.slice(cut) : '';
  if (!authority) return false;
  if (authority.includes('@')) return false; // embedded credentials
  let host;
  if (authority[0] === '[') {
    const close = authority.indexOf(']');
    if (close < 0) return false;
    host = authority.slice(1, close);
    const after = authority.slice(close + 1);
    if (after) {
      if (!after.startsWith(':') || !/^\d+$/.test(after.slice(1)) || Number(after.slice(1)) > 65535) return false;
    }
    if (!isPublicIpv6(host)) return false;
  } else {
    const colons = (authority.match(/:/g) || []).length;
    if (colons > 1) return false; // bare IPv6 / malformed
    if (colons === 1) {
      const [h, p] = authority.split(':');
      if (!/^\d+$/.test(p) || Number(p) > 65535) return false;
      host = h;
    } else {
      host = authority;
    }
    if (!isSafePublicHost(host)) return false;
  }
  const pathPart = tail.split(/[?#]/)[0] || '/';
  return !pathSegmentHasTraversal(pathPart);
}

// Document entries accept either a safe in-site path or a safe public https URL.
export function isSafeDocEndpoint(s) {
  return isSafeSitePath(s) || isSafeHttpsUrl(s);
}

// ---------------------------------------------------------------------------
// HTML purification for consent / risk statements
// ---------------------------------------------------------------------------

const HTML_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…', laquo: '«', raquo: '»',
  ldquo: '“', rdquo: '”', lsquo: '‘', rsquo: '’', ndash: '–', mdash: '—',
  times: '×', divide: '÷', deg: '°', cent: '¢', pound: '£', yen: '¥',
  euro: '€', frac12: '½', frac14: '¼', frac34: '¾', para: '¶', sect: '§',
  bull: '•', middot: '·', ensp: ' ', emsp: ' ', thinsp: ' ', shy: '',
};

function decodeHtmlEntitiesOnce(s) {
  return s.replace(/&(#x[0-9a-fA-F]{1,8}|#\d{1,8}|[a-zA-Z][a-zA-Z0-9]{1,15});/g, (m, ent) => {
    if (ent[0] === '#') {
      const hex = ent[1] === 'x' || ent[1] === 'X';
      const code = Number.parseInt(hex ? ent.slice(2) : ent.slice(1), hex ? 16 : 10);
      if (!Number.isFinite(code) || code > 0x10ffff || (code >= 0xd800 && code <= 0xdfff)) return m;
      try { return String.fromCodePoint(code); } catch { return m; }
    }
    const named = HTML_ENTITIES[ent.toLowerCase()];
    return named === undefined ? m : named;
  });
}

// Repeatedly decode every entity layer until the string reaches a fixed point.
function deepDecodeHtml(s) {
  let cur = String(s);
  for (let i = 0; i < 12; i += 1) {
    const next = decodeHtmlEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const HTML_WHITELIST = new Set([
  'p', 'br', 'hr', 'b', 'i', 'u', 's', 'del', 'ins', 'strong', 'em', 'sub', 'sup',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'blockquote', 'pre', 'code', 'span', 'div', 'a', 'img', 'table', 'thead', 'tbody',
  'tfoot', 'tr', 'th', 'td', 'caption', 'colgroup', 'col', 'figure', 'figcaption',
  'abbr', 'q', 'cite', 'mark', 'small', 'kbd', 'samp', 'var', 'time', 'address',
]);
const HTML_DROP_SUBTREE = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'input', 'button',
  'select', 'textarea', 'option', 'optgroup', 'link', 'meta', 'base', 'title', 'head',
  'body', 'html', 'svg', 'math', 'noscript', 'template', 'canvas', 'audio', 'video',
  'source', 'track', 'picture', 'portal', 'slot', 'dialog', 'details',
]);
const HTML_VOID = new Set(['br', 'hr', 'img', 'col', 'input', 'meta', 'link', 'area', 'base', 'wbr', 'source', 'track']);
const HTML_GLOBAL_ATTRS = new Set([
  'id', 'class', 'title', 'lang', 'dir', 'align', 'valign', 'width', 'height',
  'colspan', 'rowspan', 'alt', 'scope', 'start', 'type', 'value',
]);

function escapeHtmlText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttr(s) {
  return escapeHtmlText(s).replace(/"/g, '&quot;');
}

function parseHtmlAttrs(str) {
  const attrs = [];
  let i = 0;
  while (i < str.length) {
    while (i < str.length && /\s/.test(str[i])) i += 1;
    if (i >= str.length) break;
    if (str[i] === '/') { i += 1; continue; }
    const nameStart = i;
    while (i < str.length && !/[\s=]/.test(str[i])) i += 1;
    const name = str.slice(nameStart, i).toLowerCase();
    let value = '';
    let hasValue = false;
    while (i < str.length && /\s/.test(str[i])) i += 1;
    if (str[i] === '=') {
      hasValue = true;
      i += 1;
      while (i < str.length && /\s/.test(str[i])) i += 1;
      if (str[i] === '"' || str[i] === "'") {
        const q = str[i];
        i += 1;
        const vs = i;
        while (i < str.length && str[i] !== q) i += 1;
        value = str.slice(vs, i);
        if (str[i] === q) i += 1;
      } else {
        const vs = i;
        while (i < str.length && !/\s/.test(str[i])) i += 1;
        value = str.slice(vs, i);
      }
    }
    if (name) attrs.push({ name, value, hasValue });
  }
  return attrs;
}

function parseHtmlTag(inner) {
  const m = /^\s*(\/)?\s*([a-zA-Z][a-zA-Z0-9-]*)/.exec(inner);
  if (!m) return null;
  const name = m[2].toLowerCase();
  const attrStr = inner.slice(m[0].length);
  const selfClose = /\/\s*$/.test(attrStr) || HTML_VOID.has(name);
  return { type: 'tag', name, closing: Boolean(m[1]), attrs: parseHtmlAttrs(attrStr), selfClose };
}

function tokenizeHtml(s) {
  const tokens = [];
  const n = s.length;
  let i = 0;
  let textStart = 0;
  const pushText = (end) => { if (end > textStart) tokens.push({ type: 'text', value: s.slice(textStart, end) }); };
  const tagStarts = () => {
    const c = s[i + 1];
    if (c === '/') return /[a-zA-Z]/.test(s[i + 2] || '');
    return /[a-zA-Z]/.test(c || '');
  };
  while (i < n) {
    if (s[i] !== '<' || !tagStarts()) { i += 1; continue; }
    let j = i + 1;
    let quote = null;
    while (j < n) {
      const c = s[j];
      if (quote) { if (c === quote) quote = null; }
      else if (c === '"' || c === "'") quote = c;
      else if (c === '>') break;
      j += 1;
    }
    if (j >= n) break; // unterminated tag: remainder stays text
    const tok = parseHtmlTag(s.slice(i + 1, j));
    if (!tok) { i += 1; continue; }
    pushText(i);
    tokens.push(tok);
    textStart = j + 1;
    i = j + 1;
  }
  if (textStart < n) tokens.push({ type: 'text', value: s.slice(textStart) });
  return tokens;
}

const ANCHOR_RE = /^#[\w.-]+$/;

function filterHtmlAttrs(tagName, attrs) {
  const kept = [];
  for (const a of attrs) {
    const n = a.name;
    if (n.startsWith('on')) continue; // event handler
    if (n === 'style') continue; // inline style injection
    if (n === 'href') {
      if (tagName !== 'a') continue;
      const v = a.value;
      if (ANCHOR_RE.test(v) || isSafeDocEndpoint(v)) kept.push([n, v]);
      // invalid href: drop the attribute but keep the anchor element
      continue;
    }
    if (n === 'src') {
      if (tagName !== 'img') continue;
      if (!isSafeDocEndpoint(a.value)) return null; // drop whole unsafe image
      kept.push([n, a.value]);
      continue;
    }
    if (HTML_GLOBAL_ATTRS.has(n)) kept.push([n, a.value]);
  }
  return kept;
}

export function sanitizeHtml(input) {
  if (typeof input !== 'string') return '';
  let s = deepDecodeHtml(input);
  // Strip comments, CDATA sections, processing instructions and declarations.
  s = s.replace(/<!--[\s\S]*?-->/g, '').replace(/<!--[\s\S]*$/g, '');
  s = s.replace(/<!\[CDATA\[[\s\S]*?\]\]>/g, '').replace(/<!\[CDATA\[[\s\S]*$/g, '');
  s = s.replace(/<\?[\s\S]*?\?>/g, '').replace(/<\?[\s\S]*$/g, '');
  s = s.replace(/<![^>]*>/g, '');
  const tokens = tokenizeHtml(s);
  let out = '';
  const killStack = []; // dangerous subtrees currently discarded
  for (const tok of tokens) {
    if (killStack.length > 0) {
      if (tok.type === 'tag') {
        const top = killStack[killStack.length - 1];
        if (!tok.closing && tok.name === top && !tok.selfClose) killStack.push(tok.name);
        else if (tok.closing && tok.name === top) killStack.pop();
      }
      continue;
    }
    if (tok.type === 'text') {
      out += escapeHtmlText(tok.value);
      continue;
    }
    if (tok.closing) {
      if (HTML_WHITELIST.has(tok.name)) out += `</${tok.name}>`;
      continue;
    }
    if (HTML_DROP_SUBTREE.has(tok.name)) {
      if (!HTML_VOID.has(tok.name)) killStack.push(tok.name);
      continue;
    }
    if (!HTML_WHITELIST.has(tok.name)) continue;
    const attrs = filterHtmlAttrs(tok.name, tok.attrs);
    if (attrs === null) continue;
    out += `<${tok.name}`;
    for (const [n, v] of attrs) out += ` ${n}="${escapeHtmlAttr(v)}"`;
    out += '>';
  }
  return out;
}

// ---------------------------------------------------------------------------
// Print CSS purification
// ---------------------------------------------------------------------------

function decodeCssEscapes(s) {
  return s
    .replace(/\\([0-9a-fA-F]{1,6})[ \t\n\r\f]?/g, (m, hex) => {
      const cp = Number.parseInt(hex, 16);
      return cp > 0x10ffff ? m : String.fromCodePoint(cp);
    })
    .replace(/\\([\s\S])/g, '$1');
}

function cssDeclarationSafe(decl) {
  const t = decl.trim();
  if (!t) return false;
  const colon = t.indexOf(':');
  if (colon <= 0) return false;
  const prop = t.slice(0, colon).trim().toLowerCase();
  const val = t.slice(colon + 1);
  const low = val.toLowerCase();
  if (prop === 'behavior' || prop === '-moz-binding' || prop === 'binding') return false;
  if (/expression\s*\(/.test(low)) return false;
  if (/url\s*\(/.test(low)) return false;
  if (/image-set\s*\(/.test(low)) return false;
  if (/behavior/.test(low) || /moz-binding/.test(low)) return false;
  if (/javascript\s*:|vbscript\s*:|data:text\/html/.test(low)) return false;
  if (/[<>]/.test(t) || hasHeaderBadChar(t)) return false;
  return true;
}

export function sanitizePrintCss(input) {
  let s = String(input == null ? '' : input);
  s = s.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/\/\*[\s\S]*$/g, ' ');
  s = decodeCssEscapes(s);
  s = s.replace(/@import\b[^;{}]*;?/gi, ' ');
  const parts = [];
  let flat = [];
  const flushFlat = () => {
    if (flat.length) {
      const decls = flat.map((d) => d.trim()).filter(cssDeclarationSafe);
      if (decls.length) parts.push(decls.join('; '));
      flat = [];
    }
  };
  const blockRe = /([^{}]+)\{([^{}]*)\}/g;
  let m;
  let last = 0;
  while ((m = blockRe.exec(s)) !== null) {
    flat.push(...s.slice(last, m.index).split(';'));
    flushFlat();
    const prelude = m[1].trim();
    const body = m[2].split(';').filter(cssDeclarationSafe).map((d) => d.trim());
    if (prelude && !/^@(import|charset)\b/i.test(prelude) && body.length) {
      parts.push(`${prelude} { ${body.join('; ')} }`);
    }
    last = blockRe.lastIndex;
  }
  flat.push(...s.slice(last).split(';'));
  flushFlat();
  return parts.join(' ');
}

// ---------------------------------------------------------------------------
// Form policy walk
// ---------------------------------------------------------------------------

function processTracks(val, rem) {
  if (!Array.isArray(val)) return walk(val, rem);
  const kept = [];
  const seen = new Set();
  for (const t of val) {
    if (typeof t !== 'string') { rem.tracks += 1; continue; }
    const norm = t.trim().toUpperCase();
    if (!TRACKS.has(norm)) { rem.tracks += 1; continue; }
    if (seen.has(norm)) continue; // order-preserving dedup, not counted
    seen.add(norm);
    kept.push(norm);
  }
  return kept;
}

function processHeaders(val, rem) {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return walk(val, rem);
  const candidates = [];
  for (const k of Object.getOwnPropertyNames(val)) {
    if (RESERVED_KEYS.has(k)) { rem.keys += 1; continue; }
    const v = val[k];
    if (typeof v !== 'string' || hasHeaderBadChar(k) || hasHeaderBadChar(v)) {
      rem.headers += 1;
      continue;
    }
    candidates.push({ key: k, value: v, lower: k.toLowerCase() });
  }
  const groups = new Map();
  for (const c of candidates) {
    if (!groups.has(c.lower)) groups.set(c.lower, []);
    groups.get(c.lower).push(c);
  }
  const out = {};
  for (const group of groups.values()) {
    if (group.length > 1) { rem.headers += group.length; continue; } // all casings removed
    out[group[0].key] = group[0].value;
  }
  return out;
}

function walk(v, rem) {
  if (Array.isArray(v)) return v.map((x) => walk(x, rem));
  if (v === null || typeof v !== 'object') return v;
  const out = {};
  for (const k of Object.getOwnPropertyNames(v)) {
    if (RESERVED_KEYS.has(k)) { rem.keys += 1; continue; }
    const val = v[k];
    if (k === 'auditHookUrl') {
      if (typeof val === 'string' && isSafeHttpsUrl(val)) out[k] = val;
      else rem.addresses += 1;
    } else if (k === 'consentDocUrl' || k === 'committeeGuideUrl') {
      if (typeof val === 'string' && isSafeDocEndpoint(val)) out[k] = val;
      else rem.addresses += 1;
    } else if (k === 'reviewTracks') {
      out[k] = processTracks(val, rem);
    } else if (k === 'archiveLevel') {
      if (typeof val === 'string') {
        const norm = val.trim().toLowerCase();
        if (ARCHIVE_LEVELS.has(norm)) out[k] = norm;
        else rem.policies += 1;
      } else {
        rem.policies += 1;
      }
    } else if (k === 'portalHeaders') {
      out[k] = processHeaders(val, rem);
    } else if (k === 'consentTextHtml' || k === 'riskStatementHtml') {
      out[k] = typeof val === 'string' ? sanitizeHtml(val) : walk(val, rem);
    } else if (k === 'reviewPrintCss') {
      out[k] = typeof val === 'string' ? sanitizePrintCss(val) : walk(val, rem);
    } else {
      out[k] = walk(val, rem);
    }
  }
  return out;
}

function normalizeProtocolNo(raw) {
  if (typeof raw !== 'string' && typeof raw !== 'number') return '';
  return String(raw).trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function cmpStringArrays(a, b) {
  const len = Math.min(a.length, b.length);
  for (let i = 0; i < len; i += 1) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return a.length - b.length;
}

// Enumerate every directed simple cycle, canonicalised by rotating to the
// lexicographically smallest node and closing the ring as [a, ..., a].
function enumerateSimpleCycles(nodes, adjacency) {
  const sorted = [...nodes].sort();
  const cycles = [];
  for (const start of sorted) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (cur) => {
      const nexts = [...(adjacency.get(cur) || [])].sort();
      for (const next of nexts) {
        if (next === start) {
          cycles.push([...path, start]);
        } else if (!onPath.has(next) && next >= start) {
          onPath.add(next);
          path.push(next);
          dfs(next);
          path.pop();
          onPath.delete(next);
        }
      }
    };
    dfs(start);
  }
  return cycles;
}

function buildFacultyTopology(forms) {
  const dupByFaculty = new Map(); // fc -> Map(norm -> Map(formId -> true))
  const graphByFaculty = new Map(); // fc -> Map(id -> Set(targetId))
  const idsByFaculty = new Map(); // fc -> Set(id)
  forms.forEach((form, index) => {
    if (!form || typeof form !== 'object') return;
    const fc = typeof form.facultyCode === 'string' ? form.facultyCode : null;
    if (fc === null) return;
    const formId = form.id != null ? String(form.id) : `form-${index}`;
    if (!dupByFaculty.has(fc)) dupByFaculty.set(fc, new Map());
    const protoMap = dupByFaculty.get(fc);
    for (const item of Array.isArray(form.agendaItems) ? form.agendaItems : []) {
      if (!item || typeof item !== 'object') continue;
      const norm = normalizeProtocolNo(item.protocolNo);
      if (!norm) continue;
      if (!protoMap.has(norm)) protoMap.set(norm, new Map());
      protoMap.get(norm).set(formId, true);
    }
    if (!idsByFaculty.has(fc)) idsByFaculty.set(fc, new Set());
    idsByFaculty.get(fc).add(formId);
    if (!graphByFaculty.has(fc)) graphByFaculty.set(fc, new Map());
    const graph = graphByFaculty.get(fc);
    graph.set(formId, new Set());
    const targets = Array.isArray(form.escalateTo) ? form.escalateTo : (form.escalateTo != null ? [form.escalateTo] : []);
    for (const t of targets) {
      if (typeof t === 'string' || typeof t === 'number') graph.get(formId).add(String(t));
    }
  });

  const duplicate_protocols = [];
  for (const [fc, protoMap] of dupByFaculty) {
    for (const [protocolNo, idSet] of protoMap) {
      if (idSet.size >= 2) {
        duplicate_protocols.push({ facultyCode: fc, protocolNo, forms: [...idSet.keys()].sort() });
      }
    }
  }
  duplicate_protocols.sort((a, b) => (a.facultyCode < b.facultyCode ? -1 : a.facultyCode > b.facultyCode ? 1 : a.protocolNo < b.protocolNo ? -1 : a.protocolNo > b.protocolNo ? 1 : 0));

  const review_cycles = [];
  for (const [fc, graph] of graphByFaculty) {
    const known = idsByFaculty.get(fc);
    const adj = new Map();
    const nodes = new Set();
    for (const [id, targets] of graph) {
      nodes.add(id);
      const edges = new Set();
      for (const t of targets) {
        if (known.has(t)) { edges.add(t); nodes.add(t); }
      }
      adj.set(id, edges);
    }
    for (const cycle of enumerateSimpleCycles(nodes, adj)) {
      review_cycles.push({ facultyCode: fc, cycle });
    }
  }
  review_cycles.sort((a, b) => {
    if (a.facultyCode !== b.facultyCode) return a.facultyCode < b.facultyCode ? -1 : 1;
    return cmpStringArrays(a.cycle, b.cycle);
  });
  return { duplicate_protocols, review_cycles };
}

export function cleanReviewForms(val) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0, tracks: 0 };
  const config = walk(val, removed);
  const forms = config && Array.isArray(config.forms) ? config.forms : [];
  const { duplicate_protocols, review_cycles } = buildFacultyTopology(forms);
  return { ok: true, config, removed, duplicate_protocols, review_cycles };
}

// ---------------------------------------------------------------------------
// Portal bundle audit
// ---------------------------------------------------------------------------

const SRI_ALGS = new Map([['sha256', 32], ['sha384', 48], ['sha512', 64]]);
const CRED_RE = /IRB_CRED_[A-Z0-9]{16,}/g;
const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map([...VLQ_ALPHABET].map((ch, i) => [ch, i]));

function toPosixRel(p) {
  return p.split(sep).join('/');
}

function walkAllFiles(root) {
  const found = [];
  const visit = (dir, prefix) => {
    let entries;
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const ent of entries) {
      const rel = prefix ? `${prefix}/${ent.name}` : ent.name;
      const abs = join(dir, ent.name);
      if (ent.isDirectory()) {
        visit(abs, rel);
      } else if (ent.isFile()) {
        found.push(rel);
      } else {
        try {
          if (statSync(abs).isFile()) found.push(rel);
        } catch { /* ignore unreadable links */ }
      }
    }
  };
  visit(root, '');
  return found.sort();
}

// Resolve a manifest-relative path and ensure it stays inside root.
function resolveInside(root, ref) {
  if (typeof ref !== 'string' || ref.length === 0) return null;
  if (ref.startsWith('/') || /^[a-zA-Z]:[\\/]/.test(ref)) return null;
  const rootResolved = resolve(root);
  const target = resolve(rootResolved, ref);
  if (target !== rootResolved && !target.startsWith(rootResolved + sep)) return null;
  return target;
}

function isStandardBase64Digest(b64, byteLen) {
  const expectedLen = Math.ceil(byteLen / 3) * 4;
  if (b64.length !== expectedLen) return false;
  if (!/^[A-Za-z0-9+/]+(?:={1,2})?$/.test(b64)) return false;
  const padding = b64.endsWith('==') ? 2 : b64.endsWith('=') ? 1 : 0;
  const expectedPadding = (3 - (byteLen % 3)) % 3;
  if (padding !== expectedPadding) return false;
  let decoded;
  try {
    decoded = Buffer.from(b64, 'base64');
  } catch {
    return false;
  }
  if (decoded.length !== byteLen) return false;
  return decoded.toString('base64') === b64; // canonical encoding only
}

// Returns one reason per invalid integrity declaration; [] means all good.
function validateIntegrity(buf, integrity) {
  if (integrity === null || integrity === undefined || integrity === '') return ['missing'];
  const decls = Array.isArray(integrity)
    ? integrity.filter((d) => typeof d === 'string')
    : String(integrity).split(/\s+/).filter(Boolean);
  if (decls.length === 0) return ['missing'];
  const reasons = [];
  for (const decl of decls) {
    const dash = decl.indexOf('-');
    if (dash <= 0) { reasons.push('malformed'); continue; }
    const alg = decl.slice(0, dash).toLowerCase();
    const b64 = decl.slice(dash + 1);
    const byteLen = SRI_ALGS.get(alg);
    if (byteLen === undefined) { reasons.push('weak_algorithm'); continue; }
    if (!isStandardBase64Digest(b64, byteLen)) { reasons.push('malformed'); continue; }
    let digest;
    try {
      digest = createHash(alg).update(buf).digest('base64');
    } catch {
      reasons.push('malformed');
      continue;
    }
    if (digest !== b64) reasons.push('mismatch');
  }
  return reasons;
}

function lineColumnAt(text, index) {
  let line = 1;
  let lastNewline = -1;
  for (let i = 0; i < index; i += 1) {
    if (text.charCodeAt(i) === 10) { line += 1; lastNewline = i; }
  }
  return { line, column: index - lastNewline };
}

function findLastSourceMappingUrl(text) {
  let best = null;
  const lineRe = /\/\/[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\s'"]+)/gi;
  let m;
  while ((m = lineRe.exec(text)) !== null) best = { index: m.index, url: m[1] };
  const blockRe = /\/\*[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([\s\S]*?)\*\//gi;
  while ((m = blockRe.exec(text)) !== null) {
    const url = m[1].trim();
    if (url) best = { index: m.index, url };
  }
  return best;
}

function posixNormalizePath(p) {
  const absolute = p.startsWith('/');
  const parts = p.split('/');
  const out = [];
  for (const part of parts) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (out.length && out[out.length - 1] !== '..') out.pop();
      else if (!absolute) out.push('..');
    } else {
      out.push(part);
    }
  }
  return (absolute ? '/' : '') + out.join('/');
}

function parseDataMap(ref, seen) {
  const m = /^data:([^,]*),([\s\S]*)$/i.exec(ref);
  if (!m) return null;
  const meta = m[1] || '';
  const payload = m[2] || '';
  const base64 = /(?:^|;)\s*base64\s*(?:;|$)/i.test(meta);
  let jsonText;
  try {
    jsonText = base64 ? Buffer.from(payload, 'base64').toString('utf8') : decodeURIComponent(payload);
  } catch {
    return null;
  }
  return parseMapJson(jsonText, null, seen);
}

function parseMapJson(text, baseDir, seen) {
  let obj;
  try {
    obj = JSON.parse(text);
  } catch {
    return null; // badly corrupt map: isolated, never throws into audit
  }
  if (!obj || typeof obj !== 'object') return null;
  return normalizeMapNode(obj, baseDir || '', seen);
}

function resolveMapRef(ref, baseDir, seen) {
  if (typeof ref !== 'string' || !ref) return null;
  if (ref.startsWith('data:')) return parseDataMap(ref, seen);
  let abs;
  if (ref.startsWith('file:')) {
    try {
      abs = fileURLToPath(ref.split(/[?#]/)[0]);
    } catch { return null; }
  } else if (/^https?:\/\//i.test(ref)) {
    return null; // offline auditor never fetches remote maps
  } else {
    let pathRef = ref.split(/[?#]/)[0]; // strip cache-busting query / fragment
    try { pathRef = decodeURIComponent(pathRef); } catch { /* keep raw */ }
    abs = pathRef.startsWith('/') ? pathRef : resolve(baseDir || process.cwd(), pathRef);
  }
  const key = `file:${abs}`;
  if (seen.has(key)) return null; // cyclic external link protection
  seen.add(key);
  let text;
  try {
    text = readFileSync(abs, 'utf8');
  } catch {
    return null;
  }
  return parseMapJson(text, dirname(abs), seen);
}

function normalizeMapNode(obj, baseDir, seen) {
  const node = {
    sources: Array.isArray(obj.sources) ? obj.sources.map((s) => String(s)) : [],
    sourcesContent: Array.isArray(obj.sourcesContent) ? obj.sourcesContent : null,
    sourceRoot: typeof obj.sourceRoot === 'string' ? obj.sourceRoot : '',
    mappings: typeof obj.mappings === 'string' ? obj.mappings : '',
    sections: null,
    baseDir,
  };
  if (Array.isArray(obj.sections)) {
    node.sections = [];
    for (const sec of obj.sections) {
      if (!sec || typeof sec !== 'object') continue;
      const offset = sec.offset && typeof sec.offset === 'object'
        ? { line: Number(sec.offset.line) || 0, column: Number(sec.offset.column) || 0 }
        : { line: 0, column: 0 };
      let mapNode = null;
      if (sec.map && typeof sec.map === 'object') mapNode = normalizeMapNode(sec.map, baseDir, seen);
      else if (typeof sec.map === 'string') mapNode = resolveMapRef(sec.map, baseDir, seen);
      if (mapNode) node.sections.push({ offset, map: mapNode });
    }
    if (node.sections.length === 0) node.sections = null;
  }
  return node;
}

function decodeVlqAt(str, pos) {
  let result = 0;
  let shift = 0;
  let p = pos;
  for (;;) {
    if (p >= str.length) return null;
    const digit = VLQ_VALUE.get(str[p]);
    if (digit === undefined) return null;
    p += 1;
    const continuation = digit & 32;
    result |= (digit & 31) << shift;
    shift += 5;
    if (!continuation) break;
  }
  const negative = result & 1;
  const value = result >>> 1;
  return { value: negative ? -value : value, next: p };
}

// Map a 1-based generated position through mappings. Returns 0-based source
// index / line / column, or null when no segment covers the position.
function mapMappings(node, line1, column1) {
  const lines = node.mappings.replace(/\s+/g, '').split(';');
  const targetLine = line1 - 1;
  const targetCol = column1 - 1;
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let answer = null;
  for (let li = 0; li <= targetLine && li < lines.length; li += 1) {
    const line = lines[li];
    let genCol = 0;
    let pos = 0;
    let best = null;
    const segments = line.split(',');
    for (const seg of segments) {
      if (!seg) continue;
      try {
        const dGen = decodeVlqAt(seg, 0);
        if (!dGen) break;
        genCol += dGen.value;
        let p = dGen.next;
        let segSrc = srcIdx;
        let segLine = origLine;
        let segCol = origCol;
        if (p < seg.length) {
          const dSrc = decodeVlqAt(seg, p); if (!dSrc) break;
          srcIdx += dSrc.value; segSrc = srcIdx; p = dSrc.next;
          if (p < seg.length) {
            const dLine = decodeVlqAt(seg, p); if (!dLine) break;
            origLine += dLine.value; segLine = origLine; p = dLine.next;
            if (p < seg.length) {
              const dCol = decodeVlqAt(seg, p); if (!dCol) break;
              origCol += dCol.value; segCol = origCol;
            }
          }
        }
        if (li === targetLine && genCol <= targetCol) {
          best = { sourceIndex: segSrc, sourceLine: segLine + 1, sourceColumn: segCol + 1 };
        }
      } catch {
        break; // isolate a corrupt segment/line
      }
    }
    if (li === targetLine) answer = best;
  }
  return answer;
}

function mapPosition(node, line1, column1) {
  if (node.sections) {
    const L = line1 - 1;
    const C = column1 - 1;
    let chosen = null;
    for (const sec of node.sections) {
      const o = sec.offset;
      if (o.line < L || (o.line === L && o.column <= C)) chosen = sec;
      else break;
    }
    if (chosen) {
      const localLine = L - chosen.offset.line + 1;
      const localCol = L === chosen.offset.line ? C - chosen.offset.column + 1 : column1;
      const mapped = mapPosition(chosen.map, localLine, localCol);
      if (mapped) return mapped; // owner already points at the owning section map
    }
  }
  const mapped = mapMappings(node, line1, column1);
  if (mapped) mapped.owner = node;
  return mapped;
}

function resolveSourceName(node, sourceIndex) {
  const src = node.sources[sourceIndex];
  if (src === undefined) return null;
  if (/^[a-z][a-z0-9+.-]*:/i.test(src) || src.startsWith('//')) return src;
  const root = node.sourceRoot || '';
  if (root && /^[a-z][a-z0-9+.-]*:/i.test(root)) {
    try {
      return new URL(src, root.endsWith('/') ? root : `${root}/`).href;
    } catch { /* fall through to logical join */ }
  }
  const combined = root ? `${root}/${src}` : src;
  return posixNormalizePath(combined);
}

function verifyInSourcesContent(node, mapped, cred) {
  if (!node.sourcesContent || mapped.sourceIndex == null) return false;
  const content = node.sourcesContent[mapped.sourceIndex];
  if (typeof content !== 'string') return false;
  const lines = content.split(/\r\n|\r|\n/);
  const lineText = lines[mapped.sourceLine - 1];
  if (typeof lineText !== 'string') return false;
  const col0 = mapped.sourceColumn - 1;
  if (lineText.slice(col0, col0 + cred.length) === cred) return true;
  const at = lineText.indexOf(cred);
  return at >= 0 && col0 >= at && col0 <= at + cred.length;
}

function locateCredentials(fileText, scriptRelPath, scriptAbsPath, root) {
  const locations = [];
  CRED_RE.lastIndex = 0;
  let match;
  const directive = findLastSourceMappingUrl(fileText);
  let mapNode = null;
  if (directive) {
    const seen = new Set();
    mapNode = resolveMapRef(directive.url, dirname(scriptAbsPath), seen);
  }
  while ((match = CRED_RE.exec(fileText)) !== null) {
    const cred = match[0];
    const pos = lineColumnAt(fileText, match.index);
    const entry = {
      file: scriptRelPath,
      line: pos.line,
      column: pos.column,
      source: null,
      source_line: null,
      source_column: null,
      confirmed: false,
    };
    if (mapNode) {
      try {
        const mapped = mapPosition(mapNode, pos.line, pos.column);
        if (mapped) {
          const owner = mapped.owner || mapNode;
          entry.source = resolveSourceName(owner, mapped.sourceIndex);
          entry.source_line = mapped.sourceLine;
          entry.source_column = mapped.sourceColumn;
          entry.confirmed = verifyInSourcesContent(owner, mapped, cred);
        }
      } catch {
        // mapping corruption must never abort the audit
      }
    }
    locations.push(entry);
  }
  return locations;
}

function bundleNodeLabel(id, spec, root, idToFile) {
  if (idToFile.has(id)) return id; // manifest key is the canonical module node
  if (spec && typeof spec.file === 'string') {
    const resolved = resolveInside(root, spec.file);
    if (resolved) return toPosixRel(relative(root, resolved));
  }
  return id;
}

export function auditPortalBundle(dir) {
  const root = resolve(dir);
  const manifestPath = join(root, 'irb-portal-manifest.json');
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  const allFiles = walkAllFiles(root);
  const allSet = new Set(allFiles);
  const broken_refs = [];
  const sri_issues = [];
  const credential_locations = [];
  const referenced = new Set(['irb-portal-manifest.json']);

  const bundles = Object.entries(manifest.bundles || {});
  const idToFile = new Map();
  for (const [id, spec] of bundles) {
    if (spec && typeof spec.file === 'string') {
      const resolved = resolveInside(root, spec.file);
      if (resolved && allSet.has(toPosixRel(relative(root, resolved)))) {
        idToFile.set(id, toPosixRel(relative(root, resolved)));
      }
    }
  }

  const graph = new Map(); // label -> Set<label>
  const ensureNode = (label) => { if (!graph.has(label)) graph.set(label, new Set()); };

  for (const [id, spec] of bundles) {
    if (!spec || typeof spec !== 'object') continue;
    const label = bundleNodeLabel(id, spec, root, idToFile);
    ensureNode(label);

    // Additional declared assets: missing / out-of-bounds => broken only.
    const assets = spec.assets == null ? [] : (Array.isArray(spec.assets) ? spec.assets : [spec.assets]);
    for (const asset of assets) {
      if (typeof asset !== 'string') continue;
      const resolved = resolveInside(root, asset);
      const rel = resolved ? toPosixRel(relative(root, resolved)) : null;
      if (!resolved || !allSet.has(rel)) {
        broken_refs.push({ bundle: id, path: asset });
      } else {
        referenced.add(rel);
      }
    }

    const fileRef = spec.file;
    if (typeof fileRef !== 'string' || fileRef.length === 0) continue;
    const fileAbs = resolveInside(root, fileRef);
    const fileRel = fileAbs ? toPosixRel(relative(root, fileAbs)) : null;
    if (!fileAbs || !allSet.has(fileRel)) {
      broken_refs.push({ bundle: id, path: fileRef });
      continue; // missing or越界: only broken_refs, never SRI / credential scan
    }
    referenced.add(fileRel);

    let buf;
    try {
      buf = readFileSync(fileAbs);
    } catch {
      broken_refs.push({ bundle: id, path: fileRef });
      continue;
    }
    for (const reason of validateIntegrity(buf, spec.integrity)) {
      sri_issues.push({ bundle: id, path: fileRef, reason });
    }

    const scriptText = buf.toString('utf8');
    credential_locations.push(...locateCredentials(scriptText, fileRef, fileAbs, root));

    // Dependency graph from manifest imports (ids, root-relative or
    // importer-relative paths all resolve to canonical node labels).
    const imports = Array.isArray(spec.imports) ? spec.imports : (spec.imports ? [spec.imports] : []);
    for (const imp of imports) {
      if (typeof imp !== 'string' || !imp) continue;
      let targetLabel = null;
      if (idToFile.has(imp)) {
        targetLabel = imp;
      } else {
        const candidates = [resolveInside(root, imp)];
        if (fileAbs) candidates.push(resolve(dirname(fileAbs), imp));
        for (const cand of candidates) {
          if (cand) {
            const rel = toPosixRel(relative(root, cand));
            if (allSet.has(rel)) {
              targetLabel = [...idToFile.entries()].find(([, f]) => f === rel)?.[0] || rel;
              break;
            }
          }
        }
        if (!targetLabel) targetLabel = imp; // bare / undeclared specifier still forms graph edges
      }
      ensureNode(targetLabel);
      graph.get(label).add(targetLabel);
    }
  }

  const orphan_assets = allFiles.filter((rel) => !referenced.has(rel) && !/\.map$/i.test(rel));

  const module_cycles = enumerateSimpleCycles([...graph.keys()], graph);
  module_cycles.sort(cmpStringArrays);

  return {
    ok: true,
    orphan_assets: orphan_assets.sort(),
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const started = process.hrtime.bigint();
  const cleaned = cleanReviewForms(src);
  const audited = auditPortalBundle(dir);
  return {
    ok: true, forms: (cleaned.config.forms || []).length, removed: cleaned.removed,
    duplicate_protocols: cleaned.duplicate_protocols.length, review_cycles: cleaned.review_cycles.length,
    orphan_assets: audited.orphan_assets.length, broken_refs: audited.broken_refs.length,
    sri_issues: audited.sri_issues.length, module_cycles: audited.module_cycles.length,
    credentials: audited.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - started) / 1e9,
    // macOS rusage.ru_maxrss is already in bytes; Linux reports kilobytes.
    rss_bytes: process.platform === 'darwin'
      ? process.resourceUsage().maxRSS
      : process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, first, second]) {
  if (cmd === 'clean') return cleanReviewForms(JSON.parse(readFileSync(first, 'utf8')));
  if (cmd === 'audit') return auditPortalBundle(first);
  if (cmd === 'bench') return benchmark(first, second);
  throw new Error('usage: node ethicguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
