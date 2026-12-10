import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, lstatSync } from 'node:fs';
import { join, resolve, relative, sep, posix } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ============================================================
 * Shared primitives
 * ============================================================ */

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

function isPlainObject(v) {
  if (v === null || typeof v !== 'object') return false;
  if (Array.isArray(v)) return false;
  const proto = Object.getPrototypeOf(v);
  return proto === Object.prototype || proto === null;
}

const CONTROL_FORMAT_RE = /[\p{Cc}\p{Cf}]/u;
function hasControlOrFormat(s) {
  return CONTROL_FORMAT_RE.test(s);
}

function hasWhitespace(s) {
  return /\s/u.test(s);
}

// Decode URI components repeatedly until a fixed point. Returns null on failure.
function decodeFixedPoint(s, maxRounds = 12) {
  let cur = s;
  for (let round = 0; round < maxRounds; round++) {
    if (!cur.includes('%')) return cur;
    let next;
    try {
      next = decodeURIComponent(cur);
    } catch {
      return null;
    }
    if (next === cur) return cur;
    cur = next;
  }
  return null;
}

// Raw (still encoded) path must not carry illegal percent coding or forbidden chars.
function rawPathSegmentsSafe(rawPath) {
  if (hasControlOrFormat(rawPath) || rawPath.includes('\\') || hasWhitespace(rawPath)) return false;
  const segs = rawPath.split('/');
  for (const seg of segs) {
    if (!seg) continue;
    for (let i = 0; i < seg.length; i++) {
      if (seg.charCodeAt(i) === 37) {
        if (i + 2 >= seg.length) return false;
        if (!/^[0-9a-fA-F]{2}$/.test(seg.slice(i + 1, i + 3))) return false;
        i += 2;
      }
    }
  }
  return true;
}

// Validate a decoded path (percent-decoded to fixed point).
function decodedPathSafe(decoded) {
  if (decoded.includes('\\')) return false;
  if (hasControlOrFormat(decoded)) return false;
  if (decoded.includes('//')) return false;
  for (const seg of decoded.split('/')) {
    if (seg === '.' || seg === '..') return false;
  }
  return true;
}

/* ------------------------------------------------------------
 * IPv4
 * ------------------------------------------------------------ */

const IPV4_RESERVED = [
  [0, 8],
  [10, 8],
  [(100 << 24) | (64 << 16), 10],              // 100.64.0.0/10 CGNAT
  [127 << 24, 8],                              // 127.0.0.0/8
  [(169 << 24) | (254 << 16), 16],             // 169.254.0.0/16
  [(172 << 24) | (16 << 16), 12],              // 172.16.0.0/12
  [(192 << 24), 24],                           // 192.0.0.0/24
  [(192 << 24) | (2 << 8), 24],                // 192.0.2.0/24
  [(192 << 24) | (168 << 16), 16],             // 192.168.0.0/16
  [(198 << 24) | (18 << 16), 15],              // 198.18.0.0/15
  [(198 << 24) | (51 << 16) | (100 << 8), 24], // 198.51.100.0/24
  [(203 << 24) | (113 << 8), 24],              // 203.0.113.0/24
];

function ipv4IsPublic(addr) {
  if ((addr >>> 24) >= 224) return false; // 224.0.0.0/3+
  for (const [base, prefix] of IPV4_RESERVED) {
    const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0;
    if ((((addr ^ base) & mask) >>> 0) === 0) return false;
  }
  return true;
}

// Strict canonical four-part dotted decimal, no leading zeros. Returns uint32 or null.
function parseStrictIPv4(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return null;
  const parts = [0, 0, 0, 0];
  for (let i = 0; i < 4; i++) {
    const t = m[i + 1];
    if (t.length > 1 && t.charCodeAt(0) === 48) return null;
    const n = Number(t);
    if (n > 255) return null;
    parts[i] = n;
  }
  return ((parts[0] << 24) | (parts[1] << 16) | (parts[2] << 8) | parts[3]) >>> 0;
}

/* ------------------------------------------------------------
 * IPv6
 * ------------------------------------------------------------ */

const HEX_GROUP = /^[0-9a-fA-F]{1,4}$/;
const DOTTED_QUAD = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/;

// Parse a syntactically valid IPv6 literal into 8 16-bit groups; null when malformed.
function parseIPv6Groups(literal) {
  let s = literal;
  if (s.includes('%')) return null;
  if (s.startsWith('[')) s = s.slice(1, s.endsWith(']') ? -1 : s.length);
  if (!s || s.includes('[')) return null;

  let tail4 = null;
  const lastColon = s.lastIndexOf(':');
  if (lastColon !== -1 && s.includes('.', lastColon)) {
    const m = DOTTED_QUAD.exec(s.slice(lastColon + 1));
    if (!m) return null;
    const oct = [0, 0, 0, 0];
    for (let i = 0; i < 4; i++) {
      const n = Number(m[i + 1]);
      if (n > 255) return null;
      oct[i] = n;
    }
    tail4 = [(oct[0] << 8) | oct[1], (oct[2] << 8) | oct[3]];
    s = s.slice(0, lastColon);
  }

  const dc = s.split('::');
  if (dc.length > 2) return null;
  const headGroups = dc.length === 2 && dc[0] !== '' ? dc[0].split(':') : (dc.length === 1 ? s.split(':') : []);
  const tailGroups = dc.length === 2 && dc[1] !== '' ? dc[1].split(':') : [];
  for (const g of headGroups) if (!HEX_GROUP.test(g)) return null;
  for (const g of tailGroups) if (!HEX_GROUP.test(g)) return null;

  const fixed = headGroups.length + tailGroups.length + (tail4 ? 2 : 0);
  let groups;
  if (dc.length === 2) {
    const missing = 8 - fixed;
    if (missing < 0) return null;
    groups = headGroups.map(g => parseInt(g, 16))
      .concat(new Array(missing).fill(0))
      .concat(tailGroups.map(g => parseInt(g, 16)))
      .concat(tail4 || []);
  } else {
    if (fixed !== 8) return null;
    groups = headGroups.map(g => parseInt(g, 16)).concat(tail4 || []);
  }
  return groups.length === 8 ? groups : null;
}

function ipv4FromGroups(g6, g7) {
  return ((((g6 >>> 8) & 0xff) << 24) | ((g6 & 0xff) << 16) |
          (((g7 >>> 8) & 0xff) << 8) | (g7 & 0xff)) >>> 0;
}

// Public-IPv6 validity per tunnelguard contract.
function ipv6GroupsArePublic(g) {
  // ::, ::1 and ::/96 IPv4-compatible all share a zero first 96 bits.
  const first96Zero = g[0] === 0 && g[1] === 0 && g[2] === 0 &&
                      g[3] === 0 && g[4] === 0 && g[5] === 0;
  if (first96Zero) return false;
  if ((g[0] & 0xfe00) === 0xfc00) return false;             // ULA fc00::/7
  if ((g[0] & 0xffc0) === 0xfe80) return false;             // link-local
  if ((g[0] & 0xff00) === 0xff00) return false;             // multicast
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false;     // documentation
  if (g[0] === 0x2001 && g[1] === 0x0002 && g[2] === 0 && g[3] === 0) return false; // benchmark
  if ((g[0] & 0xfff0) === 0x3ff0) return false;             // 3ff0::/12 reserved

  // Embedded-IPv4 special prefixes are evaluated before the generic 2000::/3
  // rule because ::ffff:0:0/96 and 64:ff9b::/96 are not themselves in 2000::/3.
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 &&
      g[4] === 0 && g[5] === 0xffff) {                      // ::ffff:0:0/96
    return ipv4IsPublic(ipv4FromGroups(g[6], g[7]));
  }
  if (g[0] === 0x0064 && g[1] === 0xff9b) {                 // NAT64
    if (g[2] !== 0 || g[3] !== 0 || g[4] !== 0 || g[5] !== 0) return false; // 64:ff9b:1::/48 local
    return ipv4IsPublic(ipv4FromGroups(g[6], g[7]));
  }
  if (g[0] === 0x2002) {                                    // 6to4
    return ipv4IsPublic(ipv4FromGroups(g[1], g[2]));
  }
  if (g[0] === 0x2001 && g[1] === 0x0000) {                 // Teredo
    const server = ipv4FromGroups(g[2], g[3]);
    const client = ipv4FromGroups(g[6] ^ 0xffff, g[7] ^ 0xffff);
    return ipv4IsPublic(server) && ipv4IsPublic(client);
  }
  if ((g[0] & 0xe000) !== 0x2000) return false;             // non 2000::/3
  return true;
}

