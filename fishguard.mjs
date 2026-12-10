import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve, isAbsolute, posix } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ============================================================
 * Shared constants
 * ============================================================ */

const PROTO_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const ZONE_WHITELIST = ['COASTAL', 'EEZ_NORTH', 'EEZ_SOUTH', 'HIGH_SEAS', 'PROTECTED'];
const ZONE_SET = new Set(ZONE_WHITELIST);
const GEAR_WHITELIST = new Set(['longline', 'purse-seine', 'pole-line']);
const HASH_ALGS = new Set(['sha256', 'sha384', 'sha512']);
const HASH_LEN = Object.create(null);
HASH_LEN.sha256 = 32;
HASH_LEN.sha384 = 48;
HASH_LEN.sha512 = 64;
const SCRIPT_EXT = /\.(mjs|js|cjs)$/i;

// Control chars, NEL, zero-width chars, BOM and Unicode line/paragraph
// separators. Checked by code point so the source holds no invisible chars.
const CTRL_RANGES = [
  [0x00, 0x1f], [0x7f, 0x7f], [0x85, 0x85],
  [0x200b, 0x200f], [0x2028, 0x2029], [0xfeff, 0xfeff],
];
function hasControlLike(s) {
  const str = String(s);
  for (const ch of str) {
    const cp = ch.codePointAt(0);
    for (const r of CTRL_RANGES) {
      if (cp >= r[0] && cp <= r[1]) return true;
    }
  }
  return false;
}
function headerHasBadChar(s) {
  const str = String(s);
  for (const ch of str) {
    const cp = ch.codePointAt(0);
    if (cp === 0 || cp === 10 || cp === 13) return true;
  }
  return false;
}

/* ============================================================
 * Percent-decoding helpers (repeated decoding to a fixed point)
 * ============================================================ */

function tryDecode(s) {
  try {
    return decodeURIComponent(s);
  } catch {
    return null;
  }
}

function fullyDecode(s) {
  let prev = String(s);
  for (let i = 0; i < 12; i++) {
    const next = tryDecode(prev);
    if (next === null) return null;
    if (next === prev) return next;
    prev = next;
  }
  return prev;
}

function hasTraversal(pathPart) {
  const segs = pathPart.split('/');
  for (const seg of segs) {
    if (seg === '.' || seg === '..') return true;
  }
  return false;
}

/* ============================================================
 * IP address classifiers
 * ============================================================ */

function isPublicIPv4Strict(parts) {
  if (parts.length !== 4) return false;
  const octets = [];
  for (const p of parts) {
    if (!/^\d+$/.test(p) || (p.length > 1 && p.charAt(0) === '0')) return false;
    const n = Number(p);
    if (n > 255) return false;
    octets.push(n);
  }
  const a = octets[0];
  const b = octets[1];
  if (a === 0) return false;                 // 0.0.0.0/8 "this network"
  if (a === 10) return false;               // private
  if (a === 127) return false;              // loopback
  if (a === 169 && b === 254) return false; // link-local
  if (a === 172 && b >= 16 && b <= 31) return false; // private
  if (a === 192 && b === 0) return false;   // IETF reserved
  if (a === 192 && b === 168) return false; // private
  if (a === 198 && (b === 18 || b === 19)) return false; // benchmarking
  if (a >= 224) return false;               // multicast + reserved
  if (a === 100 && b >= 64 && b <= 127) return false;   // CGNAT
  if (a === 198 && b === 51 && octets[2] === 100) return false;
  if (a === 203 && b === 0 && octets[2] === 113) return false;
  if (a === 192 && b === 88 && octets[2] === 99) return false;
  return true;
}

// Parse an IPv6 literal (without brackets). Returns the 8 16-bit groups plus
// an optional trailing IPv4 octet array, or null when malformed.
function parseIPv6(host) {
  if (host.length === 0 || host.length > 45 || /[^0-9a-fA-F:.]/.test(host)) return null;
  let head = host;
  let v4 = null;
  const v4m = /(^|:)(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})$/.exec(host);
  if (v4m) {
    const v4str = v4m[2];
    const parts = v4str.split('.');
    for (const p of parts) {
      if (!/^\d{1,3}$/.test(p) || Number(p) > 255) return null;
    }
    v4 = parts.map(Number);
    head = host.slice(0, host.length - v4str.length);
    const doubleBeforeV4 = head.endsWith('::');
    if (head.charAt(head.length - 1) === ':' && !doubleBeforeV4) head = head.slice(0, -1);
  }
  const dc = (head.match(/::/g) || []).length;
  if (dc > 1) return null;
  let groups;
  if (dc === 1) {
    const pair = head.split('::');
    const leftRaw = pair[0];
    const rightRaw = pair[1];
    const left = leftRaw === '' ? [] : leftRaw.split(':');
    const right = rightRaw === '' ? [] : rightRaw.split(':');
    const fill = 8 - (left.length + right.length) - (v4 ? 2 : 0);
    if (fill < 0) return null;
    groups = [];
    for (const g of left) groups.push(g);
    for (let i = 0; i < fill; i++) groups.push('0');
    for (const g of right) groups.push(g);
    if (v4) {
      groups.push(((v4[0] << 8) | v4[1]).toString(16));
      groups.push(((v4[2] << 8) | v4[3]).toString(16));
    }
  } else {
    groups = head.split(':');
    if (v4) {
      groups.push(((v4[0] << 8) | v4[1]).toString(16));
      groups.push(((v4[2] << 8) | v4[3]).toString(16));
    }
  }
  if (groups.length !== 8) return null;
  const out = [];
  for (const g of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
    out.push(parseInt(g, 16));
  }
  return { groups: out, v4: v4 };
}

function mappedV4Parts(g) {
  const hi = g[6];
  const lo = g[7];
  return [(hi >> 8) & 0xff, hi & 0xff, (lo >> 8) & 0xff, lo & 0xff];
}

