import { readFileSync, readdirSync, lstatSync } from 'node:fs';
import { join, resolve, relative, sep, isAbsolute, dirname } from 'node:path';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';

/* ============================================================
 * courseguard — config purification + bundle audit (Node 20+, ESM, zero deps)
 * ============================================================ */

const DANGER_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const ADDRESS_KEYS = new Set(['launchUrl', 'mediaUrl']);
const HTML_KEYS = new Set(['lessonHtml', 'summaryHtml']);
const STRONG_DIGESTS = new Set(['sha256', 'sha384', 'sha512']);

const isRecord = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const cmpUtf16 = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const CYC_SEP = '\u0000';
const CTRL_RE = /[\x00-\x1f\x7f\x80-\x9f]/;
const WS_RE = /\s/;

/* ---------- multi-round decoders (attack layers are peeled repeatedly) ---------- */

function pctDecodeOnce(s) {
  return s.replace(/%([0-9a-fA-F]{2})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
}

function deepPctDecode(s) {
  let cur = String(s);
  for (let guard = 0; guard < 16; guard++) {
    const next = pctDecodeOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const HTML_NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  colon: ':', semi: ';', sol: '/', equals: '=', hash: '#', qmark: '?',
  at: '@', excl: '!', lowbar: '_', lparen: '(', rparen: ')',
  lbrack: '[', rbrack: ']', comma: ',', dot: '.', hyphen: '-',
  tab: '\t', newline: '\n', cr: '\r', space: ' ',
};

function entityDecodeOnce(s) {
  return s.replace(/&(#x[0-9a-fA-F]+|#[0-9]+|[a-zA-Z][a-zA-Z0-9]{0,31});?/g, (m, body) => {
    if (body[0] === '#') {
      let cp;
      if (body[1] === 'x' || body[1] === 'X') cp = parseInt(body.slice(2), 16);
      else cp = parseInt(body.slice(1), 10);
      if (Number.isFinite(cp) && cp >= 0 && cp <= 0x10ffff) return String.fromCodePoint(cp);
      return m;
    }
    const hit = HTML_NAMED_ENTITIES[body.toLowerCase()];
    return hit === undefined ? m : hit;
  });
}

function deepEntityDecode(s) {
  let cur = String(s);
  for (let guard = 0; guard < 12; guard++) {
    const next = entityDecodeOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

/* ---------- IP / host classification ---------- */

function ipv4Blocked(o) {
  const [a, b, c] = o;
  if (a === 0) return true;                 // 0.0.0.0/8
  if (a === 10) return true;                 // RFC1918
  if (a === 127) return true;               // loopback
  if (a === 100 && (b & 0xc0) === 64) return true; // CGNAT 100.64.0.0/10
  if (a === 169 && b === 254) return true;   // link-local (+ cloud metadata)
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return true; // 192.0.0.0/24, TEST-NET-1
  if (a === 198 && (b === 18 || b === 19)) return true;  // benchmarking 198.18.0.0/15
  if (a === 198 && b === 51 && c === 100) return true;    // TEST-NET-2
  if (a === 203 && b === 0 && c === 113) return true;    // TEST-NET-3
  if (a >= 224) return true;                // multicast 224/4 + reserved 240/4
  return false;
}

function parseIpv4Like(h) {
  const parts = h.split('.');
  if (parts.length > 4) return null;
  const nums = [];
  for (const p of parts) {
    if (p === '') return null;
    let v;
    if (/^0x[0-9a-f]+$/.test(p)) v = parseInt(p.slice(2), 16);
    else if (/^0[0-7]+$/.test(p) && p.length > 1) v = parseInt(p, 8);
    else if (/^[0-9]+$/.test(p)) v = parseInt(p, 10);
    else return null;
    if (!Number.isSafeInteger(v) || v < 0 || v > 0xffffffff) return null;
    nums.push(v);
  }
  let octets;
  if (nums.length === 1) octets = [(nums[0] >>> 24) & 255, (nums[0] >>> 16) & 255, (nums[0] >>> 8) & 255, nums[0] & 255];
  else if (nums.length === 2) {
    if (nums[0] > 0xff || nums[1] > 0xffffff) return null;
    octets = [nums[0], (nums[1] >>> 16) & 255, (nums[1] >>> 8) & 255, nums[1] & 255];
  } else if (nums.length === 3) {
    if (nums[0] > 0xff || nums[1] > 0xff || nums[2] > 0xffff) return null;
    octets = [nums[0], nums[1], (nums[2] >>> 8) & 255, nums[2] & 255];
  } else {
    if (nums.some((n) => n > 0xff)) return null;
    octets = nums;
  }
  return octets;
}

function parseIpv6(h) {
  let s = h.split('%')[0];
  // expand a trailing embedded IPv4 literal into two hex groups
  const v4m = s.match(/(:|^)(\d{1,3}(?:\.\d{1,3}){3})$/);
  if (v4m) {
    const oct = parseIpv4Like(v4m[2]);
    if (!oct) return null;
    const g1 = ((oct[0] << 8) | oct[1]).toString(16);
    const g2 = ((oct[2] << 8) | oct[3]).toString(16);
    s = s.slice(0, v4m.index) + ':' + g1 + ':' + g2;
  }
  let groups;
  if (s.includes('::')) {
    const [left, right] = s.split('::');
    const lp = left ? left.split(':') : [];
    const rp = right ? right.split(':') : [];
    groups = lp.concat(rp);
    if (groups.length > 7) return null;
    const fill = 8 - groups.length;
    groups = lp.concat(Array(fill).fill('0'), rp);
  } else {
    groups = s.split(':');
    if (groups.length !== 8) return null;
  }
  const bytes = new Uint8Array(16);
  for (let i = 0; i < 8; i++) {
    if (!/^[0-9a-f]{1,4}$/.test(groups[i])) return null;
    const v = parseInt(groups[i], 16);
    bytes[i * 2] = (v >> 8) & 255;
    bytes[i * 2 + 1] = v & 255;
  }
  return bytes;
}

function ipv6Blocked(h) {
  const b = parseIpv6(h);
  if (!b) return true; // malformed literal -> fail closed
  const eq = (off, ...vals) => vals.every((v, i) => b[off + i] === v);
  if (b[0] === 0xff) return true;                          // multicast ff00::/8
  if (b[0] === 0xfc || b[0] === 0xfd) return true;         // ULA fc00::/7
  if (b[0] === 0xfe && (b[1] & 0xc0) === 0x80) return true; // link-local fe80::/10
  if (eq(0, 0x20, 0x02)) return true;                     // 6to4 2002::/16
  if (eq(0, 0x20, 0x01, 0x00, 0x00)) return true;         // Teredo 2001:0::/32
  if (eq(0, 0x20, 0x01, 0x00, 0x02, 0x00, 0x00)) return true; // benchmark 2001:2::/48
  if (eq(0, 0x20, 0x01, 0x0d, 0xb8)) return true;         // documentation 2001:db8::/32
  const isZero = (off, len) => { for (let i = 0; i < len; i++) if (b[off + i] !== 0) return false; return true; };
  if (isZero(0, 16)) return true;                          // unspecified ::
  if (isZero(0, 15) && b[15] === 1) return true;           // loopback ::1
  // IPv4-mapped ::ffff:a.b.c.d (and IPv4-compatible ::a.b.c.d)
  if (isZero(0, 10) && b[10] === 0xff && b[11] === 0xff) {
    return ipv4Blocked([b[12], b[13], b[14], b[15]]);
  }
  if (isZero(0, 12)) return ipv4Blocked([b[12], b[13], b[14], b[15]]);
  // NAT64 well-known prefix 64:ff9b::/96
  if (eq(0, 0x00, 0x64, 0xff, 0x9b) && isZero(4, 8)) {
    return ipv4Blocked([b[12], b[13], b[14], b[15]]);
  }
  return false;
}

const RESERVED_DOMAIN_TLDS = ['localhost', 'local', 'internal', 'corp', 'lan', 'home', 'intranet', 'invalid', 'onion', 'test', 'example'];
const DOMAIN_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$/;

function reservedDomain(h) {
  const d = h.replace(/\.+$/, '').toLowerCase();
  if (!d) return true;
  for (const tld of RESERVED_DOMAIN_TLDS) {
    if (d === tld || d.endsWith('.' + tld)) return true;
  }
  return false;
}

function hostBlocked(rawHost) {
  let h = deepPctDecode(String(rawHost)).replace(/\.+$/, '').toLowerCase();
  if (!h) return true;
  if (h.includes(':')) return ipv6Blocked(h);
  const v4 = parseIpv4Like(h);
  if (v4) return ipv4Blocked(v4);
  if (!DOMAIN_RE.test(h)) return true; // malformed / exotic host -> fail closed
  return reservedDomain(h);
}

/* ---------- address validation (launchUrl / mediaUrl / html href|src) ---------- */

function validateInSitePath(u) {
  if (typeof u !== 'string' || u.length === 0) return false;
  if (u[0] !== '/') return false;
  if (u[1] === '/' || u.includes('//')) return false; // no protocol-relative / double slash
  if (u.includes('\\') || CTRL_RE.test(u) || WS_RE.test(u)) return false;
  const dec = deepPctDecode(u);
  if (dec.includes('..') || dec.includes('\\') || CTRL_RE.test(dec) || dec.includes('//')) return false;
  return true;
}

function validateHttpsUrl(u) {
  if (typeof u !== 'string') return false;
  const m = /^https:\/\//i.exec(u);
  if (!m) return false;
  if (u.includes('\\') || CTRL_RE.test(u) || WS_RE.test(u)) return false;
  const rest = u.slice(m[0].length);
  let cut = 0;
  while (cut < rest.length && rest[cut] !== '/' && rest[cut] !== '?' && rest[cut] !== '#') cut++;
  const authority = rest.slice(0, cut);
  const tail = rest.slice(cut);
  if (!authority) return false;
  // any userinfo (raw or re-encoded) is forbidden, including empty "@"
  if (authority.includes('@') || deepPctDecode(authority).includes('@')) return false;
  let hostPart;
  let port = null;
  if (authority[0] === '[') {
    const close = authority.indexOf(']');
    if (close === -1) return false;
    hostPart = authority.slice(1, close);
    const after = authority.slice(close + 1);
    if (after !== '' && after[0] !== ':') return false;
    port = after.startsWith(':') ? after.slice(1) : '';
  } else {
    const colon = authority.indexOf(':');
    if (colon !== -1) {
      hostPart = authority.slice(0, colon);
      port = authority.slice(colon + 1);
    } else {
      hostPart = authority;
    }
  }
  if (port !== null && port !== '') {
    if (!/^\d{1,5}$/.test(port) || Number(port) > 65535) return false;
  }
  if (!hostPart || hostBlocked(hostPart)) return false;
  const pathPart = tail.split(/[?#]/)[0];
  const decPath = deepPctDecode(pathPart);
  if (decPath.includes('..') || decPath.includes('\\') || CTRL_RE.test(decPath)) return false;
  return true;
}

function isSafeAddress(u) {
  return validateInSitePath(u) || validateHttpsUrl(u);
}

/* ---------- caption style sanitizer ---------- */

const CAPTION_PROPS = new Set(['color', 'background-color', 'border-color', 'font-weight', 'opacity', 'text-align']);
const CAPTION_KEYWORDS = new Set(['inherit', 'initial', 'unset', 'revert', 'revert-layer', 'transparent', 'currentcolor']);
const NAMED_COLORS = new Set(('black silver gray grey white maroon red purple fuchsia green lime olive yellow navy blue teal aqua orange aliceblue antiquewhite aquamarine azure beige bisque blanchedalmond blueviolet brown burlywood cadetblue chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue dimgray dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite gold goldenrod greenyellow honeydew hotpink indianred indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue lightyellow limegreen linen magenta mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin navajowhite oldlace olivedrab orangered orchid palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum powderblue purple rebeccapurple rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell sienna skyblue slateblue slategray slategrey snow springgreen steelblue tan thistle tomato turquoise violet wheat whitesmoke yellowgreen').split(' '));

function unescapeCss(s) {
  let cur = String(s);
  for (let guard = 0; guard < 8; guard++) {
    let out = '';
    let changed = false;
    for (let i = 0; i < cur.length; i++) {
      const ch = cur[i];
      if (ch !== '\\') { out += ch; continue; }
      changed = true;
      let j = i + 1;
      if (/[0-9a-fA-F]/.test(cur[j] || '')) {
        let hex = '';
        while (j < cur.length && hex.length < 6 && /[0-9a-fA-F]/.test(cur[j])) { hex += cur[j]; j++; }
        if (/\s/.test(cur[j] || '')) j++; // one whitespace terminator
        const cp = parseInt(hex, 16);
        out += String.fromCodePoint(cp);
        i = j - 1;
      } else if (cur[j] === '\n') {
        i = j; // escaped newline = line continuation, drops
      } else if (j < cur.length) {
        out += cur[j];
        i = j;
      }
    }
    if (!changed) break;
    cur = out;
  }
  return cur;
}

function stripCssComments(s) {
  let out = '';
  for (let i = 0; i < s.length; i++) {
    if (s[i] === '/' && s[i + 1] === '*') {
      const end = s.indexOf('*/', i + 2);
      i = end === -1 ? s.length : end + 1;
      if (end === -1) break;
    } else out += s[i];
  }
  return out;
}

function validColorValue(v) {
  const s = v.trim().replace(/\s+/g, ' ').toLowerCase();
  if (CAPTION_KEYWORDS.has(s) || NAMED_COLORS.has(s)) return true;
  if (/^#[0-9a-f]{3,4}$/.test(s) || /^#[0-9a-f]{6}([0-9a-f]{2})?$/.test(s)) return true;
  let m = /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*((?:0|1)?(?:\.\d+)?))?\s*\)$/.exec(s);
  if (m) {
    for (let i = 1; i <= 3; i++) if (Number(m[i]) > 255) return false;
    if (m[4] !== undefined && Number(m[4]) > 1) return false;
    return true;
  }
  m = /^hsla?\(\s*(\d{1,3})(?:deg)?\s*,\s*(\d{1,3})%\s*,\s*(\d{1,3})%\s*(?:,\s*((?:0|1)?(?:\.\d+)?)\s*)?\)$/.exec(s);
  if (m) {
    if (Number(m[1]) > 360 || Number(m[2]) > 100 || Number(m[3]) > 100) return false;
    if (m[4] !== undefined && Number(m[4]) > 1) return false;
    return true;
  }
  // modern space-separated rgb()/hsl() syntax with optional alpha slash
  m = /^rgba?\(\s*(\d{1,3})\s+(\d{1,3})\s+(\d{1,3})(?:\s*\/\s*((?:0|1)?(?:\.\d+)?))?\s*\)$/.exec(s);
  if (m) {
    for (let i = 1; i <= 3; i++) if (Number(m[i]) > 255) return false;
    if (m[4] !== undefined && Number(m[4]) > 1) return false;
    return true;
  }
  return false;
}

function validCaptionValue(prop, v) {
  const s = v.trim();
  if (s === '') return false;
  if (CAPTION_KEYWORDS.has(s.toLowerCase())) return true;
  switch (prop) {
    case 'color':
    case 'background-color':
    case 'border-color':
      return validColorValue(s);
    case 'font-weight':
      return /^(normal|bold|bolder|lighter|[1-9]00)$/i.test(s);
    case 'opacity':
      return /^(0|1|0?\.\d+)$/.test(s);
    case 'text-align':
      return /^(left|right|center|justify|start|end)$/i.test(s);
    default:
      return false;
  }
}

export function sanitizeCaptionStyle(input) {
  const css = unescapeCss(stripCssComments(String(input)));
  const order = [];
  const effective = new Map();
  for (const decl of css.split(';')) {
    const colon = decl.indexOf(':');
    if (colon === -1) continue;
    const prop = decl.slice(0, colon).trim().toLowerCase();
    const value = decl.slice(colon + 1).trim().replace(/\s+/g, ' ');
    if (!CAPTION_PROPS.has(prop)) continue;
    if (!validCaptionValue(prop, value)) continue;
    if (!effective.has(prop)) order.push(prop); // first effective position wins ordering
    effective.set(prop, value);                // later valid declaration overrides value
  }
  return order.map((k) => `${k}:${effective.get(k)};`).join('');
}

/* ---------- rich text (lessonHtml / summaryHtml) sanitizer ---------- */

const HTML_WHITELIST = new Set(['a', 'b', 'br', 'code', 'div', 'em', 'i', 'img', 'li', 'ol', 'p', 'small', 'span', 'strong', 'sub', 'sup', 'ul']);
const HTML_VOID = new Set(['br', 'img']);
const HTML_DROP_SUBTREE = new Set([
  'script', 'style', 'textarea', 'title', 'xmp', 'noembed', 'noframes', 'plaintext',
  'svg', 'math', 'foreignobject', 'iframe', 'object', 'template', 'form',
  'noscript', 'embed', 'applet', 'frame', 'frameset', 'canvas', 'portal',
]);
const HTML_GLOBAL_ATTRS = new Set(['class', 'lang', 'title']);

function parseTagAttributes(str) {
  const attrs = [];
  let p = 0;
  while (p < str.length) {
    while (p < str.length && /\s/.test(str[p])) p++;
    if (p >= str.length) break;
    if (str[p] === '/') { p++; continue; }
    const nameStart = p;
    while (p < str.length && !/[\s=]/.test(str[p])) p++;
    const name = str.slice(nameStart, p);
    let value = null;
    let quote = null;
    while (p < str.length && /\s/.test(str[p])) p++;
    if (str[p] === '=') {
      p++;
      while (p < str.length && /\s/.test(str[p])) p++;
      if (str[p] === '"' || str[p] === "'") {
        quote = str[p];
        p++;
        const vStart = p;
        while (p < str.length && str[p] !== quote) p++;
        value = str.slice(vStart, p);
        if (str[p] === quote) p++;
      } else {
        const vStart = p;
        while (p < str.length && !/\s/.test(str[p])) p++;
        value = str.slice(vStart, p);
      }
    }
    if (name) attrs.push({ name, value, quote });
  }
  return attrs;
}

function safeHtmlUrl(rawValue) {
  const decoded = deepEntityDecode(rawValue).trim();
  if (/^#[\w.-]+$/.test(decoded)) return true; // in-page anchor
  return isSafeAddress(decoded);
}

export function sanitizeHtml(input) {
  const s = String(input);
  const out = [];
  const stack = []; // { name, mode: 'keep'|'strip'|'drop' }
  const inDrop = () => stack.some((f) => f.mode === 'drop');
  let i = 0;

  const findTagEnd = (from) => {
    let q = null;
    for (let k = from; k < s.length; k++) {
      const c = s[k];
      if (q) { if (c === q) q = null; }
      else if (c === '"' || c === "'") q = c;
      else if (c === '>') return k;
    }
    return -1;
  };

  while (i < s.length) {
    if (s[i] !== '<') {
      // coalesce the whole text run up to the next tag (UTF-16 slice preserves columns)
      let next = s.indexOf('<', i + 1);
      if (next === -1) next = s.length;
      if (!inDrop()) out.push(s.slice(i, next));
      i = next;
      continue;
    }
    // comments: standard --> and non-standard --!> closers
    if (s.startsWith('<!--', i)) {
      let end = -1;
      const e1 = s.indexOf('-->', i + 4);
      const e2 = s.indexOf('--!>', i + 4);
      if (e1 !== -1 && (e2 === -1 || e1 < e2)) end = e1 + 3;
      else if (e2 !== -1) end = e2 + 4;
      i = end === -1 ? s.length : end;
      continue;
    }
    // markup declarations <!...> (DOCTYPE / ENTITY ...)
    if (s[i + 1] === '!') {
      const gt = s.indexOf('>', i + 2);
      i = gt === -1 ? s.length : gt + 1;
      continue;
    }
    // processing instructions <?...?>
    if (s[i + 1] === '?') {
      const end = s.indexOf('?>', i + 2);
      i = end === -1 ? s.length : end + 2;
      continue;
    }
    // closing tag
    if (s[i + 1] === '/') {
      const gt = findTagEnd(i + 2);
      if (gt === -1) { i = s.length; continue; }
      const inner = s.slice(i + 2, gt).trim();
      const nm = /^[a-zA-Z][a-zA-Z0-9-]*/.exec(inner);
      i = gt + 1;
      if (!nm) continue;
      const lname = nm[0].toLowerCase();
      let j = stack.length - 1;
      while (j >= 0 && stack[j].name !== lname) j--;
      if (j === -1) continue; // stray close
      const frame = stack[j];
      stack.length = j;
      if (frame.mode === 'keep') out.push(`</${lname}>`);
      continue;
    }
    // opening tag
    if (!/[a-zA-Z]/.test(s[i + 1] || '')) {
      if (!inDrop()) out.push(s[i]);
      i++;
      continue;
    }
    const gt = findTagEnd(i + 1);
    if (gt === -1) { if (!inDrop()) out.push(s.slice(i)); i = s.length; continue; }
    const inner = s.slice(i + 1, gt);
    const nameMatch = /^([a-zA-Z][a-zA-Z0-9-]*)/.exec(inner);
    const rawName = nameMatch ? nameMatch[1] : '';
    const lname = rawName.toLowerCase();
    const selfClosing = /\/\s*$/.test(inner);
    i = gt + 1;

    if (inDrop()) {
      if (!selfClosing && !HTML_VOID.has(lname)) stack.push({ name: lname, mode: 'drop' });
      continue;
    }
    if (HTML_DROP_SUBTREE.has(lname)) {
      if (!selfClosing) stack.push({ name: lname, mode: 'drop' });
      continue;
    }
    if (!HTML_WHITELIST.has(lname)) {
      if (!selfClosing && !HTML_VOID.has(lname)) stack.push({ name: lname, mode: 'strip' });
      continue;
    }
    // whitelisted tag: fold duplicate attribute names; duplicated folded names -> remove ALL copies
    const attrs = parseTagAttributes(inner.slice(rawName.length));
    const groups = new Map();
    for (const a of attrs) {
      const key = a.name.toLowerCase();
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(a);
    }
    const kept = [];
    for (const [key, list] of groups) {
      if (list.length > 1) continue; // case-variant duplicates all deleted
      const a = list[0];
      let allowed = HTML_GLOBAL_ATTRS.has(key);
      if (lname === 'a' && key === 'href') allowed = true;
      if (lname === 'img' && (key === 'src' || key === 'alt')) allowed = true;
      if (!allowed) continue;
      if ((key === 'href' || key === 'src') && !safeHtmlUrl(a.value ?? '')) continue;
      kept.push({ key, value: a.value, quote: a.quote });
    }
    let tag = '<' + lname;
    for (const a of kept) {
      if (a.value === null) { tag += ' ' + a.key; continue; }
      let q = a.quote || '"';
      if (a.value.includes(q)) q = q === '"' ? "'" : '"';
      tag += ` ${a.key}=${q}${a.value}${q}`;
    }
    tag += '>';
    out.push(tag);
    if (!selfClosing && !HTML_VOID.has(lname)) stack.push({ name: lname, mode: 'keep' });
  }
  return out.join('');
}

/* ---------- activity codes & prerequisite cycles ---------- */

export function normalizeActivityCode(raw) {
  return String(raw).trim().toUpperCase().replace(/[\s-]+/g, '-');
}

/** Enumerate every simple directed cycle; each emitted as a closed UTF-16-min rotation.
 *  SCC pre-filtering keeps the common DAG/chain scale case linear. */
export function enumerateCycles(graph) {
  const nodes = [...graph.keys()];
  const adj = new Map();
  for (const n of nodes) {
    adj.set(n, [...new Set((graph.get(n) || []).filter((x) => typeof x === 'string' && graph.has(x)))]);
  }
  // Kosaraju pass 1: finish order on the forward graph (iterative)
  const seen = new Set();
  const order = [];
  for (const s of nodes) {
    if (seen.has(s)) continue;
    seen.add(s);
    const stack = [[s, 0]];
    while (stack.length > 0) {
      const frame = stack[stack.length - 1];
      const nbrs = adj.get(frame[0]);
      if (frame[1] < nbrs.length) {
        const w = nbrs[frame[1]];
        frame[1]++;
        if (!seen.has(w)) { seen.add(w); stack.push([w, 0]); }
      } else {
        order.push(frame[0]);
        stack.pop();
      }
    }
  }
  // Reverse graph + pass 2: SCCs
  const radj = new Map();
  for (const v of nodes) for (const w of adj.get(v)) {
    if (!radj.has(w)) radj.set(w, []);
    radj.get(w).push(v);
  }
  const compOf = new Map();
  const comps = [];
  for (const s of [...order].reverse()) {
    if (compOf.has(s)) continue;
    const cid = comps.length;
    const members = [];
    const stack = [s];
    compOf.set(s, cid);
    while (stack.length > 0) {
      const v = stack.pop();
      members.push(v);
      for (const w of radj.get(v) || []) {
        if (!compOf.has(w)) { compOf.set(w, cid); stack.push(w); }
      }
    }
    comps.push(members);
  }

  const cycles = [];
  const seenKeys = new Set();
  for (const members of comps) {
    const memberSet = new Set(members);
    const hasSelfLoop = members.length === 1 && adj.get(members[0]).includes(members[0]);
    if (members.length === 1 && !hasSelfLoop) continue; // acyclic singleton SCC
    const starts = members.slice().sort(cmpUtf16);
    for (const start of starts) {
      const path = [start];
      const onPath = new Set([start]);
      const dfs = (cur) => {
        for (const nb of adj.get(cur) || []) {
          if (!memberSet.has(nb)) continue;
          if (nb === start) {
            const cyc = path.concat(start);
            const key = cyc.join(CYC_SEP);
            if (!seenKeys.has(key)) { seenKeys.add(key); cycles.push(cyc); }
          } else if (cmpUtf16(nb, start) > 0 && !onPath.has(nb)) {
            onPath.add(nb); path.push(nb);
            dfs(nb);
            path.pop(); onPath.delete(nb);
          }
        }
      };
      dfs(start);
    }
  }
  cycles.sort((a, b) => cmpUtf16(a.join(CYC_SEP), b.join(CYC_SEP)));
  return cycles;
}

function analyzeCourseware(value) {
  const duplicate_codes = [];
  const allCycles = new Set();
  const units = isRecord(value) && Array.isArray(value.units) ? value.units : [];
  const courses = new Map(); // course -> { codeMap: Map<code,{count,units:Set}>, graph: Map }
  units.forEach((u, idx) => {
    if (!isRecord(u)) return;
    const course = u.course === undefined || u.course === null ? '' : String(u.course);
    let grp = courses.get(course);
    if (!grp) { grp = { codeMap: new Map(), graph: new Map() }; courses.set(course, grp); }
    const uid = u.id !== undefined && u.id !== null ? String(u.id) : String(idx);
    if (!grp.graph.has(uid)) grp.graph.set(uid, []);
    const acts = Array.isArray(u.activities) ? u.activities : [];
    for (const a of acts) {
      if (!isRecord(a) || typeof a.code !== 'string') continue;
      const code = normalizeActivityCode(a.code);
      if (!code) continue;
      let info = grp.codeMap.get(code);
      if (!info) { info = { count: 0, units: new Set(), order: [] }; grp.codeMap.set(code, info); }
      info.count++;
      if (!info.units.has(uid)) { info.units.add(uid); info.order.push(uid); }
    }
    const prereqs = Array.isArray(u.prereqs) ? u.prereqs : (typeof u.prereqs === 'string' ? [u.prereqs] : []);
    const edges = new Set(grp.graph.get(uid));
    for (const p of prereqs) if (typeof p === 'string' && p) edges.add(p);
    grp.graph.set(uid, [...edges]);
  });
  for (const [course, grp] of courses) {
    for (const [code, info] of grp.codeMap) {
      if (info.count >= 2) duplicate_codes.push({ course, code, units: info.order.slice() });
    }
    for (const cyc of enumerateCycles(grp.graph)) allCycles.add(cyc.join(CYC_SEP));
  }
  const prereq_cycles = [...allCycles].sort(cmpUtf16).map((k) => k.split(CYC_SEP));
  return { duplicate_codes, prereq_cycles };
}

/* ---------- recursive config purification ---------- */

function cleanDigestAlg(v, removed) {
  if (typeof v === 'string') {
    const n = v.trim().toLowerCase();
    if (STRONG_DIGESTS.has(n)) return n;
    removed.policies++;
    return undefined;
  }
  if (Array.isArray(v)) {
    const kept = [];
    for (const item of v) {
      if (typeof item === 'string') {
        const n = item.trim().toLowerCase();
        if (STRONG_DIGESTS.has(n)) { if (!kept.includes(n)) kept.push(n); }
        else removed.policies++;
      } else removed.policies++;
    }
    return kept;
  }
  removed.policies++;
  return undefined;
}

function cleanHeaders(v, removed, cleanNode) {
  if (!isRecord(v)) return v;
  const groups = new Map();
  for (const k of Object.keys(v)) {
    if (DANGER_KEYS.has(k)) { removed.keys++; continue; }
    const lk = k.toLowerCase();
    if (!groups.has(lk)) groups.set(lk, []);
    groups.get(lk).push([k, v[k]]);
  }
  const out = {};
  for (const entries of groups.values()) {
    if (entries.length > 1) { removed.headers += entries.length; continue; }
    const [k, val] = entries[0];
    out[k] = cleanNode(val, removed);
  }
  return out;
}

function cleanNode(v, removed) {
  if (Array.isArray(v)) return v.map((x) => cleanNode(x, removed));
  if (!isRecord(v)) return v;
  const out = {};
  for (const k of Object.keys(v)) {
    if (DANGER_KEYS.has(k)) { removed.keys++; continue; }
    const val = v[k];
    if (ADDRESS_KEYS.has(k)) {
      if (isSafeAddress(val)) out[k] = val;
      else removed.addresses++;
      continue;
    }
    if (k === 'ltiHeaders') { out[k] = cleanHeaders(val, removed, cleanNode); continue; }
    if (k === 'digestAlg') {
      const cleaned = cleanDigestAlg(val, removed);
      if (cleaned !== undefined) out[k] = cleaned;
      continue;
    }
    if (HTML_KEYS.has(k) && typeof val === 'string') { out[k] = sanitizeHtml(val); continue; }
    if (k === 'captionStyle' && typeof val === 'string') { out[k] = sanitizeCaptionStyle(val); continue; }
    out[k] = cleanNode(val, removed);
  }
  return out;
}

export function cleanCourseware(value) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0 };
  const { duplicate_codes, prereq_cycles } = analyzeCourseware(value);
  const config = cleanNode(value, removed);
  return { ok: true, config, removed, duplicate_codes, prereq_cycles };
}

/* ---------- bundle audit: filesystem walk ---------- */

const MAP_SUFFIX_RE = /\.map$/i;
const JS_SUFFIX_RE = /\.(?:js|mjs|cjs)$/i;
const CREDENTIAL_RE = /COURSE_DEMO_[A-Z0-9]{16,}/g;
const SRI_STRONG_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/;
const SRI_ANY_ALG_RE = /^([A-Za-z0-9]+)-/;

function walkRegularFiles(root) {
  const out = [];
  const walk = (dir, relBase) => {
    let ents;
    try { ents = readdirSync(dir, { withFileTypes: true }); } catch { return; }
    for (const ent of ents) {
      const rel = relBase ? `${relBase}/${ent.name}` : ent.name;
      if (ent.isSymbolicLink()) continue; // symlinks are never enumerated as assets
      const abs = join(dir, ent.name);
      if (ent.isDirectory()) { walk(abs, rel); continue; }
      if (ent.isFile()) out.push({ rel, abs });
    }
  };
  walk(root, '');
  out.sort((x, y) => cmpUtf16(x.rel, y.rel));
  return out;
}

/** Normalize an in-package relative reference; return null when it escapes / is unsafe. */
function normalizePackageRef(ref) {
  if (typeof ref !== 'string' || ref.trim() === '') return null;
  const s = ref;
  if (CTRL_RE.test(s) || s.includes('\\')) return null;
  if (isAbsolute(s)) return null;
  if (/^[a-zA-Z]:[\\/]/.test(s)) return null;          // Windows drive
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(s)) return null; // URI scheme (http:, file:, data: ...)
  const segs = s.split('/');
  const norm = [];
  for (let seg of segs) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') return null;                    // package escape
    norm.push(seg);
  }
  return norm.join('/');
}

function classifyFileRef(root, ref, broken) {
  const rel = normalizePackageRef(ref);
  if (rel === null) { broken.add(`invalid_path:${ref}`); return null; }
  const abs = join(root, rel);
  let st;
  try { st = lstatSync(abs); } catch { broken.add(`missing_file:${ref}`); return { ref, rel, abs, exists: false }; }
  if (st.isSymbolicLink()) { broken.add(`invalid_path:${ref}`); return { ref, rel, abs, exists: true, symlink: true }; }
  if (!st.isFile()) { broken.add(`invalid_path:${ref}`); return { ref, rel, abs, exists: true, nonFile: true }; }
  return { ref, rel, abs, exists: true, stat: st };
}

/* ---------- SRI ---------- */

function checkIntegrity(rec, info, required, issues) {
  const raw = rec && rec.integrity;
  const present = raw !== undefined && raw !== null && String(raw).trim() !== '';
  if (!present) {
    if (required) issues.add(`missing:${info.rel}`);
    return;
  }
  if (!info || !info.exists || info.symlink || info.nonFile) return; // absent/escaped files stay out of sri_issues
  const integ = String(raw).trim();
  const m = SRI_STRONG_RE.exec(integ);
  if (!m) {
    const algM = SRI_ANY_ALG_RE.exec(integ);
    const alg = algM ? algM[1].toLowerCase() : '';
    issues.add(alg && !STRONG_DIGESTS.has(alg) ? `weak:${info.rel}` : `malformed:${info.rel}`);
    return;
  }
  const alg = m[1];
  const b64 = m[2];
  const fixedLen = alg === 'sha256' ? 44 : alg === 'sha384' ? 64 : 88;
  const pad = alg === 'sha256' ? 1 : alg === 'sha512' ? 2 : 0;
  const expectedPad = '='.repeat(pad);
  if (b64.length !== fixedLen || (pad ? !b64.endsWith(expectedPad) : b64.includes('='))) {
    issues.add(`malformed:${info.rel}`);
    return;
  }
  let canon;
  try { canon = Buffer.from(b64, 'base64').toString('base64'); } catch { issues.add(`malformed:${info.rel}`); return; }
  if (canon !== b64) { issues.add(`malformed:${info.rel}`); return; }
  let actual;
  try { actual = createHash(alg).update(readFileSync(info.abs)).digest('base64'); } catch { return; }
  if (actual !== b64) issues.add(`mismatch:${info.rel}`);
}

/* ---------- SourceMap (v3 + sections, VLQ, tolerant lines) ---------- */

const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map([...VLQ_ALPHABET].map((c, i) => [c, i]));

function decodeVlqAt(str, pos) {
  let result = 0;
  let shift = 0;
  while (pos < str.length) {
    const digit = VLQ_VALUE.get(str[pos]);
    if (digit === undefined) return null;
    pos++;
    result += (digit & 31) << shift;
    shift += 5;
    if ((digit & 32) === 0) break;
  }
  return { value: (result & 1) ? -(result >> 1) : (result >> 1), pos };
}

function decodeMappings(mappings) {
  const lines = [];
  let sourceIdx = 0, sourceLine = 0, sourceCol = 0, nameIdx = 0;
  for (const rawLine of String(mappings).split(';')) {
    if (rawLine === '') { lines.push([]); continue; }
    const segs = [];
    let genCol = 0;
    let lineOk = true;
    for (const segStr of rawLine.split(',')) {
      let p = 0;
      const fields = [];
      let segOk = true;
      while (p < segStr.length) {
        const r = decodeVlqAt(segStr, p);
        if (!r) { segOk = false; break; }
        fields.push(r.value);
        p = r.pos;
      }
      if (!segOk || fields.length === 0) { lineOk = false; break; }
      genCol += fields[0];
      const seg = { genCol };
      if (fields.length >= 4) {
        sourceIdx += fields[1];
        sourceLine += fields[2];
        sourceCol += fields[3];
        seg.source = sourceIdx;
        seg.line = sourceLine;
        seg.col = sourceCol;
      }
      if (fields.length >= 5) { nameIdx += fields[4]; seg.name = nameIdx; }
      segs.push(seg);
    }
    lines.push(lineOk ? segs : []); // corrupt line is tolerated (no crash, no mapping)
  }
  return lines;
}

function locateInMap(map, genLine, genCol) {
  if (!map || typeof map !== 'object') return null;
  if (Array.isArray(map.sections) && map.sections.length > 0) {
    let chosen = null;
    for (const sec of map.sections) {
      const off = (sec && sec.offset) || { line: 0, column: 0 };
      if (genLine > off.line || (genLine === off.line && genCol >= (off.column || 0))) chosen = sec;
    }
    if (!chosen || !chosen.map) return null;
    const off = chosen.offset || { line: 0, column: 0 };
    return locateInMap(chosen.map, genLine - off.line, genCol - (off.column || 0));
  }
  if (typeof map.mappings !== 'string') return null;
  const lines = decodeMappings(map.mappings);
  if (genLine < 0 || genLine >= lines.length) return null;
  let hit = null;
  for (const seg of lines[genLine]) {
    if (seg.genCol <= genCol) { if (seg.source !== undefined) hit = seg; }
    else break;
  }
  return hit ? { seg: hit, map } : null;
}

function findLastSourceMappingUrl(text) {
  const re = /\/\*[#@]\s*sourceMappingURL\s*=\s*([^*]+?)\*\/|\/\/[#@]\s*sourceMappingURL\s*=\s*([^\r\n]*)/g;
  let last = null;
  let m;
  while ((m = re.exec(text)) !== null) {
    const raw = (m[1] !== undefined ? m[1] : m[2] || '').trim();
    if (raw) last = raw;
  }
  return last;
}

function loadSourceMap(directive, jsAbs) {
  if (directive.startsWith('data:')) {
    const comma = directive.indexOf(',');
    const meta = directive.slice(5, comma);
    const payload = directive.slice(comma + 1);
    try {
      const jsonText = /;base64/i.test(meta) ? Buffer.from(payload, 'base64').toString('utf8') : decodeURIComponent(payload);
      return { map: JSON.parse(jsonText), ref: 'data:' };
    } catch { return { map: null, ref: 'data:' }; }
  }
  let pathPart = directive.split('#')[0].split('?')[0]; // query/hash stripped
  try { pathPart = decodeURIComponent(pathPart); } catch { /* keep raw */ }
  const mapAbs = resolve(dirname(jsAbs), pathPart);
  try { return { map: JSON.parse(readFileSync(mapAbs, 'utf8')), ref: pathPart }; }
  catch { return { map: null, ref: pathPart }; }
}

function scanCredentialFile(info) {
  const text = readFileSync(info.abs, 'utf8');
  const lineStarts = [0];
  for (let k = 0; k < text.length; k++) if (text[k] === '\n') lineStarts.push(k + 1);
  const positionOf = (pos) => {
    let lo = 0;
    let hi = lineStarts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (lineStarts[mid] <= pos) lo = mid; else hi = mid - 1;
    }
    return { line: lo + 1, column: pos - lineStarts[lo] }; // UTF-16 code-unit column
  };

  const directive = findLastSourceMappingUrl(text);
  let mapData = null;
  if (directive) mapData = loadSourceMap(directive, info.abs);

  const records = [];
  CREDENTIAL_RE.lastIndex = 0;
  let m;
  while ((m = CREDENTIAL_RE.exec(text)) !== null) {
    const cred = m[0];
    const { line, column } = positionOf(m.index);
    const rec = {
      file: info.rel,
      credential: cred,
      line,
      column,
      sourceMappingURL: directive || null,
      map_ref: mapData ? mapData.ref : null,
      source: null,
      source_line: null,
      source_column: null,
      confirmed: false,
    };
    if (mapData && mapData.map) {
      const located = locateInMap(mapData.map, line - 1, column);
      if (located) {
        const { seg, map } = located;
        const sources = Array.isArray(map.sources) ? map.sources : [];
        rec.source = sources[seg.source] !== undefined ? sources[seg.source] : null;
        rec.source_line = seg.line + 1;
        rec.source_column = seg.col;
        const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
        const content = contents[seg.source];
        if (typeof content === 'string') rec.confirmed = content.includes(cred);
      }
    }
    records.push(rec);
  }
  return records;
}

/* ---------- bundle audit entry ---------- */

export function auditBundle(directory) {
  const root = resolve(directory);
  const manifest = JSON.parse(readFileSync(join(root, 'course-bundle.json'), 'utf8'));
  const entries = isRecord(manifest.entries) ? manifest.entries : {};
  const modules = isRecord(manifest.modules) ? manifest.modules : {};
  const lessons = isRecord(manifest.lessons) ? manifest.lessons : {};

  const brokenSet = new Set();
  const sriSet = new Set();
  const used = new Set(['course-bundle.json']);
  const jsByRel = new Map();

  const noteFileRef = (ref, rec, requiredIntegrity) => {
    const info = classifyFileRef(root, ref, brokenSet);
    if (info) {
      used.add(info.rel);
      if (info.exists && !info.symlink && !info.nonFile) {
        if (JS_SUFFIX_RE.test(info.rel) && !jsByRel.has(info.rel)) jsByRel.set(info.rel, info);
        if (rec) checkIntegrity(rec, info, requiredIntegrity, sriSet);
      }
    }
    return info;
  };

  for (const [id, rec] of Object.entries(entries)) {
    if (isRecord(rec) && typeof rec.file === 'string') noteFileRef(rec.file, rec, true);
    if (isRecord(rec) && Array.isArray(rec.imports)) {
      for (const imp of rec.imports) if (typeof imp === 'string' && !(imp in modules)) brokenSet.add(`unknown_module:${imp}`);
    }
  }
  for (const [id, rec] of Object.entries(modules)) {
    if (isRecord(rec) && typeof rec.file === 'string') noteFileRef(rec.file, rec, false);
    if (isRecord(rec) && Array.isArray(rec.imports)) {
      for (const imp of rec.imports) if (typeof imp === 'string' && !(imp in modules)) brokenSet.add(`unknown_module:${imp}`);
    }
  }
  for (const lesson of Object.values(lessons)) {
    if (!isRecord(lesson)) continue;
    if (typeof lesson.entry === 'string' && !(lesson.entry in entries)) brokenSet.add(`unknown_entry:${lesson.entry}`);
    if (isRecord(lesson.widgets)) {
      for (const wv of Object.values(lesson.widgets)) {
        if (typeof wv === 'string' && !(wv in modules)) brokenSet.add(`unknown_module:${wv}`);
      }
    }
    if (Array.isArray(lesson.assets)) {
      for (const asset of lesson.assets) if (typeof asset === 'string') noteFileRef(asset, null, false);
    }
  }

  // orphan assets: every regular file not referenced (maps and the manifest itself are exempt)
  const orphan_assets = [];
  for (const f of walkRegularFiles(root)) {
    if (f.rel === 'course-bundle.json') continue;
    if (MAP_SUFFIX_RE.test(f.rel)) continue;
    if (!used.has(f.rel)) orphan_assets.push(f.rel);
  }
  orphan_assets.sort(cmpUtf16);

  // module dependency cycles (same canonical closed rotation as prerequisite cycles)
  const moduleGraph = new Map();
  for (const [id, rec] of Object.entries(modules)) {
    const imps = isRecord(rec) && Array.isArray(rec.imports) ? rec.imports.filter((x) => typeof x === 'string') : [];
    moduleGraph.set(id, [...new Set(imps)]);
  }
  const module_cycles = enumerateCycles(moduleGraph);

  // credential tracing across registered JS/ MJS/CJS files
  const credential_locations = [];
  for (const info of jsByRel.values()) {
    try {
      for (const rec of scanCredentialFile(info)) credential_locations.push(rec);
    } catch {
      /* unreadable file: skip credential scan; ref/SRI checks already handled */
    }
  }
  credential_locations.sort((x, y) =>
    cmpUtf16(x.file, y.file) || x.line - y.line || x.column - y.column || cmpUtf16(x.credential, y.credential));

  return {
    ok: true,
    orphan_assets,
    broken_refs: [...brokenSet].sort(cmpUtf16),
    sri_issues: [...sriSet].sort(cmpUtf16),
    module_cycles,
    credential_locations,
  };
}

export function benchmark(configPath, directory) {
  const t0 = process.hrtime.bigint();
  const c = cleanCourseware(JSON.parse(readFileSync(configPath, 'utf8')));
  const a = auditBundle(directory);
  const sec = Number(process.hrtime.bigint() - t0) / 1e9;
  return {
    ok: true,
    units: Array.isArray(c.config.units) ? c.config.units.length : 0,
    removed: c.removed,
    duplicate_codes: c.duplicate_codes.length,
    prereq_cycles: c.prereq_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Math.round(sec * 1e6) / 1e6,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean' && a) return cleanCourseware(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit' && a) return auditBundle(a);
  if (cmd === 'bench' && a && b) return benchmark(a, b);
  throw new Error('usage: node courseguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (err) {
    console.error(err.message);
    process.exit(1);
  }
}