/* ------------------------------------------------------------
 * Hostname validation
 * ------------------------------------------------------------ */

const HOST_SUFFIX_BLOCK = [
  '.localhost', '.local', '.internal', '.lan', '.test',
  '.invalid', '.home.arpa', '.onion',
];

function hostIsSafeName(host) {
  if (host === 'localhost') return false;
  if (host.includes('*')) return false;
  const lower = host.toLowerCase();
  for (const suf of HOST_SUFFIX_BLOCK) {
    if (lower === suf.slice(1) || lower.endsWith(suf)) return false;
  }
  if (/^[\d.]+$|^[\da-fA-F:]+$/.test(host)) return false; // numeric literals
  const labels = lower.split('.');
  if (labels.length < 2) return false;
  for (const label of labels) {
    if (!label || label.length > 63) return false;
    if (!/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(label)) return false;
  }
  if (lower.length > 253) return false;
  return true;
}

function hostIsSafe(host) {
  if (host.startsWith('[') && host.endsWith(']')) {
    const groups = parseIPv6Groups(host);
    return groups !== null && ipv6GroupsArePublic(groups);
  }
  const v4 = parseStrictIPv4(host);
  if (v4 !== null) return ipv4IsPublic(v4);
  return hostIsSafeName(host);
}

/* ------------------------------------------------------------
 * URL validators
 * ------------------------------------------------------------ */

// Root-relative safe path: single leading slash, no scheme/host.
export function isSafeRootRelative(input) {
  if (typeof input !== 'string' || input.length === 0) return false;
  if (!input.startsWith('/') || input.startsWith('//')) return false;
  if (hasControlOrFormat(input) || input.includes('\\') || hasWhitespace(input)) return false;
  let cut = input.length;
  const qIdx = input.indexOf('?');
  const hIdx = input.indexOf('#');
  if (qIdx !== -1) cut = Math.min(cut, qIdx);
  if (hIdx !== -1) cut = Math.min(cut, hIdx);
  const pathPart = input.slice(0, cut);
  if (!rawPathSegmentsSafe(pathPart)) return false;
  const decoded = decodeFixedPoint(pathPart);
  if (decoded === null || !decodedPathSafe(decoded)) return false;
  return true;
}

// Safe public https URL; original casing is preserved by the caller.
export function isSafeHttpsUrl(input) {
  if (typeof input !== 'string' || input.length === 0) return false;
  if (hasControlOrFormat(input) || input.includes('\\') || hasWhitespace(input)) return false;
  if (input.includes('*')) return false;
  const m = /^([a-zA-Z][a-zA-Z\d+.-]*):\/\//.exec(input);
  if (!m || m[1].toLowerCase() !== 'https') return false;
  const rest = input.slice(m[0].length);
  let authEnd = rest.length;
  const q = rest.indexOf('?');
  const h = rest.indexOf('#');
  if (q !== -1) authEnd = Math.min(authEnd, q);
  if (h !== -1) authEnd = Math.min(authEnd, h);
  const authority = rest.slice(0, authEnd);
  const tail = rest.slice(authEnd);
  if (authority.includes('@') || tail.includes('@')) return false;
  let host;
  const colon = authority.lastIndexOf(':');
  if (colon !== -1 && !(authority.startsWith('[') && authority.indexOf(']') > colon)) {
    host = authority.slice(0, colon);
    const port = authority.slice(colon + 1);
    if (!/^\d+$/.test(port) || Number(port) === 0 || Number(port) > 65535) return false;
  } else {
    host = authority;
  }
  if (!host || !hostIsSafe(host)) return false;
  let pCut = tail.length;
  const pq = tail.indexOf('?');
  const ph = tail.indexOf('#');
  if (pq !== -1) pCut = Math.min(pCut, pq);
  if (ph !== -1) pCut = Math.min(pCut, ph);
  const pathRaw = tail.slice(0, pCut);
  if (pathRaw) {
    if (!rawPathSegmentsSafe(pathRaw)) return false;
    const decoded = decodeFixedPoint(pathRaw);
    if (decoded === null || !decodedPathSafe(decoded)) return false;
  }
  return true;
}

function isSafeEndpoint(input) {
  return isSafeHttpsUrl(input) || isSafeRootRelative(input);
}

/* ============================================================
 * HTML entity decoding
 * ============================================================ */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…',
  mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’',
  ldquo: '“', rdquo: '”', laquo: '«', raquo: '»',
  times: '×', divide: '÷', plusmn: '±', micro: 'µ',
  para: '¶', sect: '§', deg: '°', sup2: '²', sup3: '³',
  frac14: '¼', frac12: '½', frac34: '¾',
  acute: '´', cedil: '¸', macr: '¯', middot: '·',
  agrave: 'à', aacute: 'á', acirc: 'â', atilde: 'ã',
  auml: 'ä', aring: 'å', aelig: 'æ', ccedil: 'ç',
  egrave: 'è', eacute: 'é', ecirc: 'ê', euml: 'ë',
  igrave: 'ì', iacute: 'í', icirc: 'î', iuml: 'ï',
  ntilde: 'ñ', ograve: 'ò', oacute: 'ó', ocirc: 'ô',
  otilde: 'õ', ouml: 'ö', ugrave: 'ù', uacute: 'ú',
  ucirc: 'û', uuml: 'ü', yacute: 'ý', thorn: 'þ',
  szlig: 'ß', yuml: 'ÿ', Agrave: 'À', Aacute: 'Á',
  Acirc: 'Â', Atilde: 'Ã', Auml: 'Ä', Aring: 'Å',
  AElig: 'Æ', Ccedil: 'Ç', Egrave: 'È', Eacute: 'É',
  Ecirc: 'Ê', Euml: 'Ë', Igrave: 'Ì', Iacute: 'Í',
  Icirc: 'Î', Iuml: 'Ï', Ntilde: 'Ñ', Ograve: 'Ò',
  Oacute: 'Ó', Ocirc: 'Ô', Otilde: 'Õ', Ouml: 'Ö',
  Ugrave: 'Ù', Uacute: 'Ú', Ucirc: 'Û', Uuml: 'Ü',
  Yacute: 'Ý', THORN: 'Þ',
  euro: '€', pound: '£', yen: '¥', cent: '¢',
  curren: '¤', brvbar: '¦', die: '¨', ordf: 'ª',
  ordm: 'º', not: '¬', shy: '­', uml: '¨',
  bull: '•', dagger: '†', Dagger: '‡', permil: '‰',
  prime: '′', Prime: '″', lsaquo: '‹', rsaquo: '›',
  oline: '‾', frasl: '⁄', weierp: '℘', image: 'ℑ',
  real: 'ℜ', alefsym: 'ℵ', larr: '←', uarr: '↑',
  rarr: '→', darr: '↓', harr: '↔', crarr: '↵',
  lceil: '⌈', rceil: '⌉', lfloor: '⌊', rfloor: '⌋',
  loz: '◊', spades: '♠', clubs: '♣', hearts: '♥',
  diams: '♦', iexcl: '¡', iquest: '¿', eth: 'ð',
  ETH: 'Ð', thorn_lower: 'þ', OElig: 'Œ', oelig: 'œ',
  Scaron: 'Š', scaron: 'š', Yuml: 'Ÿ', fnof: 'ƒ',
  circ: 'ˆ', tilde: '˜', ensp: ' ', emsp: ' ',
  thinsp: ' ', zwnj: '‌', zwj: '‍', lrm: '‎', rlm: '‏',
  sbquo: '‚', bdquo: '„', dagger_: '†',
  forall: '∀', part: '∂', exist: '∃', empty: '∅',
  nabla: '∇', isin: '∈', notin: '∉', ni: '∋',
  prod: '∏', sum: '∑', minus: '−', lowast: '∗',
  radic: '√', prop: '∝', infin: '∞', ang: '∠',
  and_: '∧', or: '∨', cap: '∩', cup: '∪',
  int_: '∫', there4: '∴', sim: '∼', cong: '≅',
  asymp: '≈', ne: '≠', equiv: '≡', le: '≤',
  ge: '≥', sub: '⊂', sup: '⊃', nsub: '⊄',
  sube: '⊆', supe: '⊇', oplus: '⊕', otimes: '⊗',
  perp: '⊥', sdot: '⋅',
};

const REPLACEMENT = '�';