function isPublicIPv6(host) {
  const parsed = parseIPv6(host);
  if (!parsed) return false;
  const g = parsed.groups;
  const first = g[0];
  if (first === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0) {
    if (g[5] === 0 && g[6] === 0 && (g[7] === 0 || g[7] === 1)) return false; // :: / ::1
    if (g[5] === 0xffff) { // ::ffff:a.b.c.d mapped IPv4
      return isPublicIPv4Strict(mappedV4Parts(g).map(String));
    }
  }
  if ((first & 0xfe00) === 0xfc00) return false; // ULA fc00::/7
  if ((first & 0xffc0) === 0xfe80) return false; // link-local fe80::/10
  if ((first & 0xff00) === 0xff00) return false; // multicast
  if (first === 0x2001) {
    if (g[1] === 0x0000) {
      if (g[2] === 0 && (g[3] === 0 || g[3] === 1)) return false; // Teredo 2001::/32
    }
    if (g[1] === 0x0002) return false; // benchmarking 2001:2::/48
    if (g[1] === 0x0db8) return false; // documentation 2001:db8::/32
    if (g[1] === 0x0004 && g[2] === 0x7000) return false; // ORCHID
    if ((g[1] & 0xfff0) === 0x0010) return false; // ORCHIDv2 2001:10::/28
    if (g[1] === 0x0020 && (g[2] & 0xe000) === 0x2000) return false; // ORCHID3 2001:20:2000::/35
  }
  if (first === 0x2002) { // 6to4 2002::/16: embedded public IPv4 in g[1]/g[2]
    let octets;
    if (parsed.v4 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
      octets = parsed.v4; // dotted-suffix encoding 2002::a.b.c.d
    } else {
      octets = [(g[1] >> 8) & 0xff, g[1] & 0xff, (g[2] >> 8) & 0xff, g[2] & 0xff];
    }
    return isPublicIPv4Strict(octets.map(String));
  }
  if (first === 0x64 && g[1] === 0xff9b) {
    if (g[2] === 1) return false; // local NAT64 64:ff9b:1::/48
    if (g[2] === 0 && g[3] === 0) { // well-known NAT64 64:ff9b::/96
      // Only the dotted-suffix form carrying a public IPv4 is acceptable;
      // bare prefix addresses and non-public embeds are rejected.
      if (parsed.v4) return isPublicIPv4Strict(parsed.v4.map(String));
      return false;
    }
    return false;
  }
  if (first === 0) return false; // reserved ::/8 remainder
  if (first === 0x0100 && g[1] === 0 && g[2] === 0) return false; // discard 100::/64
  return true;
}

/* ============================================================
 * Endpoint validation
 * ============================================================ */

function isSafeDomain(host) {
  const lower = host.toLowerCase();
  if (lower === 'localhost') return false;
  if (lower === 'local' || lower === 'internal' || lower === 'home.arpa') return false;
  if (lower.endsWith('.local') || lower.endsWith('.internal') ||
      lower.endsWith('.localhost') || lower.endsWith('.home.arpa')) return false;
  if (lower.endsWith('.arpa')) return false;
  return true;
}

function isSafeHost(host) {
  if (!host || host.length > 253 || host.indexOf('%') !== -1) return false;
  if (host.charAt(0) === '[' && host.charAt(host.length - 1) === ']') {
    return isPublicIPv6(host.slice(1, -1));
  }
  if (host.indexOf('[') !== -1 || host.indexOf(']') !== -1) return false;
  const labels = host.split('.');
  if (labels.length < 2) return false;
  // Strict, canonical public IPv4 literal (no leading zeros, four octets).
  if (labels.length === 4 && labels.every((lab) => /^\d+$/.test(lab))) {
    return isPublicIPv4Strict(labels);
  }
  // Reject every other malformed numeric IPv4 spelling: single-integer
  // decimal, partial dotted forms, octal (leading zero) and 0x hex octets.
  const numericLabel = /^(0[xX][0-9a-fA-F]+|0[0-7]+|\d+)$/;
  if (labels.every((lab) => numericLabel.test(lab))) return false;
  const labelRe = /^(?!-)[a-z0-9-]{1,63}(?<!-)$/i;
  for (const lab of labels) {
    if (!labelRe.test(lab)) return false;
  }
  return isSafeDomain(host);
}

function isSafeHttps(raw) {
  if (typeof raw !== 'string' || raw.length === 0 || raw.length > 4096) return false;
  if (hasControlLike(raw)) return false;
  if (raw.slice(0, 8).toLowerCase() !== 'https://') return false;
  const rest = raw.slice(8);
  const qIdx = rest.indexOf('?');
  const hIdx = rest.indexOf('#');
  let cut = rest.length;
  if (qIdx !== -1 && qIdx < cut) cut = qIdx;
  if (hIdx !== -1 && hIdx < cut) cut = hIdx;
  const authorityPath = rest.slice(0, cut);
  const tail = rest.slice(cut);
  const slashIdx = authorityPath.indexOf('/');
  const authority = slashIdx === -1 ? authorityPath : authorityPath.slice(0, slashIdx);
  const pathPart = slashIdx === -1 ? '' : authorityPath.slice(slashIdx);
  if (authority.length === 0) return false;
  // Embedded credentials in any (possibly encoded) form are rejected.
  if (authority.indexOf('@') !== -1) return false;
  if (authority.toLowerCase().indexOf('%40') !== -1) return false;
  if (authority.indexOf('\\') !== -1 || authority.indexOf('%5c') !== -1 ||
      authority.toLowerCase().indexOf('%2f') !== -1) return false;
  let host = authority;
  let port = '';
  if (authority.charAt(0) === '[') {
    const close = authority.indexOf(']');
    if (close === -1) return false;
    host = authority.slice(0, close + 1);
    const after = authority.slice(close + 1);
    if (after.length > 0) {
      if (after.charAt(0) !== ':') return false;
      port = after.slice(1);
      if (port.length === 0) return false;
    }
  } else {
    const colon = authority.indexOf(':');
    if (colon !== -1) {
      host = authority.slice(0, colon);
      port = authority.slice(colon + 1);
      if (port.indexOf(':') !== -1 || port.length === 0) return false;
    }
  }
  if (port !== '') {
    if (!/^\d+$/.test(port) || Number(port) === 0 || Number(port) > 65535) return false;
  }
  if (!isSafeHost(host)) return false;
  if (pathPart !== '') {
    if (pathPart.indexOf('\\') !== -1) return false;
    const decoded = fullyDecode(pathPart);
    if (decoded === null || decoded.indexOf('\\') !== -1 || hasTraversal(decoded)) return false;
  }
  const tailDecoded = fullyDecode(tail);
  if (tailDecoded === null || tailDecoded.indexOf('\\') !== -1 || hasTraversal(tailDecoded)) return false;
  return true;
}

// Safe in-site relative path: single leading slash, no protocol-relative
// "//", backslashes, control/zero-width chars or encoded traversal segments.
function isSafeRelative(raw) {
  if (typeof raw !== 'string' || raw.length === 0 || raw.length > 4096) return false;
  if (raw.charAt(0) !== '/' || raw.charAt(1) === '/') return false;
  if (raw.indexOf('\\') !== -1 || hasControlLike(raw)) return false;
  const qIdx = raw.indexOf('?');
  const hIdx = raw.indexOf('#');
  let cut = raw.length;
  if (qIdx !== -1 && qIdx < cut) cut = qIdx;
  if (hIdx !== -1 && hIdx < cut) cut = hIdx;
  const pathPart = raw.slice(0, cut);
  const tail = raw.slice(cut);
  if (pathPart.indexOf('//') !== -1) return false;
  const decodedPath = fullyDecode(pathPart);
  if (decodedPath === null || decodedPath.indexOf('\\') !== -1 || hasTraversal(decodedPath)) return false;
  const decodedTail = fullyDecode(tail);
  if (decodedTail === null || decodedTail.indexOf('\\') !== -1 || hasTraversal(decodedTail)) return false;
  return true;
}

function isSafeEndpoint(raw) {
  return isSafeHttps(raw) || isSafeRelative(raw);
}

function isSafeAnchor(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (raw.charAt(0) === '#') {
    return /^#[\w.-]+$/.test(raw);
  }
  return isSafeEndpoint(raw);
}

/* ============================================================
 * HTML entity decoding (recursive to a fixed point)
 * ============================================================ */

const NAMED_ENTITIES = Object.assign(Object.create(null), {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…',
  mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’',
  ldquo: '“', rdquo: '”', deg: '°', plus: '+',
});

function decodeEntitiesOne(s) {
  return s.replace(/&(#x?[0-9a-f]+|[a-z][a-z0-9]*);?/gi, (m, body) => {
    if (body.charAt(0) === '#') {
      let cp;
      if (body.charAt(1) === 'x' || body.charAt(1) === 'X') {
        cp = parseInt(body.slice(2), 16);
      } else {
        cp = parseInt(body.slice(1), 10);
      }
      if (!Number.isFinite(cp) || cp < 0 || cp > 0x10ffff) return m;
      try {
        return String.fromCodePoint(cp);
      } catch {
        return m;
      }
    }
    const named = NAMED_ENTITIES[body.toLowerCase()];
    return named === undefined ? m : named;
  });
}

function decodeEntitiesDeep(s) {
  let prev = String(s);
  for (let i = 0; i < 12; i++) {
    const next = decodeEntitiesOne(prev);
    if (next === prev) return next;
    prev = next;
  }
  return prev;
}

/* ============================================================
 * HTML sanitizer
 * ============================================================ */

const DANGEROUS_TAGS = new Set([
  'script', 'style', 'svg', 'iframe', 'math', 'template', 'object', 'form',
  'link', 'meta', 'base', 'embed', 'applet', 'frame', 'frameset', 'noscript',
  'noembed', 'noframes', 'xml', 'xmp', 'plaintext', 'portal',
]);
const VOID_TAGS = new Set([
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
  'link', 'meta', 'param', 'source', 'track', 'wbr',
]);
const ALLOWED_TAGS = new Set([
  'p', 'br', 'span', 'div', 'section', 'article', 'header', 'footer',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption', 'colgroup', 'col',
  'a', 'img', 'strong', 'em', 'b', 'i', 'u', 's', 'small', 'sub', 'sup',
  'code', 'pre', 'blockquote', 'q', 'cite', 'abbr', 'time', 'mark', 'hr',
  'figure', 'figcaption', 'picture', 'source', 'video', 'audio', 'track',
  'details', 'summary', 'dialog', 'bdi', 'bdo', 'wbr', 'kbd', 'samp', 'var',
]);
const GLOBAL_SAFE_ATTRS = new Set(['class', 'lang', 'title', 'dir', 'translate']);
const ATTR_RE = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+))?/g;

function parseAttrs(text) {
  const attrs = [];
  ATTR_RE.lastIndex = 0;
  let m;
  while ((m = ATTR_RE.exec(text)) !== null) {
    let value = '';
    if (m[3] !== undefined) {
      value = m[3];
      if ((value.charAt(0) === '"' && value.charAt(value.length - 1) === '"') ||
          (value.charAt(0) === "'" && value.charAt(value.length - 1) === "'")) {
        value = value.slice(1, -1);
      }
    }
    attrs.push([m[1].toLowerCase(), value]);
  }
  return attrs;
}