function codePointToChars(cp) {
  if (cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff) || cp < 0) return REPLACEMENT;
  return String.fromCodePoint(cp);
}

function decodeHtmlEntitiesOnce(text) {
  let out = '';
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch !== '&') { out += ch; continue; }
    const semi = text.indexOf(';', i + 1);
    if (semi === -1 || semi - i > 32) { out += ch; continue; }
    const token = text.slice(i + 1, semi);
    if (token[0] === '#') {
      let cp = null;
      const body = token.slice(1);
      if (body[0] === 'x' || body[0] === 'X') {
        if (/^[0-9a-fA-F]+$/.test(body.slice(1))) cp = parseInt(body.slice(1), 16);
      } else if (/^\d+$/.test(body)) {
        cp = parseInt(body, 10);
      }
      if (cp === null) { out += ch; continue; }
      out += codePointToChars(cp);
      i = semi;
    } else {
      if (/^[a-zA-Z][a-zA-Z0-9]+$/.test(token) && Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, token)) {
        out += NAMED_ENTITIES[token];
        i = semi;
      } else {
        out += ch;
      }
    }
  }
  return out;
}

function decodeHtmlEntities(text) {
  let cur = text;
  for (let round = 0; round < 12; round++) {
    if (!cur.includes('&')) return cur;
    const next = decodeHtmlEntitiesOnce(cur);
    if (next === cur) return cur;
    cur = next;
  }
  return cur;
}