function escapeText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function escapeAttr(s) {
  return escapeText(s).replace(/"/g, '&quot;');
}

function sanitizeHtml(input) {
  if (typeof input !== 'string') return '';
  const root = { tag: '#root', attrs: [], children: [] };
  const stack = [root];
  let i = 0;
  const n = input.length;
  const skipStack = []; // dangerous tag names being skipped
  while (i < n) {
    const lt = input.indexOf('<', i);
    if (lt === -1) {
      if (skipStack.length === 0) stack[stack.length - 1].children.push(['text', input.slice(i)]);
      break;
    }
    if (lt > i) {
      const text = input.slice(i, lt);
      if (skipStack.length === 0) stack[stack.length - 1].children.push(['text', text]);
    }
    if (input.startsWith('<!--', lt)) {
      const end = input.indexOf('-->', lt + 4);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (input.startsWith('<![CDATA[', lt)) {
      const end = input.indexOf(']]>', lt + 9);
      i = end === -1 ? n : end + 3;
      continue;
    }
    const gt = input.indexOf('>', lt + 1);
    if (gt === -1) {
      if (skipStack.length === 0) stack[stack.length - 1].children.push(['text', input.slice(lt)]);
      break;
    }
    const token = input.slice(lt + 1, gt);
    i = gt + 1;
    if (token.length === 0) {
      if (skipStack.length === 0) stack[stack.length - 1].children.push(['text', '<>']);
      continue;
    }
    if (token.charAt(0) === '!' || token.charAt(0) === '?') {
      continue; // declarations and processing instructions
    }
    if (token.charAt(0) === '/') {
      const name = token.slice(1).trim().toLowerCase().split(/\s/)[0];
      if (skipStack.length) {
        if (skipStack[skipStack.length - 1] === name) skipStack.pop();
        continue;
      }
      for (let d = stack.length - 1; d > 0; d--) {
        if (stack[d].tag === name) {
          stack.length = d;
          break;
        }
      }
      continue;
    }
    const selfClose = token.charAt(token.length - 1) === '/';
    const head = (selfClose ? token.slice(0, -1) : token).trim();
    const sp = head.search(/\s/);
    const tagName = (sp === -1 ? head : head.slice(0, sp)).toLowerCase();
    const attrText = sp === -1 ? '' : head.slice(sp + 1);
    if (DANGEROUS_TAGS.has(tagName)) {
      if (!VOID_TAGS.has(tagName) && !selfClose) skipStack.push(tagName);
      continue;
    }
    if (skipStack.length) continue;
    if (!ALLOWED_TAGS.has(tagName)) {
      // Unknown but non-danger tag: drop the tag, keep its content.
      continue;
    }
    const node = { tag: tagName, attrs: parseAttrs(attrText), children: [] };
    stack[stack.length - 1].children.push(['node', node]);
    if (!selfClose && !VOID_TAGS.has(tagName)) stack.push(node);
  }
  return serializeNode(root);
}

function serializeNode(node) {
  let out = '';
  for (const child of node.children) {
    if (child[0] === 'text') {
      // Multi-round entity decoding defeats nested-entity disguise; any markup
      // exposed this way becomes inert escaped text on re-serialization.
      out += escapeText(decodeEntitiesDeep(child[1]));
      continue;
    }
    const el = child[1];
    const safeAttrs = [];
    for (const pair of el.attrs) {
      const name = pair[0];
      const rawValue = pair[1];
      const value = decodeEntitiesDeep(rawValue);
      if (hasControlLike(value)) continue;
      if (name === 'style' || name.indexOf('on') === 0) continue;
      if (GLOBAL_SAFE_ATTRS.has(name)) {
        safeAttrs.push(name + '="' + escapeAttr(value) + '"');
        continue;
      }
      if (el.tag === 'a' && name === 'href' && isSafeAnchor(value)) {
        safeAttrs.push('href="' + escapeAttr(value) + '"');
        continue;
      }
      if ((el.tag === 'img' || el.tag === 'source') && name === 'src' && isSafeEndpoint(value)) {
        safeAttrs.push('src="' + escapeAttr(value) + '"');
        continue;
      }
      if (el.tag === 'img' && name === 'alt') {
        safeAttrs.push('alt="' + escapeAttr(value) + '"');
        continue;
      }
    }
    const attrStr = safeAttrs.length ? ' ' + safeAttrs.join(' ') : '';
    out += '<' + el.tag + attrStr + '>';
    if (!VOID_TAGS.has(el.tag)) {
      out += serializeNode(el);
      out += '</' + el.tag + '>';
    }
  }
  return out;
}

/* ============================================================
 * CSS sanitizer (dock board styles)
 * ============================================================ */

const CSS_ALLOWED_PREFIXES = [
  'color', 'background', 'border', 'border-radius', 'border-collapse',
  'border-spacing', 'border-image', 'outline', 'padding', 'margin',
  'font', 'line-height', 'letter-spacing', 'word-spacing', 'text',
  'white-space', 'word-break', 'word-wrap', 'overflow-wrap', 'vertical-align',
  'width', 'height', 'min-width', 'min-height', 'max-width', 'max-height',
  'display', 'visibility', 'opacity', 'box-sizing', 'object-fit',
  'object-position', 'table-layout', 'caption-side', 'empty-cells',
  'list-style', 'gap', 'row-gap', 'column-gap', 'flex', 'grid',
  'align', 'justify', 'place', 'order', 'aspect-ratio', 'zoom',
  'accent-color', 'caret-color',
];
const CSS_DENIED_VALUE = /expression|javascript:|vbscript:|data:|url\s*\(|image-set\s*\(|behavior|-moz-binding|@import|<|>/i;

function decodeCssEscapes(s) {
  return s.replace(/\\([0-9a-fA-F]{1,6})\s?|\\(.)/g, (m, hex, lit) => {
    if (hex !== undefined) {
      const cp = parseInt(hex, 16);
      try {
        return String.fromCodePoint(cp);
      } catch {
        return m;
      }
    }
    return lit;
  });
}

function stripCssComments(s) {
  return s.replace(/\/\*[\s\S]*?\*\//g, '');
}

function isSafeCssProperty(prop) {
  for (const p of CSS_ALLOWED_PREFIXES) {
    if (prop === p || prop.indexOf(p + '-') === 0) return true;
  }
  return false;
}

function sanitizeCss(input) {
  if (typeof input !== 'string') return '';
  let css = stripCssComments(input);
  // Drop statement at-rules (@import, @charset, ...) terminated by a semicolon.
  css = css.replace(/@[^{};]+;/g, '');
  // Any remaining at-keyword prelude (block at-rules such as @media, @supports,
  // @font-face) is removed, while block braces are turned into semicolons so the
  // inner declarations flatten to the top level for the declaration filter.
  css = css.replace(/@[^{]*\{/g, ';').replace(/[{}]/g, ';');
  css = decodeCssEscapes(css);
  const kept = [];
  for (const decl of css.split(';')) {
    const d = decl.trim();
    if (!d || d.charAt(0) === '@' || d.indexOf('{') !== -1 || d.indexOf('}') !== -1) continue;
    const colon = d.indexOf(':');
    if (colon === -1) continue;
    const prop = d.slice(0, colon).trim().toLowerCase();
    const value = d.slice(colon + 1).trim();
    if (!prop || /[^a-z-]/.test(prop)) continue;
    if (!isSafeCssProperty(prop)) continue;
    if (CSS_DENIED_VALUE.test(value)) continue;
    kept.push(prop + ': ' + value);
  }
  return kept.join('; ');
}

/* ============================================================
 * Recursive purification
 * ============================================================ */

function sanitizeHeaders(val, rem) {
  const out = Object.create(null);
  if (!val || typeof val !== 'object' || Array.isArray(val)) return out;
  const entries = Object.entries(val);
  const lowerCount = new Map();
  for (const pair of entries) {
    if (PROTO_KEYS.has(pair[0])) {
      rem.keys++;
      continue;
    }
    const lk = pair[0].toLowerCase();
    lowerCount.set(lk, (lowerCount.get(lk) || 0) + 1);
  }
  for (const pair of entries) {
    const key = pair[0];
    const value = pair[1];
    if (PROTO_KEYS.has(key)) continue;
    if ((lowerCount.get(key.toLowerCase()) || 0) > 1) {
      rem.headers++; // all duplicate-name entries are removed
      continue;
    }
    if (typeof key !== 'string' || headerHasBadChar(key) ||
        typeof value !== 'string' || headerHasBadChar(value)) {
      rem.headers++;
      continue;
    }
    out[key] = value;
  }
  return out;
}

function sanitizeZones(val, rem) {
  const kept = [];
  if (!Array.isArray(val)) return kept;
  const seen = new Set();
  for (const z of val) {
    if (typeof z !== 'string') {
      rem.zones++;
      continue;
    }
    const norm = z.trim().toUpperCase();
    if (!ZONE_SET.has(norm)) {
      rem.zones++;
      continue;
    }
    if (seen.has(norm)) continue; // order-preserving de-dup
    seen.add(norm);
    kept.push(norm);
  }
  return kept;
}

function walk(v, rem) {
  if (Array.isArray(v)) {
    const out = [];
    for (const item of v) out.push(walk(item, rem));
    return out;
  }
  if (!v || typeof v !== 'object') return v;
  const out = Object.create(null);
  for (const pair of Object.entries(v)) {
    const key = pair[0];
    const val = pair[1];
    if (PROTO_KEYS.has(key)) {
      rem.keys++;
      continue;
    }
    if (key === 'vmsReportUrl') {
      if (isSafeHttps(val)) out[key] = val;
      else rem.addresses++;
    } else if (key === 'quotaTableUrl' || key === 'portNoticeUrl') {
      if (isSafeEndpoint(val)) out[key] = val;
      else rem.addresses++;
    } else if (key === 'catchZones') {
      out[key] = sanitizeZones(val, rem);
    } else if (key === 'gearType') {
      if (typeof val === 'string') {
        const norm = val.trim().toLowerCase();
        if (GEAR_WHITELIST.has(norm)) out[key] = norm;
        else rem.policies++;
      } else {
        rem.policies++;
      }
    } else if (key === 'harborHeaders') {
      out[key] = sanitizeHeaders(val, rem);
    } else if ((key === 'maritimeNoticeHtml' || key === 'quotaRuleHtml')) {
      if (typeof val === 'string') out[key] = sanitizeHtml(val);
      else out[key] = walk(val, rem);
    } else if (key === 'dockBoardCss') {
      if (typeof val === 'string') out[key] = sanitizeCss(val);
      else out[key] = walk(val, rem);
    } else {
      out[key] = walk(val, rem);
    }
  }
  return out;
}

/* ============================================================
 * Harbor topology: duplicate vessel registrations and transfer cycles
 * ============================================================ */

function normalizeRegNo(s) {
  const trimmed = String(s).trim();
  const hyphenated = trimmed.replace(/\s+/g, '-').toUpperCase();
  return hyphenated.replace(/-+/g, '-');
}

function extractQuotas(root) {
  if (root && typeof root === 'object' && Array.isArray(root.quotas)) return root.quotas;
  if (Array.isArray(root)) return root;
  return [];
}

function collectDuplicateVessels(quotas) {
  // harborCode -> regNo -> Map(quotaId -> true)
  const harbors = new Map();
  for (const q of quotas) {
    if (!q || typeof q !== 'object') continue;
    const harbor = String(q.harborCode || '');
    const qid = String(q.id || '');
    const vessels = Array.isArray(q.vessels) ? q.vessels : [];
    for (const v of vessels) {
      if (!v || typeof v !== 'object' || v.vesselRegNo === undefined) continue;
      const reg = normalizeRegNo(v.vesselRegNo);
      if (!harbors.has(harbor)) harbors.set(harbor, new Map());
      const regMap = harbors.get(harbor);
      if (!regMap.has(reg)) regMap.set(reg, new Set());
      regMap.get(reg).add(qid);
    }
  }
  const results = [];
  for (const harbor of Array.from(harbors.keys()).sort()) {
    const regMap = harbors.get(harbor);
    for (const reg of Array.from(regMap.keys()).sort()) {
      const qids = regMap.get(reg);
      if (qids.size > 1) {
        results.push({
          harborCode: harbor,
          vesselRegNo: reg,
          quotas: Array.from(qids).sort(),
        });
      }
    }
  }
  return results;
}

function collectTransferEdges(quotas) {
  // harborCode -> adjacency Map(node -> Set(next))
  const harbors = new Map();
  const addEdge = (harbor, from, to) => {
    if (!harbors.has(harbor)) harbors.set(harbor, new Map());
    const adj = harbors.get(harbor);
    if (!adj.has(from)) adj.set(from, new Set());
    adj.get(from).add(to);
  };
  const visit = (node, harbor) => {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      for (const item of node) visit(item, harbor);
      return;
    }
    for (const pair of Object.entries(node)) {
      const k = pair[0];
      const val = pair[1];
      if (k === 'transferBoats' && Array.isArray(val)) {
        for (const t of val) {
          if (!t || typeof t !== 'object') continue;
          const from = t.from !== undefined ? String(t.from) : (t.src !== undefined ? String(t.src) : null);
          const to = t.to !== undefined ? String(t.to) : (t.dst !== undefined ? String(t.dst) : null);
          const h = t.harborCode !== undefined ? String(t.harborCode) : harbor;
          if (from !== null && to !== null && h) addEdge(h, from, to);
        }
      } else if (val && typeof val === 'object') {
        visit(val, harbor);
      }
    }
  };
  for (const q of quotas) {
    if (!q || typeof q !== 'object') continue;
    visit(q, String(q.harborCode || ''));
  }
  return harbors;
}

function enumerateCycles(adj) {
  const nodes = new Set();
  for (const pair of Array.from(adj.entries())) {
    nodes.add(pair[0]);
    for (const to of pair[1]) nodes.add(to);
  }
  const sortedNodes = Array.from(nodes).sort();
  const cycles = [];
  const seen = new Set();
  const dfs = (start, current, path, onPath) => {
    const nextSet = adj.get(current);
    if (!nextSet) return;
    const nexts = Array.from(nextSet).sort();
    for (const nxt of nexts) {
      if (nxt === start) {
        const cyc = path.concat([start]);
        const key = cyc.join('>');
        if (!seen.has(key)) {
          seen.add(key);
          cycles.push(cyc);
        }
      } else if (!onPath.has(nxt) && nxt > start) {
        // Only visit nodes greater than the rotation anchor: every simple
        // cycle is found exactly once at its lexicographically smallest node.
        onPath.add(nxt);
        path.push(nxt);
        dfs(start, nxt, path, onPath);
        path.pop();
        onPath.delete(nxt);
      }
    }
  };
  for (const start of sortedNodes) {
    const onPath = new Set([start]);
    dfs(start, start, [start], onPath);
  }
  return cycles;
}

function collectQuotaCycles(quotas) {
  const harbors = collectTransferEdges(quotas);
  const results = [];
  for (const harbor of Array.from(harbors.keys()).sort()) {
    const cycles = enumerateCycles(harbors.get(harbor));
    cycles.sort((a, b) => a.join('\u0001') < b.join('\u0001') ? -1 : a.join('\u0001') > b.join('\u0001') ? 1 : 0);
    for (const cyc of cycles) results.push({ harborCode: harbor, cycle: cyc });
  }
  results.sort((a, b) => {
    if (a.harborCode !== b.harborCode) return a.harborCode < b.harborCode ? -1 : 1;
    const ka = a.cycle.join('\u0001');
    const kb = b.cycle.join('\u0001');
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });
  return results;
}

export function cleanQuotas(val) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0, zones: 0 };
  const config = walk(val, removed);
  const quotas = extractQuotas(val);
  return {
    ok: true,
    config: config,
    removed: removed,
    duplicate_vessels: collectDuplicateVessels(quotas),
    quota_cycles: collectQuotaCycles(quotas),
  };
}

/* ============================================================
 * Static distribution audit
 * ============================================================ */

function walkDir(root, dir, out) {
  let entries;
  try {
    entries = readdirSync(dir, { withFileTypes: true });
  } catch {
    return;
  }
  for (const ent of entries) {
    const abs = join(dir, ent.name);
    if (ent.isDirectory()) {
      walkDir(root, abs, out);
    } else if (ent.isFile()) {
      out.push(abs.slice(root.length + 1).split('/').join('/'));
    }
  }
}

function safeJoinRef(root, ref) {
  if (typeof ref !== 'string' || ref.length === 0) return null;
  if (ref.indexOf('\\') !== -1 || ref.indexOf('\0') !== -1) return null;
  if (isAbsolute(ref) || ref.charAt(0) === '/') return null;
  const normalized = posix.normalize(ref);
  if (normalized === '..' || normalized.indexOf('../') === 0 || normalized.indexOf('/../') !== -1) return null;
  const abs = join(root, normalized);
  const rootWithSep = root.endsWith('/') ? root : root + '/';
  if (abs !== root && !abs.startsWith(rootWithSep)) return null;
  return abs;
}

function checkIntegrity(spec, buf) {
  const issues = [];
  const integrity = spec.integrity;
  if (integrity === undefined || integrity === null || String(integrity).trim() === '') {
    issues.push('missing');
    return issues;
  }
  const tokens = String(integrity).trim().split(/\s+/);
  for (const token of tokens) {
    const dash = token.indexOf('-');
    if (dash === -1) {
      issues.push('malformed');
      continue;
    }
    const alg = token.slice(0, dash);
    const b64 = token.slice(dash + 1);
    if (!HASH_ALGS.has(alg)) {
      issues.push('weak_algorithm');
      continue;
    }
    if (b64.length === 0 || !/^[A-Za-z0-9+/]+={0,2}$/.test(b64) || b64.length % 4 !== 0) {
      issues.push('malformed');
      continue;
    }
    let digest;
    try {
      digest = Buffer.from(b64, 'base64');
    } catch {
      issues.push('malformed');
      continue;
    }
    if (digest.length !== HASH_LEN[alg]) {
      issues.push('malformed');
      continue;
    }
    const actual = createHash(alg).update(buf).digest();
    if (Buffer.compare(actual, digest) !== 0) issues.push('mismatch');
  }
  return issues;
}

function findCycles(adj) {
  const nodes = new Set();
  for (const pair of Array.from(adj.entries())) {
    nodes.add(pair[0]);
    for (const to of pair[1]) nodes.add(to);
  }
  const sortedNodes = Array.from(nodes).sort();
  const cycles = [];
  const seen = new Set();
  const dfs = (start, current, path, onPath) => {
    const nextSet = adj.get(current);
    if (!nextSet) return;
    for (const nxt of Array.from(nextSet).sort()) {
      if (nxt === start) {
        const cyc = path.concat([start]);
        const key = cyc.join('>');
        if (!seen.has(key)) {
          seen.add(key);
          cycles.push(cyc);
        }
      } else if (!onPath.has(nxt) && nxt > start) {
        onPath.add(nxt);
        path.push(nxt);
        dfs(start, nxt, path, onPath);
        path.pop();
        onPath.delete(nxt);
      }
    }
  };
  for (const start of sortedNodes) {
    dfs(start, start, [start], new Set([start]));
  }
  cycles.sort((a, b) => {
    const ka = a.join('\u0001');
    const kb = b.join('\u0001');
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });
  return cycles;
}

export function auditFisheryDist(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'fishery-ui-manifest.json'), 'utf8'));
  const allFiles = [];
  walkDir(root, root, allFiles);
  const fileSet = new Set(allFiles);
  const broken_refs = [];
  const brokenSeen = new Set();
  const sri_issues = [];
  const referenced = new Set(['fishery-ui-manifest.json']);
  const importGraph = new Map();

  const resolveRef = (chunk, ref) => {
    const abs = safeJoinRef(root, ref);
    if (abs === null || !fileSet.has(ref)) {
      const key = chunk + '\u0000' + String(ref);
      if (!brokenSeen.has(key)) {
        brokenSeen.add(key);
        broken_refs.push({ chunk: chunk, path: ref });
      }
      return null;
    }
    referenced.add(ref);
    return abs;
  };

  const chunks = (manifest && typeof manifest === 'object' && manifest.chunks) || Object.create(null);
  for (const pair of Object.entries(chunks)) {
    const id = pair[0];
    const spec = pair[1];
    if (!spec || typeof spec !== 'object') continue;
    const fileAbs = spec.file ? resolveRef(id, spec.file) : null;
    if (spec.file && fileAbs === null) {
      // Missing/out-of-bounds file: no SRI report for this chunk.
    } else if (fileAbs !== null) {
      const buf = readFileSync(fileAbs);
      for (const reason of checkIntegrity(spec, buf)) {
        sri_issues.push({ chunk: id, path: spec.file, reason: reason });
      }
      const importList = Array.isArray(spec.imports) ? spec.imports : [];
      const edges = new Set();
      for (const imp of importList) {
        const impAbs = resolveRef(id, imp);
        if (impAbs !== null) edges.add(imp);
      }
      importGraph.set(spec.file, edges);
    }
    if (Array.isArray(spec.assets)) {
      for (const asset of spec.assets) resolveRef(id, asset);
    }
  }

  const orphan_assets = allFiles
    .filter((f) => !referenced.has(f) && !f.endsWith('.map'))
    .sort();
  broken_refs.sort((a, b) => {
    if (a.chunk !== b.chunk) return a.chunk < b.chunk ? -1 : 1;
    return a.path < b.path ? -1 : a.path > b.path ? 1 : 0;
  });
  sri_issues.sort((a, b) => {
    if (a.chunk !== b.chunk) return a.chunk < b.chunk ? -1 : 1;
    if (a.path !== b.path) return a.path < b.path ? -1 : 1;
    return a.reason < b.reason ? -1 : a.reason > b.reason ? 1 : 0;
  });

  const module_cycles = findCycles(importGraph);
  const credential_locations = findCredentials(root, fileSet, referenced);

  return {
    ok: true,
    orphan_assets: orphan_assets,
    broken_refs: broken_refs,
    sri_issues: sri_issues,
    module_cycles: module_cycles,
    credential_locations: credential_locations,
  };
}

/* ============================================================
 * Source map v3 parsing and credential reverse location
 * ============================================================ */

const B64_VLQ_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_MAP = (() => {
  const m = Object.create(null);
  for (let i = 0; i < B64_VLQ_CHARS.length; i++) m[B64_VLQ_CHARS.charAt(i)] = i;
  return m;
})();
const FISH_KEY_RE = /FISH_KEY_[A-Z0-9]{16,}/g;

function decodeVlqLine(line) {
  const values = [];
  let shift = 0;
  let value = 0;
  for (const ch of line) {
    const digit = VLQ_MAP[ch];
    if (digit === undefined) return null; // bad segment isolation
    const cont = (digit & 32) !== 0;
    value += (digit & 31) << shift;
    if (cont) {
      shift += 5;
    } else {
      const negative = (value & 1) !== 0;
      value >>= 1;
      values.push(negative ? -value : value);
      shift = 0;
      value = 0;
    }
  }
  return shift === 0 ? values : null;
}

const MAPPING_CACHE = new WeakMap();

function parseMappings(mappings) {
  const lines = String(mappings).split(';');
  const result = [];
  let genCol = 0;
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let nameIdx = 0;
  for (let li = 0; li < lines.length; li++) {
    const segs = [];
    if (lines[li].length > 0) {
      genCol = 0;
      const fields = lines[li].split(',');
      for (const field of fields) {
        if (field.length === 0) continue;
        const vals = decodeVlqLine(field);
        if (vals === null) continue; // local bad line isolation
        if (vals.length < 4) continue;
        genCol += vals[0];
        srcIdx += vals[1];
        origLine += vals[2];
        origCol += vals[3];
        if (vals.length >= 5) nameIdx += vals[4];
        segs.push({ column: genCol, source: srcIdx, line: origLine, col: origCol });
      }
    }
    result.push(segs);
  }
  return result;
}

function lookupMapping(parsedLines, line0, col0) {
  if (line0 < 0 || line0 >= parsedLines.length) return null;
  const segs = parsedLines[line0];
  let best = null;
  for (const seg of segs) {
    if (seg.column <= col0) best = seg;
    else break;
  }
  return best;
}

function joinSource(sourceRoot, source) {
  if (/^[a-z][a-z0-9+.-]*:/i.test(source) || source.charAt(0) === '/') return source;
  const base = sourceRoot ? String(sourceRoot).replace(/\/+$/, '') + '/' : '';
  return posix.normalize(base + source);
}

function extractMapUrl(script) {
  const re = /\/\/[#@]\s*sourceMappingURL=([^\r\n]+)/g;
  const matches = [...script.matchAll(re)];
  if (matches.length === 0) return null;
  return matches[matches.length - 1][1].trim();
}

function parseDataUrl(url) {
  const comma = url.indexOf(',');
  if (comma === -1) return null;
  const meta = url.slice(0, comma).toLowerCase();
  const data = url.slice(comma + 1);
  if (meta.indexOf('base64') === -1) return null;
  try {
    return JSON.parse(Buffer.from(data, 'base64').toString('utf8'));
  } catch {
    return null;
  }
}

function loadMapObject(root, scriptRel, mapUrl, visiting) {
  if (!mapUrl) return null;
  if (mapUrl.startsWith('data:')) {
    return parseDataUrl(mapUrl);
  }
  const scriptDir = posix.dirname(scriptRel);
  const mapRel = posix.normalize(posix.join(scriptDir, mapUrl));
  const mapAbs = safeJoinRef(root, mapRel);
  if (mapAbs === null) return null;
  if (visiting.has(mapRel)) return null; // external map cycle guard
  visiting.add(mapRel);
  let raw;
  try {
    raw = readFileSync(mapAbs, 'utf8');
  } catch {
    return null;
  }
  let mapObj;
  try {
    mapObj = JSON.parse(raw);
  } catch {
    return null;
  }
  return mapObj;
}

function findCredentials(root, fileSet, referenced) {
  const locations = [];
  const scripts = Array.from(referenced).filter((f) => SCRIPT_EXT.test(f)).sort();
  for (const rel of scripts) {
    const abs = join(root, rel);
    let script;
    try {
      script = readFileSync(abs, 'utf8');
    } catch {
      continue;
    }
    const keyMatches = [...script.matchAll(FISH_KEY_RE)];
    if (keyMatches.length === 0) continue;
    const mapUrl = extractMapUrl(script);
    const visiting = new Set([rel]);
    const mapObj = mapUrl ? loadMapObject(root, rel, mapUrl, visiting) : null;
    const lineStarts = [0];
    for (let i = 0; i < script.length; i++) {
      if (script.charAt(i) === '\n') lineStarts.push(i + 1);
    }
    const locate = (index) => {
      let lo = 0;
      let hi = lineStarts.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (lineStarts[mid] <= index) lo = mid;
        else hi = mid - 1;
      }
      return { line: lo, column: index - lineStarts[lo] };
    };
    for (const m of keyMatches) {
      const pos = locate(m.index);
      const entry = {
        file: rel,
        line: pos.line + 1,
        column: pos.column + 1,
        source: null,
        source_line: null,
        source_column: null,
        confirmed: false,
      };
      if (mapObj) resolveMapEntry(mapObj, pos.line, pos.column, root, rel, visiting, entry);
      locations.push(entry);
    }
  }
  locations.sort((a, b) => {
    if (a.file !== b.file) return a.file < b.file ? -1 : 1;
    if (a.line !== b.line) return a.line - b.line;
    return a.column - b.column;
  });
  return locations;
}

function resolveMapEntry(mapObj, genLine0, genCol0, root, scriptRel, visiting, entry) {
  // Index map (hierarchical sections) takes priority.
  if (Array.isArray(mapObj.sections) && mapObj.sections.length > 0 && mapObj.mappings === undefined) {
    let chosen = -1;
    for (let i = 0; i < mapObj.sections.length; i++) {
      const off = mapObj.sections[i].offset;
      if (!off) continue;
      const offLine = off.line || 0;
      const offCol = off.column || 0;
      if (offLine < genLine0 || (offLine === genLine0 && offCol <= genCol0)) chosen = i;
    }
    if (chosen === -1) return;
    const section = mapObj.sections[chosen];
    const offLine = section.offset.line || 0;
    const offCol = section.offset.column || 0;
    let sub = null;
    if (section.map && typeof section.map === 'object') sub = section.map;
    else if (typeof section.url === 'string') sub = loadMapObject(root, scriptRel, section.url, visiting);
    if (!sub) return;
    const targetLine = genLine0 - offLine;
    const targetCol = genCol0 - (genLine0 === offLine ? offCol : 0);
    resolveMapEntry(sub, targetLine, targetCol, root, scriptRel, visiting, entry);
    return;
  }
  if (typeof mapObj.mappings === 'string') {
    resolveFlatMap(mapObj, genLine0, genCol0, mapObj, entry);
  }
}

function resolveFlatMap(mapObj, genLine0, genCol0, parentMap, entry) {
  let parsed = MAPPING_CACHE.get(mapObj);
  if (parsed === undefined) {
    parsed = parseMappings(mapObj.mappings || '');
    MAPPING_CACHE.set(mapObj, parsed);
  }
  const seg = lookupMapping(parsed, genLine0, genCol0);
  if (!seg) return;
  const sources = Array.isArray(mapObj.sources) ? mapObj.sources : [];
  const sourceRaw = sources[seg.source];
  if (sourceRaw === undefined) return;
  const sourceRoot = mapObj.sourceRoot || parentMap.sourceRoot || '';
  const source = joinSource(sourceRoot, sourceRaw);
  entry.source = source;
  entry.source_line = seg.line + 1;
  entry.source_column = seg.col + 1;
  const contents = Array.isArray(mapObj.sourcesContent) ? mapObj.sourcesContent : [];
  const content = contents[seg.source];
  if (typeof content !== 'string') return;
  const srcLines = content.split('\n');
  const srcLine = srcLines[seg.line];
  if (srcLine === undefined) return;
  // Verify in place against the embedded original source: a genuine mapping
  // points exactly at the credential token; shifted or stale maps fail here.
  entry.confirmed = srcLine.slice(seg.col).startsWith('FISH_KEY_');
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanQuotas(src);
  const a = auditFisheryDist(dir);
  const seconds = Number(process.hrtime.bigint() - t0) / 1e9;
  return {
    ok: true,
    quotas: (c.config.quotas || []).length,
    removed: c.removed,
    duplicate_vessels: c.duplicate_vessels.length,
    quota_cycles: c.quota_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: seconds,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main(args) {
  const cmd = args[0];
  if (cmd === 'clean') return cleanQuotas(JSON.parse(readFileSync(args[1], 'utf8')));
  if (cmd === 'audit') return auditFisheryDist(args[1]);
  if (cmd === 'bench') return benchmark(args[1], args[2]);
  throw new Error('usage: node fishguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