function escapeText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeAttr(s) {
  return escapeText(s).replace(/"/g, '&quot;');
}

/* ============================================================
 * HTML sanitizer
 * ============================================================ */

const DANGEROUS_TAGS = new Set([
  'applet', 'audio', 'base', 'button', 'canvas', 'embed', 'foreignobject',
  'form', 'frame', 'frameset', 'iframe', 'input', 'link', 'math', 'meta',
  'noembed', 'noframes', 'noscript', 'object', 'option', 'plaintext', 'script',
  'select', 'style', 'svg', 'template', 'textarea', 'title', 'video', 'xmp',
]);

const SAFE_TAGS = new Set([
  'a', 'b', 'blockquote', 'br', 'caption', 'code', 'dd', 'div', 'dl', 'dt',
  'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'li', 'ol',
  'p', 'pre', 's', 'small', 'span', 'strong', 'sub', 'sup', 'table', 'tbody',
  'td', 'th', 'thead', 'tfoot', 'tr', 'u', 'ul',
]);

const VOID_TAGS = new Set(['br', 'hr', 'img']);

const SAFE_ATTRS = new Set([
  'alt', 'aria-label', 'class', 'colspan', 'dir', 'height', 'id', 'lang',
  'role', 'rowspan', 'scope', 'title', 'width',
]);

const RAW_TEXT_TAGS = new Set(['script', 'style', 'textarea', 'title', 'xmp', 'plaintext', 'iframe', 'noembed', 'noframes', 'noscript']);

// Strip comments, CDATA, declarations and processing instructions at the raw level.
function stripMarkupNoise(text) {
  let out = '';
  let i = 0;
  while (i < text.length) {
    if (text[i] === '<') {
      const rest = text.slice(i);
      let m;
      if ((m = /^<!--[\s\S]*?-->/.exec(rest))) { i += m[0].length; continue; }
      if (/^<!--/.test(rest)) { i = text.length; continue; } // unclosed comment
      if ((m = /^<!\[CDATA\[([\s\S]*?)\]\]>/.exec(rest))) { i += m[0].length; continue; }
      if (/^<!\[CDATA\[/.test(rest)) { i = text.length; continue; }
      if ((m = /^<![^>]*>/.exec(rest))) { i += m[0].length; continue; }
      if (/^<!/.test(rest)) { i = text.length; continue; }
      if ((m = /^<\?[\s\S]*?\?>/.exec(rest))) { i += m[0].length; continue; }
      if (/^<\?/.test(rest)) { i = text.length; continue; }
    }
    out += text[i];
    i++;
  }
  return out;
}

function parseAttributes(body) {
  const attrs = [];
  const seen = new Set();
  const re = /([^\s=/>]+)(\s*=\s*("([^"]*)"|'([^']*)'|[^\s>]+))?/g;
  let m;
  while ((m = re.exec(body)) !== null) {
    const rawName = m[1];
    const name = decodeHtmlEntities(rawName).toLowerCase();
    if (seen.has(name)) continue;
    let value = '';
    if (m[2] !== undefined) {
      value = m[4] !== undefined ? m[4] : (m[5] !== undefined ? m[5] : m[3]);
      value = decodeHtmlEntities(value);
    }
    seen.add(name);
    attrs.push([name, value]);
  }
  return attrs;
}

function safeAnchorOrEndpoint(tag, name, value) {
  if (tag === 'a' && name === 'href') {
    if (/^#[\w.-]+$/.test(value)) return true;
    return isSafeEndpoint(value);
  }
  if (tag === 'img' && name === 'src') {
    return isSafeEndpoint(value);
  }
  return false;
}

// Decide whether a decoded dangerous element carries an active/executable
// payload rather than being an inert, display-only escaped fragment.
function dangerousElementIsActive(tagName, attrBody, innerText) {
  if (/^on[\w-]*\s*=/.test(attrBody) || /\son[\w-]*\s*=/.test(attrBody)) return true;
  if (/\b(?:href|src|action|formaction|data|poster)\s*=\s*["']?\s*(?:javascript|vbscript|data):/i.test(attrBody)) {
    return true;
  }
  if (tagName === 'script') {
    const t = innerText.trim();
    return t.length > 0; // a real script body is executable; an empty tag is not
  }
  if (tagName === 'style') {
    const t = innerText.toLowerCase();
    return t.includes('expression(') || t.includes('javascript:') ||
           t.includes('@import') || t.includes('url(');
  }
  return false;
}

const CLOSE_TAG_RE_CACHE = new Map();
function closeTagRegex(tagName) {
  let re = CLOSE_TAG_RE_CACHE.get(tagName);
  if (!re) {
    re = new RegExp(`</${tagName}\\s*>`, 'i');
    CLOSE_TAG_RE_CACHE.set(tagName, re);
  }
  return re;
}

// Given an already entity-decoded text fragment, remove any dangerous element
// subtrees that carry active payloads (they arrived encoded, e.g.
// &lt;script&gt;...&lt;/script&gt;). Inert encoded markup stays as escaped text,
// and safe encoded tags are never promoted to real elements.
function stripDangerousFromDecodedText(text) {
  let out = '';
  const stripStack = [];
  let i = 0;
  while (i < text.length) {
    if (text[i] !== '<') {
      if (stripStack.length === 0) out += escapeText(text[i]);
      i++;
      continue;
    }
    const close = text[i + 1] === '/';
    const gt = text.indexOf('>', i + 1);
    if (gt === -1) {
      if (stripStack.length === 0) out += escapeText(text.slice(i));
      break;
    }
    const inner = text.slice(i + (close ? 2 : 1), gt).trim();
    if (!inner) {
      if (stripStack.length === 0) out += escapeText(text[i]);
      i = gt + 1;
      continue;
    }
    const selfClose = text[gt - 1] === '/';
    const tagBody = selfClose ? inner.slice(0, -1).trim() : inner;
    const sp = tagBody.search(/\s/);
    const tagName = (sp === -1 ? tagBody : tagBody.slice(0, sp)).toLowerCase();
    const attrBody = sp === -1 ? '' : tagBody.slice(sp + 1);

    if (close) {
      if (stripStack.length && stripStack[stripStack.length - 1] === tagName) {
        stripStack.pop();
      } else if (stripStack.length === 0) {
        // A standalone encoded closing tag carries no payload on its own.
        out += escapeText(text.slice(i, gt + 1));
      }
      i = gt + 1;
      continue;
    }
    if (!/^[a-zA-Z][a-zA-Z0-9]*$/.test(tagName)) {
      if (stripStack.length === 0) out += escapeText(text[i]);
      i = gt + 1;
      continue;
    }

    if (DANGEROUS_TAGS.has(tagName)) {
      const closeRe = closeTagRegex(tagName);
      const cm = closeRe.exec(text.slice(gt + 1));
      if (cm === null) {
        // No closing tag: only the opening tag itself can carry a payload.
        if (dangerousElementIsActive(tagName, attrBody, '')) {
          i = gt + 1;
        } else {
          if (stripStack.length === 0) out += escapeText(text.slice(i, gt + 1));
          i = gt + 1;
        }
      } else {
        const closeEnd = gt + 1 + cm.index + cm[0].length;
        const innerText = text.slice(gt + 1, gt + 1 + cm.index);
        if (dangerousElementIsActive(tagName, attrBody, innerText)) {
          i = closeEnd; // drop the whole active dangerous subtree
        } else {
          if (stripStack.length === 0) out += escapeText(text.slice(i, closeEnd));
          i = closeEnd;
        }
      }
      continue;
    }

    // Encoded safe tags are not promoted to real elements, but their attributes
    // are still filtered so encoded event handlers/dangerous URLs are removed.
    if (stripStack.length === 0) {
      if (SAFE_TAGS.has(tagName)) {
        const kept = [];
        for (const [name, value] of parseAttributes(attrBody)) {
          if (hasControlOrFormat(name)) continue;
          if (/^on/i.test(name) || name === 'style') continue;
          if (SAFE_ATTRS.has(name)) {
            kept.push(` ${name}="${escapeAttr(value)}"`);
          } else if (name === 'href' || name === 'src') {
            if (safeAnchorOrEndpoint(tagName, name, value)) {
              kept.push(` ${name}="${escapeAttr(value)}"`);
            }
          }
        }
        out += escapeText(`<${tagName}${kept.join('')}>`).replace(/"/g, '&quot;');
      } else {
        out += escapeText(text.slice(i, gt + 1));
      }
    }
    i = gt + 1;
  }
  return out;
}

// Process a raw (still entity-encoded) text node: decode to fixed point, strip
// any encoded dangerous subtrees and emit safe escaped text.
function emitTextNode(rawText) {
  return stripDangerousFromDecodedText(decodeHtmlEntities(rawText));
}

// One structural pass over noise-stripped markup. Real tags drive structure;
// text nodes are entity-decoded separately so legitimate escaped text survives.
function sanitizePass(text) {
  let out = '';
  const stack = [];
  const stripStack = [];
  let textStart = 0;
  const flushText = (end) => {
    if (stripStack.length === 0 && end > textStart) {
      out += emitTextNode(text.slice(textStart, end));
    }
    textStart = end;
  };
  let i = 0;
  while (i < text.length) {
    const ch = text[i];
    if (ch !== '<') {
      i++;
      continue;
    }
    const close = text[i + 1] === '/';
    const gt = text.indexOf('>', i + 1);
    if (gt === -1) { // malformed trailing markup: keep preceding text, drop rest
      flushText(i);
      break;
    }
    flushText(i);
    const inner = text.slice(i + (close ? 2 : 1), gt).trim();
    if (!inner) { i = gt + 1; textStart = i; continue; }
    const selfClose = text[gt - 1] === '/';
    const tagBody = selfClose ? inner.slice(0, -1).trim() : inner;
    const sp = tagBody.search(/\s/);
    const tagName = (sp === -1 ? tagBody : tagBody.slice(0, sp)).toLowerCase();
    const attrBody = sp === -1 ? '' : tagBody.slice(sp + 1);

    if (close) {
      if (stripStack.length && stripStack[stripStack.length - 1] === tagName) {
        stripStack.pop();
      } else if (stripStack.length === 0 && SAFE_TAGS.has(tagName)) {
        for (let k = stack.length - 1; k >= 0; k--) {
          if (stack[k] === tagName) {
            for (let k2 = stack.length - 1; k2 >= k; k2--) out += `</${stack[k2]}>`;
            stack.length = k;
            break;
          }
        }
      }
      i = gt + 1;
      textStart = i;
      continue;
    }

    if (!/^[a-zA-Z][a-zA-Z0-9]*$/.test(tagName)) { i = gt + 1; textStart = i; continue; }

    if (DANGEROUS_TAGS.has(tagName)) {
      if (RAW_TEXT_TAGS.has(tagName)) {
        // Raw-text elements only close on their literal closing tag.
        const re = closeTagRegex(tagName);
        const mm = re.exec(text.slice(gt + 1));
        i = mm === null ? text.length : gt + 1 + mm.index + mm[0].length;
      } else {
        stripStack.push(tagName);
        i = gt + 1;
      }
      textStart = i;
      continue;
    }

    if (stripStack.length) { i = gt + 1; textStart = i; continue; }

    if (!SAFE_TAGS.has(tagName)) { i = gt + 1; textStart = i; continue; }

    const attrs = parseAttributes(attrBody);
    const kept = [];
    for (const [name, value] of attrs) {
      if (hasControlOrFormat(name)) continue;
      if (/^on/i.test(name)) continue;
      if (name === 'style') continue;
      if (SAFE_ATTRS.has(name)) {
        kept.push(` ${name}="${escapeAttr(value)}"`);
      } else if ((name === 'href' || name === 'src')) {
        if (safeAnchorOrEndpoint(tagName, name, value)) {
          kept.push(` ${name}="${escapeAttr(value)}"`);
        }
      }
    }
    out += `<${tagName}${kept.join('')}>`;
    if (!VOID_TAGS.has(tagName) && !selfClose) stack.push(tagName);
    i = gt + 1;
    textStart = i;
  }
  flushText(text.length);
  for (let k = stack.length - 1; k >= 0; k--) out += `</${stack[k]}>`;
  return out;
}

export function sanitizeHtml(input) {
  if (typeof input !== 'string') return null;
  // Structural noise is removed on the raw input; the structural parser only
  // treats real '<' characters as markup. Text nodes are entity-decoded on
  // emission, so legitimate escaped text survives while multi-layer encoded
  // dangerous tag subtrees are still detected and stripped.
  const noNoise = stripMarkupNoise(input);
  return sanitizePass(noNoise);
}

/* ============================================================
 * CSS sanitizer
 * ============================================================ */

const CSS_EXACT_PROPS = new Set([
  'align-items', 'background', 'background-color', 'box-shadow', 'box-sizing',
  'color', 'display', 'gap', 'grid-template-columns', 'height', 'width',
  'justify-content', 'letter-spacing', 'line-height', 'list-style-type',
  'opacity', 'text-align', 'text-decoration', 'text-overflow', 'text-transform',
  'vertical-align', 'white-space', 'word-break',
]);

function cssPropertyAllowed(prop) {
  if (CSS_EXACT_PROPS.has(prop)) return true;
  if (prop.startsWith('border')) {
    const rest = prop.slice(6);
    return rest === '' ||
      ['-top', '-right', '-bottom', '-left'].some(side =>
        rest === side || rest === `${side}-color` ||
        rest === `${side}-width` || rest === `${side}-style` ||
        rest === '-color' || rest === '-width' || rest === '-style' ||
        rest === '-radius');
  }
  if (prop.startsWith('flex')) return true;
  if (prop.startsWith('font')) return true;
  if (prop.startsWith('margin')) return true;
  if (prop.startsWith('padding')) return true;
  if (prop.startsWith('overflow')) return true;
  if (prop.startsWith('min-') || prop.startsWith('max-')) {
    return prop.endsWith('height') || prop.endsWith('width');
  }
  return false;
}

const SAFE_CSS_FUNCS = new Set([
  'calc', 'clamp', 'hsl', 'hsla', 'max', 'min', 'repeat', 'rgb', 'rgba',
]);

function cssValueSafe(value) {
  if (!value) return false;
  if (hasControlOrFormat(value)) return false;
  const lower = value.toLowerCase();
  if (lower.includes('url(') || lower.includes('image-set(') ||
      lower.includes('expression(') || lower.includes('javascript:') ||
      lower.includes('vbscript:') || lower.includes('data:') ||
      lower.includes('behavior') || lower.includes('-moz-binding') ||
      lower.includes('@import') || lower.includes('</')) {
    return false;
  }
  if (!/^[\w\s.,#%()+\-/'"]*$/.test(value)) return false;
  const funcRe = /([a-zA-Z-][\w-]*)\s*\(/g;
  let m;
  while ((m = funcRe.exec(value)) !== null) {
    if (!SAFE_CSS_FUNCS.has(m[1].toLowerCase())) return false;
  }
  return true;
}

function stripCssComments(text) {
  let out = '';
  let i = 0;
  while (i < text.length) {
    if (text[i] === '/' && text[i + 1] === '*') {
      const end = text.indexOf('*/', i + 2);
      i = end === -1 ? text.length : end + 2;
      continue;
    }
    out += text[i];
    i++;
  }
  return out;
}

function decodeCssEscapes(text) {
  return text.replace(/\\(?:([0-9a-fA-F]{1,6})\s?|([\s\S]))/g, (m, hex, single) => {
    if (hex !== undefined) {
      const cp = parseInt(hex, 16);
      return codePointToChars(cp);
    }
    return single;
  });
}

// Split top-level declarations on ';' (and block boundaries) while honoring
// quotes, parens and braces; at-rule blocks such as @media {...} are skipped.
function splitTopDeclarations(text) {
  const decls = [];
  let depth = 0;
  let quote = '';
  let buf = '';
  const flush = () => {
    if (buf.trim()) decls.push(buf);
    buf = '';
  };
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quote) {
      buf += ch;
      if (ch === quote && text[i - 1] !== '\\') quote = '';
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; buf += ch; continue; }
    if (ch === '{' || ch === '(' || ch === '[') { depth++; buf += ch; continue; }
    if (ch === '}' || ch === ')' || ch === ']') {
      depth--;
      buf += ch;
      if (depth === 0 && ch === '}') flush(); // end of an at-rule block
      continue;
    }
    if (ch === ';' && depth === 0) {
      flush();
      continue;
    }
    buf += ch;
  }
  flush();
  return decls;
}

export function sanitizeCss(input) {
  if (typeof input !== 'string') return null;
  const noComments = stripCssComments(input);
  const decoded = stripCssComments(decodeCssEscapes(noComments));
  const kept = [];
  for (const raw of splitTopDeclarations(decoded)) {
    const decl = raw.trim();
    if (!decl || decl.startsWith('@') || decl.includes('{') || decl.includes('}')) continue;
    const ci = decl.indexOf(':');
    if (ci === -1) continue;
    const prop = decl.slice(0, ci).trim().toLowerCase();
    const value = decl.slice(ci + 1).trim();
    if (!/^[a-z][a-z0-9-]*$/.test(prop)) continue;
    if (!cssPropertyAllowed(prop)) continue;
    if (!cssValueSafe(value)) continue;
    kept.push(`${prop}: ${value}`);
  }
  return kept.join('; ');
}

/* ============================================================
 * Policy sanitization
 * ============================================================ */

const CABIN_WHITELIST = new Set([
  'POWER_CABLE', 'GAS_PIPELINE', 'WATER_MAIN', 'THERMAL_PIPE', 'TELECOM_DUCT',
]);

const MODE_WHITELIST = new Set([
  'rail-autonomous', 'wheeled-escort', 'explosion-proof-manual',
]);

const HEADER_TOKEN = /^[A-Za-z0-9!#$%&'*+.^_`|~-]+$/;

function sanitizeControlHeaders(value, removed) {
  if (!isPlainObject(value)) {
    removed.headers++;
    return undefined;
  }
  // Strip reserved keys first; they never participate in collision statistics.
  const entries = [];
  for (const [k, v] of Object.entries(value)) {
    if (RESERVED_KEYS.has(k)) {
      removed.keys++;
      continue;
    }
    entries.push([k, v]);
  }
  const lowerCounts = new Map();
  for (const [k] of entries) {
    const lk = k.toLowerCase();
    lowerCounts.set(lk, (lowerCounts.get(lk) || 0) + 1);
  }
  const out = {};
  for (const [k, v] of entries) {
    const lk = k.toLowerCase();
    if (lowerCounts.get(lk) > 1) { removed.headers++; continue; }
    if (!HEADER_TOKEN.test(k)) { removed.headers++; continue; }
    if (typeof v !== 'string') { removed.headers++; continue; }
    if (v.includes('\r') || v.includes('\n') || v.includes('\0')) {
      removed.headers++;
      continue;
    }
    out[k] = v;
  }
  return out;
}

function sanitizeCabinTypes(value, removed) {
  if (!Array.isArray(value)) {
    removed.cabins++;
    return undefined;
  }
  const kept = [];
  const seen = new Set();
  for (const entry of value) {
    if (typeof entry !== 'string') { removed.cabins++; continue; }
    const cabin = entry.trim().toUpperCase();
    if (!CABIN_WHITELIST.has(cabin)) { removed.cabins++; continue; }
    if (seen.has(cabin)) continue;
    seen.add(cabin);
    kept.push(cabin);
  }
  return kept;
}

function cleanNode(value, removed) {
  if (Array.isArray(value)) {
    const out = [];
    for (const item of value) {
      const cleaned = cleanNode(item, removed);
      if (cleaned !== undefined) out.push(cleaned);
    }
    return out;
  }
  if (!isPlainObject(value)) return value;

  const out = {};
  for (const [key, item] of Object.entries(value)) {
    if (RESERVED_KEYS.has(key)) {
      removed.keys++;
      continue;
    }
    if (key === 'robotTelemetryUrl') {
      if (typeof item === 'string' && isSafeHttpsUrl(item)) out[key] = item;
      else removed.endpoints++;
    } else if (key === 'workOrderGuideUrl' || key === 'cabinMapUrl') {
      if (typeof item === 'string' && isSafeEndpoint(item)) out[key] = item;
      else removed.endpoints++;
    } else if (key === 'cabinTypes') {
      const cleaned = sanitizeCabinTypes(item, removed);
      if (cleaned !== undefined) out[key] = cleaned;
    } else if (key === 'admissionMode') {
      if (typeof item === 'string' && MODE_WHITELIST.has(item.trim().toLowerCase())) {
        out[key] = item.trim().toLowerCase();
      } else {
        removed.modes++;
      }
    } else if (key === 'controlHeaders') {
      const cleaned = sanitizeControlHeaders(item, removed);
      if (cleaned !== undefined) out[key] = cleaned;
    } else if (key === 'workNoticeHtml' || key === 'gasAlertHtml') {
      if (typeof item === 'string') out[key] = sanitizeHtml(item);
      // non-string: remove the field silently
    } else if (key === 'patrolPanelCss') {
      if (typeof item === 'string') out[key] = sanitizeCss(item);
    } else {
      const cleaned = cleanNode(item, removed);
      if (cleaned !== undefined) out[key] = cleaned;
    }
  }
  return out;
}

/* ------------------------------------------------------------
 * Topology: duplicate compartments and relay cycles
 * ------------------------------------------------------------ */

function normalizeCompartmentNo(raw) {
  if (typeof raw !== 'string') return null;
  let s = raw.trim();
  if (!s) return null;
  s = s.replace(/\s+/gu, '-').replace(/-+/g, '-').toUpperCase();
  return s || null;
}

function enumerateCycles(nodes, edges) {
  const adj = new Map();
  for (const n of nodes) adj.set(n, []);
  for (const [from, to] of edges) {
    if (adj.has(from) && adj.has(to)) adj.get(from).push(to);
  }
  for (const list of adj.values()) list.sort();
  const cycles = [];
  const seenCycle = new Set();

  function rotate(cyc) {
    // cyc nodes without the closing duplicate; rotate to smallest node first.
    let minIdx = 0;
    for (let i = 1; i < cyc.length; i++) {
      if (cyc[i] < cyc[minIdx]) minIdx = i;
    }
    const rotated = cyc.slice(minIdx).concat(cyc.slice(0, minIdx));
    return rotated.concat([rotated[0]]);
  }

  function dfs(start, current, path, onPath) {
    for (const next of adj.get(current)) {
      if (next < start) continue; // canonical: smallest node starts the cycle
      if (next === start) {
        const closed = rotate(path.slice());
        const sig = closed.join('>');
        if (!seenCycle.has(sig)) {
          seenCycle.add(sig);
          cycles.push(closed);
        }
        continue;
      }
      if (onPath.has(next)) continue;
      onPath.add(next);
      path.push(next);
      dfs(start, next, path, onPath);
      path.pop();
      onPath.delete(next);
    }
  }

  for (const start of nodes.slice().sort()) {
    const onPath = new Set([start]);
    dfs(start, start, [start], onPath);
  }
  return cycles;
}

function analyzeTopology(policies) {
  const zones = new Map();
  for (const p of policies) {
    if (!isPlainObject(p)) continue;
    if (typeof p.id !== 'string' || !p.id) continue;
    if (typeof p.zoneCode !== 'string' || !p.zoneCode) continue;
    if (!zones.has(p.zoneCode)) zones.set(p.zoneCode, []);
    zones.get(p.zoneCode).push(p);
  }

  const duplicate_compartments = [];
  const relay_cycles = [];

  const zoneNames = Array.from(zones.keys()).sort();
  for (const zoneCode of zoneNames) {
    const zonePolicies = zones.get(zoneCode);
    // compartmentNo -> Map(normalized -> Set(policyId))
    const holders = new Map();
    for (const p of zonePolicies) {
      if (!Array.isArray(p.compartments)) continue;
      for (const c of p.compartments) {
        if (!isPlainObject(c)) continue;
        const norm = normalizeCompartmentNo(c.compartmentNo);
        if (norm === null) continue;
        if (!holders.has(norm)) holders.set(norm, new Set());
        holders.get(norm).add(p.id);
      }
    }
    const compNums = Array.from(holders.keys()).sort();
    for (const compartmentNo of compNums) {
      const ids = Array.from(holders.get(compartmentNo)).sort();
      if (ids.length >= 2) {
        duplicate_compartments.push({ zoneCode, compartmentNo, policies: ids });
      }
    }

    // Relay graph within the zone.
    const nodeSet = new Set(zonePolicies.map(p => p.id));
    const edges = [];
    for (const p of zonePolicies) {
      if (!Array.isArray(p.emergencyRelays)) continue;
      for (const target of p.emergencyRelays) {
        if (typeof target !== 'string') continue;
        if (nodeSet.has(target)) edges.push([p.id, target]);
      }
    }
    const cycles = enumerateCycles(Array.from(nodeSet), edges);
    for (const cycle of cycles) relay_cycles.push({ zoneCode, cycle });
  }

  relay_cycles.sort((a, b) => {
    const ta = [a.zoneCode].concat(a.cycle);
    const tb = [b.zoneCode].concat(b.cycle);
    for (let i = 0; i < Math.max(ta.length, tb.length); i++) {
      if (ta[i] === tb[i]) continue;
      if (ta[i] === undefined) return -1;
      if (tb[i] === undefined) return 1;
      return ta[i] < tb[i] ? -1 : 1;
    }
    return 0;
  });

  return { duplicate_compartments, relay_cycles };
}

export function cleanPatrolPolicies(configObj) {
  if (!isPlainObject(configObj)) {
    throw new Error('cleanPatrolPolicies expects a plain object');
  }
  const removed = { endpoints: 0, cabins: 0, modes: 0, headers: 0, keys: 0 };
  const config = cleanNode(configObj, removed);
  const policies = Array.isArray(config.policies) ? config.policies : [];
  const { duplicate_compartments, relay_cycles } = analyzeTopology(policies);
  return { ok: true, config, removed, duplicate_compartments, relay_cycles };
}

/* ============================================================
 * Gallery distribution audit
 * ============================================================ */

const MANIFEST_NAME = 'gallery-ops-manifest.json';
const SCRIPT_EXT = /\.(mjs|cjs|js)$/i;
const SRI_RE = /^([a-z][a-z\d]*)-(\S+)$/;
const SRI_STRENGTH = { sha512: 3, sha384: 2, sha256: 1 };
const SRI_BYTES = { sha512: 64, sha384: 48, sha256: 32 };

// Recursively collect regular files (never following symlinks), POSIX relative paths.
function collectRegularFiles(rootDir) {
  const found = [];
  const walk = (dir, relPrefix) => {
    let entries;
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const ent of entries) {
      const rel = relPrefix ? `${relPrefix}/${ent.name}` : ent.name;
      if (ent.isSymbolicLink()) continue;
      if (ent.isDirectory()) {
        walk(join(dir, ent.name), rel);
      } else if (ent.isFile()) {
        found.push(rel);
      }
    }
  };
  walk(rootDir, '');
  return found;
}

function isSafeRelativeRef(ref) {
  if (typeof ref !== 'string' || ref.length === 0) return false;
  if (ref.includes('\\') || hasControlOrFormat(ref) || hasWhitespace(ref)) return false;
  if (ref.startsWith('/')) return false;
  if (ref.includes('://')) return false;
  const norm = posix.normalize(ref);
  if (norm === '..' || norm.startsWith('../') || norm === '.' || norm.startsWith('./../')) return false;
  if (posix.isAbsolute(norm)) return false;
  return true;
}

// Resolve a safe relative reference against root; returns absolute path inside root or null.
function resolveInside(rootDir, ref) {
  if (!isSafeRelativeRef(ref)) return null;
  const abs = resolve(rootDir, ref.split('/').join(sep));
  const rel = relative(rootDir, abs);
  if (rel === '' || rel.startsWith('..') || rel.startsWith(sep)) return null;
  return abs;
}

function isRegularNonSymlink(absPath) {
  let st;
  try {
    st = lstatSync(absPath);
  } catch {
    return false;
  }
  return st.isFile();
}

function canonicalBase64(b64) {
  if (typeof b64 !== 'string' || b64.length === 0) return false;
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(b64)) return false;
  if (b64.length % 4 !== 0) return false;
  let bin;
  try {
    bin = Buffer.from(b64, 'base64');
  } catch {
    return false;
  }
  return bin.toString('base64') === b64;
}

function evaluateIntegrity(integrity, body) {
  if (integrity === undefined || integrity === null ||
      (typeof integrity === 'string' && integrity.trim() === '')) {
    return 'missing';
  }
  if (typeof integrity !== 'string') return 'malformed';
  const tokens = integrity.trim().split(/\s+/);
  let sawMalformed = false;
  const strong = [];
  for (const token of tokens) {
    const m = SRI_RE.exec(token);
    if (!m) { sawMalformed = true; continue; }
    const alg = m[1];
    const b64 = m[2];
    if (!SRI_STRENGTH[alg]) continue; // weak/unsupported algorithm
    if (!canonicalBase64(b64)) { sawMalformed = true; continue; }
    const bin = Buffer.from(b64, 'base64');
    if (bin.length !== SRI_BYTES[alg]) { sawMalformed = true; continue; }
    strong.push({ alg, b64, level: SRI_STRENGTH[alg] });
  }
  if (strong.length === 0) {
    return sawMalformed ? 'malformed' : 'weak_algorithm';
  }
  const maxLevel = Math.max(...strong.map(s => s.level));
  const strongest = strong.filter(s => s.level === maxLevel);
  for (const s of strongest) {
    const actual = createHash(s.alg).update(body).digest('base64');
    if (actual === s.b64) return null; // compliant
  }
  return 'mismatch';
}

export function auditGalleryDist(directory) {
  const root = resolve(directory);
  const manifest = JSON.parse(readFileSync(join(root, MANIFEST_NAME), 'utf8'));
  const chunks = isPlainObject(manifest) && isPlainObject(manifest.chunks) ? manifest.chunks : {};

  const diskFiles = new Set(collectRegularFiles(root));
  const broken_refs = [];
  const brokenKeys = new Set();
  const sri_issues = [];
  const referenced = new Set([MANIFEST_NAME]);
  const validFiles = new Set();
  const chunkNames = new Set(Object.keys(chunks));

  const markBroken = (chunk, ref) => {
    const key = `${chunk}\u0000${ref}`;
    if (brokenKeys.has(key)) return;
    brokenKeys.add(key);
    broken_refs.push({ chunk, path: ref });
  };

  for (const [id, spec] of Object.entries(chunks)) {
    if (!isPlainObject(spec)) continue;

    // file integrity + existence
    let fileRef = null;
    if (Object.prototype.hasOwnProperty.call(spec, 'file') && spec.file !== undefined) {
      fileRef = spec.file;
      const abs = isSafeRelativeRef(fileRef) ? resolveInside(root, fileRef) : null;
      const okFile = abs !== null && isRegularNonSymlink(abs) && diskFiles.has(fileRef);
      if (!okFile) {
        markBroken(id, typeof fileRef === 'string' ? fileRef : String(fileRef));
      } else {
        referenced.add(fileRef);
        validFiles.add(fileRef);
        const body = readFileSync(abs);
        const reason = evaluateIntegrity(spec.integrity, body);
        if (reason) sri_issues.push({ chunk: id, path: fileRef, reason });
      }
    }

    // assets
    if (spec.assets !== undefined) {
      const assets = Array.isArray(spec.assets) ? spec.assets : [];
      for (const asset of assets) {
        const ref = asset;
        if (typeof ref !== 'string') {
          markBroken(id, String(ref));
          continue;
        }
        const abs = resolveInside(root, ref);
        if (abs === null || !isRegularNonSymlink(abs) || !diskFiles.has(ref)) {
          markBroken(id, ref);
          continue;
        }
        referenced.add(ref);
        validFiles.add(ref);
      }
    }
  }

  // Orphan assets: regular files not referenced, excluding manifest and .map files.
  const orphan_assets = Array.from(diskFiles).filter(name => {
    if (referenced.has(name)) return false;
    if (name === MANIFEST_NAME) return false;
    if (/\.map$/i.test(name)) return false;
    return true;
  }).sort();

  broken_refs.sort((a, b) => (a.chunk === b.chunk
    ? (a.path < b.path ? -1 : a.path > b.path ? 1 : 0)
    : (a.chunk < b.chunk ? -1 : 1)));
  sri_issues.sort((a, b) => (a.chunk === b.chunk
    ? (a.path < b.path ? -1 : a.path > b.path ? 1 : 0)
    : (a.chunk < b.chunk ? -1 : 1)));

  // Module cycles from imports restricted to defined chunks.
  const moduleEdges = [];
  for (const [id, spec] of Object.entries(chunks)) {
    if (!isPlainObject(spec) || !Array.isArray(spec.imports)) continue;
    for (const imp of spec.imports) {
      if (typeof imp === 'string' && chunkNames.has(imp)) moduleEdges.push([id, imp]);
    }
  }
  const moduleCyclesRaw = enumerateCycles(Array.from(chunkNames), moduleEdges);
  const module_cycles = moduleCyclesRaw.map(cycle => ({ cycle }));

  const credential_locations = auditCredentials(root, validFiles);

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}

/* ============================================================
 * Credential leakage + SourceMap v3 reverse tracing
 * ============================================================ */

const CRED_RE = /\bTUNNEL_KEY_[A-Z0-9]{16,}\b/g;
const B64_RE = /^[A-Za-z0-9+/]+={0,2}$/;
const INLINE_MAP_RE = /^data:application\/json((?:;[\w-]+=[\w.-]+)*);base64,([\s\S]*)$/;

// Extract the last sourceMappingURL directive appearing inside comments only.
function extractSourceMappingUrl(code) {
  let directive = null;
  let i = 0;
  const n = code.length;
  let stringQuote = '';
  while (i < n) {
    const ch = code[i];
    if (stringQuote) {
      if (ch === '\\') { i += 2; continue; }
      if (ch === stringQuote) stringQuote = '';
      i++;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === '`') { stringQuote = ch; i++; continue; }
    if (ch === '/' && code[i + 1] === '/') {
      const end = code.indexOf('\n', i + 2);
      const stop = end === -1 ? n : end;
      const line = code.slice(i + 2, stop);
      const m = /[#@]\s*sourceMappingURL\s*=\s*(\S+)\s*$/.exec(line);
      if (m) directive = m[1];
      i = stop;
      continue;
    }
    if (ch === '/' && code[i + 1] === '*') {
      const end = code.indexOf('*/', i + 2);
      const stop = end === -1 ? n : end + 2;
      const block = code.slice(i + 2, end === -1 ? n : end);
      const m = /[#@]\s*sourceMappingURL\s*=\s*(\S+)\s*$/.exec(block.trim());
      if (m) directive = m[1];
      i = stop;
      continue;
    }
    i++;
  }
  return directive;
}

const VLQ_CHAR = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_LOOKUP = new Map();
for (let i = 0; i < VLQ_CHAR.length; i++) VLQ_LOOKUP.set(VLQ_CHAR[i], i);
const VLQ_BASE_SHIFT = 5;
const VLQ_BASE = 1 << 5;
const VLQ_CONTINUATION = VLQ_BASE;
const VLQ_DIGIT_MASK = VLQ_BASE - 1;

function decodeVlq(str, indexIn) {
  let result = 0;
  let shift = 0;
  let i = indexIn;
  for (;;) {
    if (i >= str.length) return null;
    const digit = VLQ_LOOKUP.get(str[i]);
    if (digit === undefined) return null;
    i++;
    const cont = (digit & VLQ_CONTINUATION) !== 0;
    result += (digit & VLQ_DIGIT_MASK) << shift;
    if (!cont) break;
    shift += VLQ_BASE_SHIFT;
    if (shift > 30) return null;
  }
  const negate = (result & 1) === 1;
  result >>= 1;
  return { value: negate ? -result : result, next: i };
}

// Parse a flat (non-indexed) source map into per-generated-line sorted segments.
function parseFlatMappings(map) {
  const lines = String(map.mappings || '').split(';');
  const out = [];
  let genLine = 0;
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  for (let lineNo = 0; lineNo < lines.length; lineNo++) {
    const line = lines[lineNo];
    const saved = { genLine, srcIdx, srcLine, srcCol, nameIdx };
    const segs = [];
    let genCol = 0;
    let ok = true;
    if (line.length) {
      const fields = line.split(',');
      for (const field of fields) {
        const r0 = decodeVlq(field, 0);
        if (r0 === null) { ok = false; break; }
        genCol += r0.value;
        if (genCol < 0) { ok = false; break; }
        const seg = { genCol };
        let pos = r0.next;
        if (field.length > pos) {
          const r1 = decodeVlq(field, pos);
          if (r1 === null) { ok = false; break; }
          srcIdx += r1.value;
          pos = r1.next;
          const r2 = decodeVlq(field, pos);
          if (r2 === null) { ok = false; break; }
          srcLine += r2.value;
          pos = r2.next;
          const r3 = decodeVlq(field, pos);
          if (r3 === null) { ok = false; break; }
          srcCol += r3.value;
          pos = r3.next;
          if (srcIdx < 0 || srcLine < 0 || srcCol < 0) { ok = false; break; }
          seg.srcIdx = srcIdx;
          seg.srcLine = srcLine;
          seg.srcCol = srcCol;
          if (field.length > pos) {
            const r4 = decodeVlq(field, pos);
            if (r4 === null) { ok = false; break; }
            nameIdx += r4.value;
            pos = r4.next;
            if (nameIdx < 0) { ok = false; break; }
            seg.nameIdx = nameIdx;
          }
          // A mapping segment may have 1, 4 or 5 fields, never 2 or 3.
          if (field.length > pos) { ok = false; break; }
        }
        segs.push(seg);
      }
    }
    if (!ok) {
      // Roll back the whole line: state before this line is retained, line unmapped.
      genLine = saved.genLine;
      srcIdx = saved.srcIdx;
      srcLine = saved.srcLine;
      srcCol = saved.srcCol;
      nameIdx = saved.nameIdx;
      out.push([]);
    } else {
      if (segs.some((s, k) => k > 0 && s.genCol <= segs[k - 1].genCol)) {
        genLine = saved.genLine;
        srcIdx = saved.srcIdx;
        srcLine = saved.srcLine;
        srcCol = saved.srcCol;
        nameIdx = saved.nameIdx;
        out.push([]);
      } else {
        out.push(segs);
        genLine++;
      }
    }
  }
  return out;
}

function mergeSourceRoot(sourceRoot, source) {
  if (typeof source !== 'string') return source;
  if (!sourceRoot) return source;
  if (/^[a-zA-Z][a-zA-Z\d+.-]*:\/\//.test(source) || source.startsWith('//')) return source;
  if (source.startsWith('/')) return source;
  return posix.join(sourceRoot.replace(/\/?$/, '/'), source);
}

function loadMapObject(rawText) {
  const obj = JSON.parse(rawText);
  if (!isPlainObject(obj) || obj.version !== 3) return null;
  return obj;
}

// Build a unified segment list [{genLine,genCol,srcIdx,srcLine,srcCol}] from any v3 map.
function buildSegmentIndex(rootDir, map, mapDir, cache, visiting) {
  const segments = [];
  const sources = [];
  const sourcesContent = [];

  function ingest(obj, baseLine, baseColumn, currentMapDir, depth) {
    if (depth > 16) return;
    if (Array.isArray(obj.sections)) {
      let prevLine = -1;
      let prevCol = -1;
      for (const section of obj.sections) {
        if (!isPlainObject(section) || !isPlainObject(section.offset)) return;
        const offLine = section.offset.line;
        const offCol = section.offset.column;
        if (!Number.isSafeInteger(offLine) || !Number.isSafeInteger(offCol) ||
            offLine < 0 || offCol < 0) {
          continue; // bad section isolated
        }
        if (offLine < prevLine || (offLine === prevLine && offCol <= prevCol)) continue;
        prevLine = offLine;
        prevCol = offCol;
        let child = null;
        let childDir = currentMapDir;
        if (Object.prototype.hasOwnProperty.call(section, 'map') &&
            Object.prototype.hasOwnProperty.call(section, 'url')) {
          continue; // conflicting section
        }
        if (section.map !== undefined) {
          if (!isPlainObject(section.map) || section.map.version !== 3) continue;
          child = section.map;
        } else if (section.url !== undefined) {
          if (typeof section.url !== 'string') continue;
          const loaded = loadExternalMap(rootDir, currentMapDir, section.url, cache, visiting);
          if (loaded === null) continue;
          child = loaded.obj;
          childDir = loaded.dir;
        } else {
          continue;
        }
        ingest(child, baseLine + offLine, baseColumn + offCol, childDir, depth + 1);
      }
      return;
    }
    if (typeof obj.mappings !== 'string') return;
    const baseSource = sources.length;
    const srcRoot = obj.sourceRoot || '';
    const list = Array.isArray(obj.sources) ? obj.sources : [];
    const contents = Array.isArray(obj.sourcesContent) ? obj.sourcesContent : [];
    for (let k = 0; k < list.length; k++) {
      sources.push(mergeSourceRoot(srcRoot, list[k]));
      sourcesContent.push(contents[k] !== undefined ? contents[k] : null);
    }
    const perLine = parseFlatMappings(obj);
    for (let lineNo = 0; lineNo < perLine.length; lineNo++) {
      for (const seg of perLine[lineNo]) {
        if (seg.srcIdx === undefined) {
          segments.push({ genLine: baseLine + lineNo, genCol: baseColumn + seg.genCol });
        } else {
          segments.push({
            genLine: baseLine + lineNo,
            genCol: baseColumn + seg.genCol,
            srcIdx: baseSource + seg.srcIdx,
            srcLine: seg.srcLine,
            srcCol: seg.srcCol,
          });
        }
      }
    }
  }

  ingest(map, 0, 0, mapDir, 0);
  segments.sort((a, b) => (a.genLine - b.genLine) || (a.genCol - b.genCol));
  return { segments, sources, sourcesContent };
}

function loadExternalMap(rootDir, mapDir, ref, cache, visiting) {
  let rel;
  if (ref.startsWith('/')) {
    rel = ref.slice(1);
  } else {
    rel = posix.normalize(posix.join(mapDir, ref));
  }
  if (rel === '' || rel.startsWith('..')) return null;
  if (visiting.has(rel)) return null; // cycle guard
  const abs = resolve(rootDir, rel.split('/').join(sep));
  const inside = relative(rootDir, abs);
  if (inside === '' || inside.startsWith('..') || inside.startsWith(sep)) return null;
  if (cache.has(rel)) {
    const cached = cache.get(rel);
    return cached === null ? null : { obj: cached, dir: posix.dirname(rel) };
  }
  visiting.add(rel);
  let text;
  try {
    if (!isRegularNonSymlink(abs)) { cache.set(rel, null); visiting.delete(rel); return null; }
    text = readFileSync(abs, 'utf8');
  } catch {
    cache.set(rel, null);
    visiting.delete(rel);
    return null;
  }
  let obj;
  try {
    obj = loadMapObject(text);
  } catch {
    obj = null;
  }
  cache.set(rel, obj);
  visiting.delete(rel);
  if (obj === null) return null;
  return { obj, dir: posix.dirname(rel) };
}

const LINE_SPLIT_RE = /\r\n|\n|\r| | /;

function auditCredentials(rootDir, validFiles) {
  const scripts = Array.from(validFiles).filter(f => SCRIPT_EXT.test(f)).sort();
  const results = [];

  for (const file of scripts) {
    const abs = resolve(rootDir, file.split('/').join(sep));
    const code = readFileSync(abs, 'utf8');
    const creds = [];
    CRED_RE.lastIndex = 0;
    let cm;
    while ((cm = CRED_RE.exec(code)) !== null) {
      creds.push({ token: cm[0], index: cm.index });
    }
    if (creds.length === 0) continue;

    const directive = extractSourceMappingUrl(code);
    let indexData = null;
    if (directive !== null) {
      const inline = INLINE_MAP_RE.exec(directive);
      if (inline) {
        const b64 = inline[2];
        if (B64_RE.test(b64) && b64.length % 4 === 0 &&
            Buffer.from(b64, 'base64').toString('base64') === b64) {
          try {
            const obj = loadMapObject(Buffer.from(b64, 'base64').toString('utf8'));
            if (obj !== null) {
              const cache = new Map();
              indexData = buildSegmentIndex(rootDir, obj, posix.dirname(file), cache, new Set());
            }
          } catch { /* malformed inline map: unmapped */ }
        }
      } else if (isSafeRelativeRef(directive) || directive.startsWith('/')) {
        const cache = new Map();
        const loaded = loadExternalMap(rootDir, posix.dirname(file), directive, cache, new Set());
        if (loaded !== null) {
          indexData = buildSegmentIndex(rootDir, loaded.obj, loaded.dir, cache, new Set());
        }
      }
    }

    // Generated lines for 1-based line/column in UTF-16 code units.
    const genLines = code.split(LINE_SPLIT_RE);
    const lineStart = [0];
    for (const ln of genLines.slice(0, -1)) {
      lineStart.push(lineStart[lineStart.length - 1] + ln.length + 1);
    }

    for (const cred of creds) {
      let line = 0;
      while (line + 1 < lineStart.length && lineStart[line + 1] <= cred.index) line++;
      const column = cred.index - lineStart[line] + 1; // 1-based
      const genLine0 = line;
      const genCol0 = column - 1;

      let source = null;
      let source_line = null;
      let source_column = null;
      let confirmed = false;

      if (indexData) {
        let chosen = null;
        for (const seg of indexData.segments) {
          if (seg.genLine < genLine0) continue;
          if (seg.genLine > genLine0) break;
          if (seg.genCol <= genCol0) chosen = seg;
          else break;
        }
        if (chosen && chosen.srcIdx !== undefined &&
            chosen.srcIdx < indexData.sources.length) {
          source = indexData.sources[chosen.srcIdx];
          source_line = chosen.srcLine + 1;
          source_column = chosen.srcCol + 1;
          const content = indexData.sourcesContent[chosen.srcIdx];
          if (typeof content === 'string') {
            const srcLines = content.split(LINE_SPLIT_RE);
            const target = srcLines[chosen.srcLine];
            if (target !== undefined) {
              const start = chosen.srcCol;
              const slice = target.slice(start, start + cred.token.length);
              if (slice === cred.token) {
                const before = start > 0 ? target[start - 1] : '';
                const afterPos = start + cred.token.length;
                const after = afterPos < target.length ? target[afterPos] : '';
                const wordChar = c => c !== '' && /\w/.test(c);
                if (!wordChar(before) && !wordChar(after)) confirmed = true;
              }
            }
          }
        }
      }

      results.push({
        file,
        line: line + 1,
        column,
        source,
        source_line,
        source_column,
        confirmed,
      });
    }
  }

  results.sort((a, b) => {
    const ka = [a.file, a.line, a.column, a.source ?? '', a.source_line ?? -1, a.source_column ?? -1];
    const kb = [b.file, b.line, b.column, b.source ?? '', b.source_line ?? -1, b.source_column ?? -1];
    for (let i = 0; i < ka.length; i++) {
      if (ka[i] === kb[i]) continue;
      return ka[i] < kb[i] ? -1 : 1;
    }
    return 0;
  });
  return results;
}

export function benchmark(configPath, directory) {
  const start = process.hrtime.bigint();
  const src = JSON.parse(readFileSync(configPath, 'utf8'));
  const cleaned = cleanPatrolPolicies(src);
  const audited = auditGalleryDist(directory);
  return {
    ok: true,
    policies: Array.isArray(cleaned.config?.policies) ? cleaned.config.policies.length : 0,
    removed: cleaned.removed,
    duplicate_compartments: cleaned.duplicate_compartments.length,
    relay_cycles: cleaned.relay_cycles.length,
    orphan_assets: audited.orphan_assets.length,
    broken_refs: audited.broken_refs.length,
    sri_issues: audited.sri_issues.length,
    module_cycles: audited.module_cycles.length,
    credentials: audited.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - start) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, first, second]) {
  if (cmd === 'clean') return cleanPatrolPolicies(JSON.parse(readFileSync(first, 'utf8')));
  if (cmd === 'audit') return auditGalleryDist(first);
  if (cmd === 'bench') return benchmark(first, second);
  throw new Error('usage: node tunnelguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (err) {
    process.stderr.write(`${err && err.message ? err.message : String(err)}\n`);
    process.exit(1);
  }
}
