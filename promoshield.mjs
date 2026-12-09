import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, resolve, posix } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';

/* ================================================================== */
/* promoshield: campaign config purification + release package audit   */
/* Zero third-party runtime dependencies (Node 20+).                   */
/* ================================================================== */

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const ADDRESS_KEYS = new Set(['buttonUrl', 'posterUrl']);
const CONTROL_CHAR_RE = /[\x00-\x1F\x7F]/;

function compareText(a, b) {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
}

function compareStringArrays(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i += 1) {
    const c = compareText(a[i], b[i]);
    if (c !== 0) return c;
  }
  return a.length - b.length;
}

function isPlainRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function hasOwn(obj, key) {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

/* ------------------------------------------------------------------ */
/* Address validation (buttonUrl / posterUrl / link href / image src)   */
/* ------------------------------------------------------------------ */

function decodePercentBytes(segment) {
  // Repeatedly decode %XX so nested/escaped traversal segments are visible.
  let current = segment;
  for (let depth = 0; depth < 8; depth += 1) {
    const next = current.replace(/%([0-9a-fA-F]{2})/g, (_m, hex) =>
      String.fromCharCode(Number.parseInt(hex, 16)));
    if (next === current) return current;
    current = next;
  }
  return current;
}

function pathHasTraversal(pathname) {
  for (const rawSegment of String(pathname).split('/')) {
    if (rawSegment === '') continue;
    const decoded = decodePercentBytes(rawSegment);
    // The restored layer may itself contain separators (e.g. %2F); split it
    // again so any traversal component at any escaping depth is caught.
    const components = decoded.split(/[\\/]/);
    if (components.some((part) => part === '..')) return true;
    if (CONTROL_CHAR_RE.test(decoded)) return true;
  }
  return false;
}

function ipv4IsReserved(octets) {
  const [a, b, c] = octets;
  if (a === 0) return true; // 0.0.0.0/8 "this network"
  if (a === 10) return true; // 10.0.0.0/8 private
  if (a === 127) return true; // loopback
  if (a === 100 && (b & 0xc0) === 64) return true; // 100.64.0.0/10 CGNAT
  if (a === 169 && b === 254) return true; // 169.254.0.0/16 link-local
  if (a === 172 && b >= 16 && b <= 31) return true; // 172.16.0.0/12 private
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return true; // 192.0.0/24, TEST-NET-1
  if (a === 192 && b === 88 && c === 99) return true; // 192.88.99.0/24 6to4 relay
  if (a === 192 && b === 168) return true; // 192.168.0.0/16 private
  if (a === 198 && (b === 18 || b === 19)) return true; // 198.18.0.0/15 benchmarking
  if (a === 198 && b === 51 && c === 100) return true; // TEST-NET-2
  if (a === 203 && b === 0 && c === 113) return true; // TEST-NET-3
  if (a >= 224) return true; // 224.0.0.0/4 multicast + 240.0.0.0/4 reserved
  return false;
}

function parseIPv6Groups(raw) {
  let h = String(raw).toLowerCase().replace(/^\[|\]$/g, '');
  // Embedded dotted IPv4: fold it into the last two 16-bit groups.
  const dotted = h.match(/(?:^|:)((?:\d{1,3}\.){3}\d{1,3})$/);
  if (dotted) {
    const quad = dotted[1].split('.').map(Number);
    if (quad.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) return null;
    const hi = ((quad[0] << 8) | quad[1]).toString(16);
    const lo = ((quad[2] << 8) | quad[3]).toString(16);
    h = h.slice(0, h.lastIndexOf(':' + dotted[1])) + ':' + hi + ':' + lo;
  }
  if (h.includes('::')) {
    const [head, tail] = h.split('::');
    const headGroups = head === '' ? [] : head.split(':');
    const tailGroups = tail === '' ? [] : tail.split(':');
    const missing = 8 - headGroups.length - tailGroups.length;
    if (missing < 0) return null;
    h = [...headGroups, ...new Array(missing).fill('0'), ...tailGroups].join(':');
  }
  const groups = h.split(':');
  if (groups.length !== 8) return null;
  const nums = [];
  for (const g of groups) {
    if (!/^[0-9a-f]{1,4}$/.test(g)) return null;
    nums.push(Number.parseInt(g, 16));
  }
  return nums;
}

function ipv6IsReserved(raw) {
  const h = String(raw).toLowerCase();
  // Literal embedded IPv4 (covers mapped/translated forms written with dots).
  const dotted = h.match(/(?:^|:)((?:\d{1,3}\.){3}\d{1,3})$/);
  if (dotted) {
    const quad = dotted[1].split('.').map(Number);
    if (quad.every((n) => n >= 0 && n <= 255) && ipv4IsReserved(quad)) return true;
  }
  const g = parseIPv6Groups(h);
  if (!g) return false;
  const [g0, g1, g2, g3, g4, g5, g6, g7] = g;
  if (g.every((v) => v === 0)) return true; // :: unspecified
  if (g0 === 0 && g1 === 0 && g2 === 0 && g3 === 0 && g4 === 0 && g5 === 0 && g6 === 0 && g7 === 1) {
    return true; // ::1 loopback
  }
  if ((g0 & 0xffc0) === 0xfe80) return true; // fe80::/10 link-local
  if (g0 >= 0xfec0 && g0 <= 0xfeff) return true; // fec0::/10 site-local
  if ((g0 & 0xfe00) === 0xfc00) return true; // fc00::/7 unique local
  if ((g0 & 0xff00) === 0xff00) return true; // ff00::/8 multicast
  // IPv4-mapped ::ffff:a.b.c.d -> [0,0,0,0,0,ffff,hi,lo]
  if (g0 === 0 && g1 === 0 && g2 === 0 && g3 === 0 && g4 === 0 && g5 === 0xffff) {
    if (ipv4IsReserved([(g6 >> 8) & 0xff, g6 & 0xff, (g7 >> 8) & 0xff, g7 & 0xff])) return true;
  }
  // IPv4-translated ::ffff:0:a.b.c.d -> [0,0,0,0,ffff,0,hi,lo]
  if (g0 === 0 && g1 === 0 && g2 === 0 && g3 === 0 && g4 === 0xffff && g5 === 0) {
    if (ipv4IsReserved([(g6 >> 8) & 0xff, g6 & 0xff, (g7 >> 8) & 0xff, g7 & 0xff])) return true;
  }
  return false;
}

function hostIsReserved(hostname) {
  if (typeof hostname !== 'string' || hostname === '') return true;
  const h = hostname.toLowerCase();
  if (h.startsWith('[')) return ipv6IsReserved(h);
  if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(h)) {
    const quad = h.split('.').map(Number);
    if (quad.every((n) => Number.isInteger(n) && n >= 0 && n <= 255)) return ipv4IsReserved(quad);
    return true; // malformed numeric literal: do not trust
  }
  if (h.includes(':')) return ipv6IsReserved(h);
  if (h === 'localhost' || h.endsWith('.localhost')) return true;
  return false;
}

// Accepts exactly: single-slash in-site paths, or https:// URLs on public hosts.
// The original text is returned untouched by callers when this passes.
function isValidAddress(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (CONTROL_CHAR_RE.test(raw)) return false;
  if (raw.includes('\\')) return false; // backslashes are never accepted

  if (raw.startsWith('/')) {
    if (raw.startsWith('//')) return false; // protocol-relative / authority form
    const cut = raw.search(/[?#]/);
    const pathname = cut === -1 ? raw : raw.slice(0, cut);
    return !pathHasTraversal(pathname);
  }

  if (!/^https:/i.test(raw)) return false; // public encrypted scheme only
  let url;
  try {
    url = new URL(raw); // standard parsing, no network access
  } catch {
    return false;
  }
  if (url.protocol.toLowerCase() !== 'https:') return false;
  if (url.username !== '' || url.password !== '') return false;
  const schemeEnd = raw.indexOf('://');
  const authority = raw.slice(schemeEnd + 3);
  const authCut = authority.search(/[/?#]/);
  const authorityLiteral = authCut === -1 ? authority : authority.slice(0, authCut);
  if (authorityLiteral.includes('@')) return false; // userinfo (even empty user)
  if (pathHasTraversal(url.pathname)) return false;
  if (hostIsReserved(url.hostname)) return false;
  return true;
}

function isPageAnchor(value) {
  if (typeof value !== 'string' || !value.startsWith('#')) return false;
  if (CONTROL_CHAR_RE.test(value) || /\s/.test(value)) return false;
  return true;
}

function isAllowedLinkTarget(decoded) {
  if (isPageAnchor(decoded)) return true;
  return isValidAddress(decoded);
}

/* ------------------------------------------------------------------ */
/* HTML copyHtml sanitizer                                             */
/* ------------------------------------------------------------------ */

const ALLOWED_HTML_TAGS = new Set([
  'a', 'b', 'br', 'div', 'em', 'i', 'img', 'li', 'ol', 'p', 'small', 'span', 'strong', 'ul',
]);
const VOID_HTML_TAGS = new Set(['br', 'img']);
const ALLOWED_GLOBAL_ATTRS = new Set(['class', 'title', 'aria-label']);
const HTML_VOID_ALL = new Set([
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr',
]);
// Elements whose disabled content (including inner text) is removed wholesale.
const DROP_SUBTREE_TAGS = new Set([
  'script', 'style', 'noscript', 'template', 'title',
  'iframe', 'frame', 'frameset', 'fencedframe', 'object', 'applet', 'video', 'audio',
  'canvas', 'svg', 'math', 'picture', 'form', 'fieldset', 'button', 'select', 'textarea',
  'optgroup', 'option', 'portal',
]);
const DANGEROUS_DECODED_TAGS = new Set([
  'script', 'style', 'iframe', 'frame', 'frameset', 'fencedframe', 'object', 'embed', 'applet',
  'param', 'video', 'audio', 'source', 'track', 'canvas', 'svg', 'math', 'picture', 'form',
  'fieldset', 'button', 'select', 'textarea', 'optgroup', 'option', 'input', 'link', 'meta',
  'base', 'noscript', 'template', 'title', 'portal', 'img', 'a',
]);
// Matches active markup / protocol / handler signatures after entity restoration.
const DANGEROUS_DECODED_RE = /<\/?[a-zA-Z][a-zA-Z0-9-]*(?:\s[^<>]*?)?\/?>|javascript\s*:|on[a-z]+\s*=/i;
// Looser start signature used when surgical removal left a truncated construct.
const DANGEROUS_DECODED_START_RE = /<\/?[a-zA-Z][a-zA-Z0-9-]*|javascript\s*:|on[a-z]+\s*=/i;

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©', reg: '®', trade: '™',
  hellip: '…', mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”',
  times: '×', divide: '÷', deg: '°', micro: 'µ', para: '¶', sect: '§', dagger: '†',
  Dagger: '‡', bull: '•', middot: '·', euro: '€', pound: '£', yen: '¥', cent: '¢',
  laquo: '«', raquo: '»', le: '≤', ge: '≥', ne: '≠', amp: '&',
};

const ENTITY_RE = /&(#x[0-9a-fA-F]+|#\d+|[a-zA-Z][a-zA-Z0-9]+);?/y;

function decodeEntities(text) {
  return String(text).replace(/&(#x[0-9a-fA-F]+|#\d+|[a-zA-Z][a-zA-Z0-9]+);?/g, (_full, body) => {
    if (body[0] === '#') {
      const isHex = body[1] === 'x' || body[1] === 'X';
      const code = Number.parseInt(body.slice(1), isHex ? 16 : 10);
      if (Number.isFinite(code) && code >= 0 && code <= 0x10ffff) {
        try { return String.fromCodePoint(code); } catch { return _full; }
      }
      return _full;
    }
    if (hasOwn(NAMED_ENTITIES, body)) return NAMED_ENTITIES[body];
    return _full;
  });
}

function escapeHtmlAttr(value) {
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function findTagClose(s, start) {
  let quote = null;
  for (let k = start + 1; k < s.length; k += 1) {
    const ch = s[k];
    if (quote !== null) {
      if (ch === quote) quote = null;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === '>') {
      return k;
    }
  }
  return -1;
}

function parseTagName(rest) {
  const m = /^[a-zA-Z][a-zA-Z0-9-]*/.exec(String(rest));
  return m ? m[0].toLowerCase() : '';
}

function parseOpenTag(inner) {
  let p = 0;
  const n = inner.length;
  while (p < n && /\s/.test(inner[p])) p += 1;
  let name = '';
  while (p < n && /[A-Za-z0-9:-]/.test(inner[p])) { name += inner[p]; p += 1; }
  name = name.toLowerCase();
  const attrs = [];
  let selfClosing = false;
  while (p < n) {
    while (p < n && /\s/.test(inner[p])) p += 1;
    if (p >= n) break;
    if (inner[p] === '/') { selfClosing = true; p += 1; continue; }
    let an = '';
    while (p < n && !/[\s=/>]/.test(inner[p])) { an += inner[p]; p += 1; }
    an = an.toLowerCase();
    let av = '';
    while (p < n && /\s/.test(inner[p])) p += 1;
    if (inner[p] === '=') {
      p += 1;
      while (p < n && /\s/.test(inner[p])) p += 1;
      if (inner[p] === '"' || inner[p] === "'") {
        const q = inner[p];
        p += 1;
        const vs = p;
        while (p < n && inner[p] !== q) p += 1;
        av = inner.slice(vs, p);
        if (p < n) p += 1; // consume quote
      } else {
        const vs = p;
        while (p < n && !/[\s>]/.test(inner[p])) { av += inner[p]; p += 1; }
      }
    }
    if (an !== '') attrs.push({ name: an, value: av });
  }
  return { name, attrs, selfClosing };
}

// Remove repeatedly entity-escaped dangerous content from a text chunk while
// preserving every other raw character (and its original entity encoding).
function scrubTextChunk(raw) {
  const s = String(raw);
  // Build decoded view together with raw span mapping per decoded UTF-16 unit.
  let decoded = '';
  const rawStart = [];
  const rawEnd = [];
  let p = 0;
  while (p < s.length) {
    ENTITY_RE.lastIndex = p;
    const em = ENTITY_RE.exec(s);
    if (em && em.index === p) {
      const dec = decodeEntities(em[0]);
      const rs = p;
      const re = p + em[0].length;
      for (const ch of dec) {
        decoded += ch;
        rawStart.push(rs);
        rawEnd.push(re);
      }
      p = re;
    } else {
      decoded += s[p];
      rawStart.push(p);
      rawEnd.push(p + 1);
      p += 1;
    }
  }

  const spans = [];
  const tagRe = /<\/?[a-zA-Z][a-zA-Z0-9-]*(?:\s[^<>]*?)?\/?>/gi;
  let tm;
  while ((tm = tagRe.exec(decoded)) !== null) {
    const token = tm[0];
    const isClose = token[1] === '/';
    const nameMatch = /^<\/?([a-zA-Z][a-zA-Z0-9-]*)/.exec(token);
    const name = nameMatch ? nameMatch[1].toLowerCase() : '';
    const attrs = token.slice(token.indexOf(name) + name.length);
    const dangerous = DANGEROUS_DECODED_TAGS.has(name)
      || /on[a-z]+\s*=/i.test(attrs)
      || /javascript\s*:/i.test(attrs);
    if (!dangerous) continue;
    let end = tm.index + token.length;
    // Paired content elements: swallow the whole construct including inner text.
    if (!isClose && DROP_SUBTREE_TAGS.has(name)) {
      const closeRe = new RegExp('</' + name + '\\s*>', 'i');
      const cm = closeRe.exec(decoded.slice(end));
      if (cm) end = end + cm.index + cm[0].length;
    }
    spans.push([tm.index, end]);
  }
  const bareRe = /javascript\s*:[^\s<"']*|on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s<]+)/gi;
  let bm;
  while ((bm = bareRe.exec(decoded)) !== null) spans.push([bm.index, bm.index + bm[0].length]);

  // Merge decoded spans and map them back to raw ranges (empty spans is fine:
  // the multi-layer check below still runs on the untouched chunk).
  spans.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
  const merged = [];
  for (const [a, b] of spans) {
    const last = merged[merged.length - 1];
    if (last && a <= last[1]) last[1] = Math.max(last[1], b);
    else merged.push([a, b]);
  }
  const rawRanges = merged.map(([a, b]) => [rawStart[a], rawEnd[Math.min(b - 1, rawEnd.length - 1)]]);
  rawRanges.sort((x, y) => y[0] - x[0]);
  let result = s;
  for (const [rs, re] of rawRanges) result = result.slice(0, rs) + result.slice(re);

  // Repeatedly (multi-layer) escaped dangerous content cannot be mapped back
  // cleanly; such a chunk is removed entirely so no payload survives.
  let deep = result;
  for (let d = 0; d < 8; d += 1) {
    const next = decodeEntities(deep);
    if (next === deep) break;
    deep = next;
  }
  if (DANGEROUS_DECODED_RE.test(deep) || DANGEROUS_DECODED_START_RE.test(deep)) return '';
  return result;
}

function buildAllowedTag(name, attrs) {
  const kept = [];
  const seen = new Set();
  let hrefValid = false;
  let srcValid = false;
  let hrefPresent = false;
  let srcPresent = false;
  for (const attr of attrs) {
    if (seen.has(attr.name)) continue; // first occurrence wins
    seen.add(attr.name);
    const decoded = decodeEntities(attr.value);
    if (ALLOWED_GLOBAL_ATTRS.has(attr.name)) {
      kept.push([attr.name, decoded]);
    } else if (name === 'a' && attr.name === 'href') {
      hrefPresent = true;
      if (isAllowedLinkTarget(decoded)) { hrefValid = true; kept.push(['href', decoded]); }
    } else if (name === 'img' && attr.name === 'src') {
      srcPresent = true;
      if (isValidAddress(decoded)) { srcValid = true; kept.push(['src', decoded]); }
    } else if (name === 'img' && attr.name === 'alt') {
      kept.push(['alt', decoded]);
    }
    // Every other attribute (event handlers, style, id, data-*, target, ...) is dropped.
  }
  if (name === 'a' && hrefPresent && !hrefValid) return { tag: null, neutralize: true };
  if (name === 'img' && srcPresent && !srcValid) return { tag: null, neutralize: false };
  let tag = '<' + name;
  for (const [k, v] of kept) tag += ` ${k}="${escapeHtmlAttr(v)}"`;
  return { tag: tag + '>', neutralize: false };
}

function sanitizeCopyHtml(input) {
  const s = String(input ?? '');
  let out = '';
  let i = 0;
  const stack = []; // { name, emitted }
  let skipDepth = 0;

  const handleClosing = (name) => {
    let idx = -1;
    for (let k = stack.length - 1; k >= 0; k -= 1) {
      if (stack[k].name === name) { idx = k; break; }
    }
    if (idx === -1) return; // orphan closing marker: drop it
    for (let k = stack.length - 1; k > idx; k -= 1) {
      const e = stack[k];
      if (e.emitted) out += `</${e.name}>`;
    }
    if (stack[idx].emitted) out += `</${name}>`;
    stack.length = idx;
  };

  while (i < s.length) {
    const lt = s.indexOf('<', i);
    if (lt === -1) {
      if (skipDepth === 0) out += scrubTextChunk(s.slice(i));
      break;
    }
    if (lt > i && skipDepth === 0) out += scrubTextChunk(s.slice(i, lt));

    // Comments (including conditional/abnormal ones) disappear entirely.
    if (s.startsWith('<!--', lt)) {
      const end = s.indexOf('-->', lt + 4);
      i = end === -1 ? s.length : end + 3;
      continue;
    }
    // Processing instructions.
    if (s.startsWith('<?', lt)) {
      const end = s.indexOf('?>', lt + 2);
      i = end === -1 ? s.length : end + 2;
      continue;
    }
    // Other declarations such as <!DOCTYPE ...>.
    if (s.startsWith('<!', lt)) {
      const end = findTagClose(s, lt);
      i = end === -1 ? s.length : end + 1;
      continue;
    }

    const closePos = findTagClose(s, lt);
    if (closePos === -1) {
      if (skipDepth === 0) out += scrubTextChunk(s.slice(lt));
      break;
    }
    const inner = s.slice(lt + 1, closePos);
    i = closePos + 1;

    if (inner.startsWith('/')) {
      const name = parseTagName(inner.slice(1));
      if (skipDepth > 0) {
        skipDepth -= 1;
        if (skipDepth < 0) skipDepth = 0;
        continue;
      }
      handleClosing(name);
      continue;
    }

    const parsed = parseOpenTag(inner);
    const name = parsed.name;

    if (skipDepth > 0) {
      if (!parsed.selfClosing && !HTML_VOID_ALL.has(name)) skipDepth += 1;
      continue;
    }

    if (DROP_SUBTREE_TAGS.has(name)) {
      skipDepth = 1; // whole element plus inner content is discarded
      continue;
    }

    if (ALLOWED_HTML_TAGS.has(name)) {
      const built = buildAllowedTag(name, parsed.attrs);
      if (built.tag !== null) out += built.tag;
      if (!VOID_HTML_TAGS.has(name)) {
        // A neutralized anchor keeps its text but its closing marker is dropped.
        stack.push({ name, emitted: built.tag !== null });
      }
      continue;
    }

    // Any other tag: remove the tag itself only (its content survives); the
    // matching closing marker will later be treated as an orphan and dropped.
  }

  return out;
}

/* ------------------------------------------------------------------ */
/* badgeStyle sanitizer                                                */
/* ------------------------------------------------------------------ */

const BADGE_PROPERTIES = new Set(['color', 'background-color', 'font-weight', 'border-radius', 'text-align']);
const BADGE_COLOR_NAMES = new Set(['black', 'white', 'red', 'blue', 'green', 'gold', 'navy', 'teal', 'transparent']);
const CSS_ESCAPE_RE = /\\([0-9a-fA-F]{1,6})(?:[ \t\n\r\f]?)|\\(.)/g;

function decodeCssEscapes(value) {
  return String(value).replace(CSS_ESCAPE_RE, (_m, hex, single) => {
    if (hex !== undefined) {
      const code = Number.parseInt(hex, 16);
      try { return String.fromCodePoint(code); } catch { return _m; }
    }
    return single;
  });
}

function normalizeBadgeValue(prop, rawValue) {
  const value = decodeCssEscapes(rawValue).replace(/\/\*[\s\S]*?\*\//g, '').trim().toLowerCase();
  if (prop === 'color' || prop === 'background-color') {
    if (BADGE_COLOR_NAMES.has(value)) return value;
    if (/^#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/.test(value)) return value;
    return null;
  }
  if (prop === 'font-weight') {
    if (value === 'normal' || value === 'bold') return value;
    if (/^[1-9]00$/.test(value)) return value; // 100..900
    return null;
  }
  if (prop === 'border-radius') {
    if (value === '0' || value === '0px') return '0';
    const m = /^([1-9]|[1-5][0-9]|6[0-4])px$/.exec(value); // 1..64 px
    return m ? m[0] : null;
  }
  if (prop === 'text-align') {
    return value === 'left' || value === 'center' || value === 'right' ? value : null;
  }
  return null;
}

function sanitizeBadgeStyle(input) {
  const withoutComments = String(input ?? '').replace(/\/\*[\s\S]*?\*\//g, '');
  const order = [];
  const effective = new Map(); // prop -> normalized value (last legal wins)
  let firstIndex = new Map(); // prop -> position of first legal occurrence
  const declarations = withoutComments.split(';');
  for (let index = 0; index < declarations.length; index += 1) {
    const decl = declarations[index];
    const colon = decl.indexOf(':');
    if (colon === -1) continue;
    const prop = decodeCssEscapes(decl.slice(0, colon)).trim().toLowerCase();
    if (!BADGE_PROPERTIES.has(prop)) continue;
    const value = normalizeBadgeValue(prop, decl.slice(colon + 1));
    if (value === null) continue; // invalid declaration ignored
    if (!firstIndex.has(prop)) {
      firstIndex.set(prop, index);
      order.push(prop);
    }
    effective.set(prop, value); // last legal value wins
  }
  return order
    .sort((a, b) => firstIndex.get(a) - firstIndex.get(b))
    .map((prop) => `${prop}:${effective.get(prop)}`)
    .join(';');
}

/* ------------------------------------------------------------------ */
/* Configuration cleaning                                              */
/* ------------------------------------------------------------------ */

function marketOf(activity) {
  const m = activity && activity.market;
  if (m === undefined || m === null) return '';
  return String(m);
}

function cleanConfigValue(value, removed) {
  if (Array.isArray(value)) return value.map((item) => cleanConfigValue(item, removed));
  if (!isPlainRecord(value)) return value;
  const output = {};
  for (const [key, item] of Object.entries(value)) {
    if (RESERVED_KEYS.has(key)) {
      removed.keys += 1; // parent subtree removed as one key
      continue;
    }
    if (ADDRESS_KEYS.has(key)) {
      if (typeof item === 'string' && isValidAddress(item)) {
        output[key] = item; // legal address kept verbatim
      } else {
        removed.addresses += 1;
      }
      continue;
    }
    if (key === 'copyHtml' && typeof item === 'string') {
      output[key] = sanitizeCopyHtml(item);
      continue;
    }
    if (key === 'badgeStyle' && typeof item === 'string') {
      output[key] = sanitizeBadgeStyle(item);
      continue;
    }
    output[key] = cleanConfigValue(item, removed);
  }
  return output;
}

function findCanonicalCycles(nodes, adjacency) {
  const ids = [...nodes].sort(compareText);
  const found = new Set();
  for (const start of ids) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (cur) => {
      const neighbors = adjacency.get(cur);
      if (!neighbors) return;
      for (const next of [...neighbors].sort(compareText)) {
        if (next === start) {
          // Canonical form: smallest node (start) as both head and tail.
          found.add(JSON.stringify([...path, start]));
        } else if (!onPath.has(next) && compareText(next, start) > 0) {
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
  return [...found].map((k) => JSON.parse(k)).sort(compareStringArrays);
}

export function cleanConfig(value) {
  if (!isPlainRecord(value)) {
    throw new Error('expected a campaign configuration object');
  }
  const removed = { addresses: 0, keys: 0 };
  const config = cleanConfigValue(value, removed);

  // Duplicate coupon codes grouped by market; normalization is trim + uppercase.
  const groups = new Map();
  for (const activity of Array.isArray(config.activities) ? config.activities : []) {
    if (!isPlainRecord(activity) || typeof activity.id !== 'string') continue;
    const market = marketOf(activity);
    const coupons = Array.isArray(activity.coupons) ? activity.coupons : [];
    for (const coupon of coupons) {
      if (!isPlainRecord(coupon) || typeof coupon.code !== 'string') continue;
      const code = coupon.code.trim().toUpperCase();
      const groupKey = market + '\u0000' + code;
      let group = groups.get(groupKey);
      if (!group) {
        group = { market, code, activities: [] };
        groups.set(groupKey, group);
      }
      group.activities.push(activity.id); // one entry per declaration
    }
  }
  const duplicate_codes = [...groups.values()]
    .filter((g) => g.activities.length >= 2)
    .map((g) => ({ market: g.market, code: g.code, activities: g.activities }))
    .sort((a, b) => compareText(a.market, b.market) || compareText(a.code, b.code));

  // Exclusion cycles scoped per market; edges only resolve to same-market ids.
  const graphs = new Map();
  for (const activity of Array.isArray(config.activities) ? config.activities : []) {
    if (!isPlainRecord(activity) || typeof activity.id !== 'string') continue;
    const market = marketOf(activity);
    if (!graphs.has(market)) graphs.set(market, new Map());
    const graph = graphs.get(market);
    if (!graph.has(activity.id)) graph.set(activity.id, new Set());
  }
  for (const activity of Array.isArray(config.activities) ? config.activities : []) {
    if (!isPlainRecord(activity) || typeof activity.id !== 'string') continue;
    const market = marketOf(activity);
    const graph = graphs.get(market);
    if (!graph || !graph.has(activity.id)) continue;
    const edges = graph.get(activity.id);
    const excludes = Array.isArray(activity.excludes) ? activity.excludes : [];
    for (const name of excludes) {
      if (typeof name !== 'string' || name === activity.id) continue; // other activities only
      if (graph.has(name)) edges.add(name);
    }
  }
  const exclusion_cycles = [];
  for (const [market, graph] of graphs) {
    for (const cycle of findCanonicalCycles(graph.keys(), graph)) {
      exclusion_cycles.push({ market, cycle });
    }
  }
  exclusion_cycles.sort((a, b) => compareText(a.market, b.market) || compareStringArrays(a.cycle, b.cycle));

  return { ok: true, config, removed, duplicate_codes, exclusion_cycles };
}

/* ------------------------------------------------------------------ */
/* Release package audit                                               */
/* ------------------------------------------------------------------ */

function isValidPackagePath(p) {
  if (typeof p !== 'string' || p.length === 0) return false;
  if (p.includes('\\') || p.startsWith('/') || CONTROL_CHAR_RE.test(p)) return false;
  const segments = p.split('/');
  return !segments.some((seg) => seg === '' || seg === '.' || seg === '..');
}

function walkRegularFiles(root) {
  const files = [];
  const walk = (dir, prefix) => {
    let entries;
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const rel = prefix === '' ? entry.name : prefix + '/' + entry.name;
      if (entry.isDirectory()) {
        walk(join(dir, entry.name), rel);
      } else if (entry.isFile()) {
        files.push(rel); // symlinks report isFile()=false and are ignored
      }
    }
  };
  walk(root, '');
  return files;
}

/* ---- base64 / utf-8 helpers for inline source maps and SRI ---- */

const B64_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_INDEX = new Map([...B64_ALPHABET].map((c, i) => [c, i]));

function base64ToBytes(input) {
  const clean = String(input).replace(/[^A-Za-z0-9+/=]/g, '');
  const bytes = [];
  for (let i = 0; i < clean.length; i += 4) {
    const c0 = B64_INDEX.get(clean[i]);
    const c1 = B64_INDEX.get(clean[i + 1] ?? '=');
    const c2Char = clean[i + 2];
    const c3Char = clean[i + 3];
    const c2 = c2Char === undefined || c2Char === '=' ? -1 : B64_INDEX.get(c2Char);
    const c3 = c3Char === undefined || c3Char === '=' ? -1 : B64_INDEX.get(c3Char);
    if (c0 === undefined || c1 === undefined || c0 < 0 || c1 < 0) break;
    bytes.push((c0 << 2) | (c1 >> 4));
    if (c2 >= 0) bytes.push(((c1 & 0x0f) << 4) | (c2 >> 2));
    if (c3 >= 0) bytes.push(((c2 & 0x03) << 6) | c3);
  }
  return new Uint8Array(bytes);
}

function utf8Decode(bytes) {
  let out = '';
  let i = 0;
  while (i < bytes.length) {
    const b = bytes[i++];
    let cp;
    if (b < 0x80) cp = b;
    else if ((b & 0xe0) === 0xc0) cp = ((b & 0x1f) << 6) | (bytes[i++] & 0x3f);
    else if ((b & 0xf0) === 0xe0) {
      cp = ((b & 0x0f) << 12) | ((bytes[i++] & 0x3f) << 6) | (bytes[i++] & 0x3f);
    } else if ((b & 0xf8) === 0xf0) {
      cp = ((b & 0x07) << 18) | ((bytes[i++] & 0x3f) << 12) | ((bytes[i++] & 0x3f) << 6) | (bytes[i++] & 0x3f);
    } else cp = b;
    out += String.fromCodePoint(cp);
  }
  return out;
}

function parseDataUriMap(token) {
  const comma = token.indexOf(',');
  if (comma === -1) throw new Error('bad data uri');
  const meta = token.slice(5, comma); // strip leading "data:"
  const payload = token.slice(comma + 1);
  if (/(?:^|;)base64(?:;|$)/i.test(meta)) {
    return JSON.parse(utf8Decode(base64ToBytes(payload)));
  }
  return JSON.parse(decodeURIComponent(payload));
}

/* ---- source map VLQ lookup ---- */

function decodeVlqAt(str, pos) {
  let result = 0;
  let shift = 0;
  for (;;) {
    if (pos >= str.length) throw new Error('truncated vlq');
    const digit = B64_INDEX.get(str[pos]);
    pos += 1;
    if (digit === undefined) throw new Error('bad vlq digit');
    result += (digit & 31) * 2 ** shift;
    shift += 5;
    if ((digit & 32) === 0) break;
  }
  const negative = result & 1;
  return [(result >> 1) * (negative ? -1 : 1), pos];
}

// Last segment on generated line gl whose generated column is <= gc.
// Source cumulative state is carried across lines; generated column resets.
function locateSegment(mappings, gl, gc) {
  const lines = String(mappings == null ? '' : mappings).split(';');
  if (gl < 0 || gl >= lines.length) return null;
  let genCol = 0;
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  let best = null;
  for (let li = 0; li <= gl; li += 1) {
    genCol = 0; // column offsets are relative to line start
    const segments = lines[li].split(',');
    for (const seg of segments) {
      if (seg === '') continue; // empty mapping segment only delimits
      let pos = 0;
      let fieldCount = 0;
      let d;
      [d, pos] = decodeVlqAt(seg, pos); genCol += d; fieldCount += 1;
      let dSrc = 0;
      let dLine = 0;
      let dCol = 0;
      if (pos < seg.length) { [dSrc, pos] = decodeVlqAt(seg, pos); fieldCount += 1; }
      if (pos < seg.length) { [dLine, pos] = decodeVlqAt(seg, pos); fieldCount += 1; }
      if (pos < seg.length) { [dCol, pos] = decodeVlqAt(seg, pos); fieldCount += 1; }
      if (fieldCount >= 4) {
        srcIdx += dSrc;
        srcLine += dLine;
        srcCol += dCol;
      }
      if (li === gl && genCol <= gc) {
        best = { srcIdx, srcLine, srcCol };
      }
    }
  }
  return best;
}

function findSourceMappingUrl(text) {
  let last = null;
  const lineRe = /\/\/[#@]?\s*sourceMappingURL\s*=\s*([^\s\r\n]+)/g;
  let m;
  while ((m = lineRe.exec(text)) !== null) last = m[1];
  const blockRe = /\/\*[#@]?\s*sourceMappingURL\s*=\s*([^\s*]+)\s*\*\//g;
  while ((m = blockRe.exec(text)) !== null) last = m[1];
  return last;
}

function unavailableLocation() {
  return { source: null, source_line: null, source_column: null };
}

function locateMappingInMap(mapJson, line1, col1, baseDir) {
  const gl = line1 - 1;
  const gc = col1 - 1;
  let targetMap = mapJson;
  let hit = null;
  if (Array.isArray(mapJson.sections)) {
    // Indexed ("segmented") v3 map. Section offset column applies to the first
    // line only; later lines restart at column 0.
    let chosen = null;
    for (const section of mapJson.sections) {
      const offset = (section && section.offset) || { line: 0, column: 0 };
      const ol = Number(offset.line) || 0;
      const oc = Number(offset.column) || 0;
      if (gl < ol) continue;
      let innerLine;
      let innerCol;
      if (gl === ol) {
        if (gc < oc) continue;
        innerLine = 0;
        innerCol = gc - oc;
      } else {
        innerLine = gl - ol;
        innerCol = gc;
      }
      const inner = section && section.map;
      if (!inner) continue;
      const h = locateSegment(inner.mappings || '', innerLine, innerCol);
      if (h) chosen = { map: inner, hit: h };
    }
    if (!chosen) return unavailableLocation();
    targetMap = chosen.map;
    hit = chosen.hit;
  } else {
    hit = locateSegment(mapJson.mappings || '', gl, gc);
    if (!hit) return unavailableLocation();
  }
  const sources = Array.isArray(targetMap.sources) ? targetMap.sources : [];
  const sourceRef = sources[hit.srcIdx];
  if (typeof sourceRef !== 'string') return unavailableLocation();
  const sourceRoot = typeof targetMap.sourceRoot === 'string' ? targetMap.sourceRoot : '';
  const source = posix.normalize(posix.join(baseDir || '.', sourceRoot, sourceRef));
  return { source, source_line: hit.srcLine + 1, source_column: hit.srcCol + 1 };
}

function resolveCredentialMapping(directory, scriptRel, scriptText, line1, col1) {
  const token = findSourceMappingUrl(scriptText);
  if (!token) return unavailableLocation();
  let mapJson;
  let baseDir = posix.dirname(scriptRel); // inline maps are based on the script
  if (token.startsWith('data:')) {
    try {
      mapJson = parseDataUriMap(token);
    } catch {
      return unavailableLocation();
    }
  } else {
    const urlPath = token.split(/[?#]/)[0]; // drop query / fragment
    if (/^[a-z][a-z0-9+.-]*:/i.test(urlPath) || urlPath.startsWith('//')) {
      return unavailableLocation(); // remote map: no network requests
    }
    const mapRel = posix.normalize(posix.join(posix.dirname(scriptRel), urlPath));
    let mapText;
    try {
      mapText = readFileSync(join(directory, mapRel), 'utf8');
      mapJson = JSON.parse(mapText);
    } catch {
      return unavailableLocation();
    }
    baseDir = posix.dirname(mapRel); // map-relative paths root at the map file
  }
  if (!isPlainRecord(mapJson)) return unavailableLocation();
  return locateMappingInMap(mapJson, line1, col1, baseDir);
}

function countPrefixLines(text, index) {
  let count = 1;
  for (let k = 0; k < index; k += 1) if (text[k] === '\n') count += 1;
  return count;
}

function bytesEqual(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) return false;
  return true;
}

export function auditRelease(directory) {
  const manifest = JSON.parse(readFileSync(join(directory, 'promo-release.json'), 'utf8'));
  if (!isPlainRecord(manifest)) {
    throw new Error('promo-release.json must contain a JSON object');
  }
  for (const section of ['entries', 'modules', 'activities']) {
    if (hasOwn(manifest, section) && !isPlainRecord(manifest[section])) {
      throw new Error('promo-release.json: "' + section + '" must be an object keyed by identifier');
    }
  }
  const entries = isPlainRecord(manifest.entries) ? manifest.entries : {};
  const modules = isPlainRecord(manifest.modules) ? manifest.modules : {};
  const activities = isPlainRecord(manifest.activities) ? manifest.activities : {};

  const brokenMap = new Map();
  const integrityMap = new Map();
  const addBroken = (owner, ref, reason) => {
    const key = owner + '\u0000' + String(ref) + '\u0000' + reason;
    if (!brokenMap.has(key)) brokenMap.set(key, { owner, ref: String(ref), reason });
  };
  const addIntegrity = (owner, file, reason) => {
    const key = owner + '\u0000' + String(file) + '\u0000' + reason;
    if (!integrityMap.has(key)) integrityMap.set(key, { owner, file: String(file), reason });
  };

  const used = new Set(['promo-release.json']);
  const fileState = new Map();
  const digestCache = new Map();

  const checkFileState = (rel) => {
    if (fileState.has(rel)) return fileState.get(rel);
    if (!isValidPackagePath(rel)) {
      fileState.set(rel, 'invalid');
      return 'invalid';
    }
    let st = null;
    try {
      st = statSync(join(directory, rel));
    } catch {
      st = null;
    }
    const state = st && st.isFile() ? 'ok' : 'missing';
    fileState.set(rel, state);
    return state;
  };

  const declaredDigests = (rec) => {
    const raw = rec && rec.integrity;
    const tokens = [];
    if (typeof raw === 'string') {
      tokens.push(...raw.split(/\s+/).filter(Boolean));
    } else if (Array.isArray(raw)) {
      for (const item of raw) {
        if (typeof item === 'string') tokens.push(...item.split(/\s+/).filter(Boolean));
      }
    }
    const strong = [];
    for (const token of tokens) {
      const m = /^(sha256|sha384|sha512)-(.+)$/i.exec(token);
      if (m) strong.push({ alg: m[1].toLowerCase(), value: m[2] });
    }
    return strong; // weak algorithms (sha1/md5/...) are simply absent here
  };

  const evaluateIntegrity = (owner, file, rec, isEntry) => {
    const strong = declaredDigests(rec);
    if (isEntry && strong.length === 0) {
      addIntegrity(owner, file, 'weak_or_missing');
      return;
    }
    if (strong.length === 0) return;
    if (checkFileState(file) !== 'ok') return; // missing/invalid files are reported as refs
    let mismatch = false;
    for (const { alg, value } of strong) {
      const expectedLen = alg === 'sha256' ? 32 : alg === 'sha384' ? 48 : 64;
      if (!/^[A-Za-z0-9+/]+={0,2}$/.test(value) || base64ToBytes(value).length !== expectedLen) {
        mismatch = true; // strong prefix with malformed digest content
        continue;
      }
      const cacheKey = file + '\u0000' + alg;
      let digest = digestCache.get(cacheKey);
      if (!digest) {
        digest = createHash(alg).update(readFileSync(join(directory, file))).digest();
        digestCache.set(cacheKey, digest);
      }
      if (!bytesEqual(base64ToBytes(value), digest)) mismatch = true;
    }
    if (mismatch) addIntegrity(owner, file, 'mismatch');
  };

  // Entries.
  for (const [id, rec] of Object.entries(entries)) {
    const owner = 'entry:' + id;
    const file = isPlainRecord(rec) ? rec.file : undefined;
    if (typeof file === 'string') {
      used.add(file);
      const state = checkFileState(file);
      if (state === 'invalid') addBroken(owner, file, 'invalid_path');
      else if (state === 'missing') addBroken(owner, file, 'missing_file');
    } else {
      addBroken(owner, file === undefined ? '' : file, 'invalid_path');
    }
    if (isPlainRecord(rec) && Array.isArray(rec.imports)) {
      for (const mid of rec.imports) {
        if (typeof mid === 'string' && !hasOwn(modules, mid)) addBroken(owner, mid, 'unknown_module');
      }
    }
    evaluateIntegrity(owner, typeof file === 'string' ? file : '', rec, true);
  }

  // Modules.
  const moduleGraph = new Map();
  for (const [id, rec] of Object.entries(modules)) {
    const owner = 'module:' + id;
    const file = isPlainRecord(rec) ? rec.file : undefined;
    const edges = new Set();
    if (isPlainRecord(rec) && Array.isArray(rec.imports)) {
      for (const mid of rec.imports) {
        if (typeof mid !== 'string') continue;
        if (hasOwn(modules, mid)) edges.add(mid);
        else addBroken(owner, mid, 'unknown_module');
      }
    }
    moduleGraph.set(id, edges);
    if (typeof file === 'string') {
      used.add(file);
      const state = checkFileState(file);
      if (state === 'invalid') addBroken(owner, file, 'invalid_path');
      else if (state === 'missing') addBroken(owner, file, 'missing_file');
    } else {
      addBroken(owner, file === undefined ? '' : file, 'invalid_path');
    }
    evaluateIntegrity(owner, typeof file === 'string' ? file : '', rec, false);
  }

  // Activities.
  for (const [aid, activity] of Object.entries(activities)) {
    if (!isPlainRecord(activity)) continue;
    const entryId = activity.entry;
    if (!hasOwn(entries, entryId)) {
      addBroken('activity:' + aid + ':entry',
        typeof entryId === 'string' ? entryId : (entryId === undefined || entryId === null ? '' : String(entryId)),
        'unknown_entry');
    }
    const components = isPlainRecord(activity.components) ? activity.components : {};
    for (const [slot, moduleId] of Object.entries(components)) {
      const owner = 'activity:' + aid + ':component:' + slot;
      if (typeof moduleId !== 'string') {
        addBroken(owner, moduleId === undefined ? '' : moduleId, 'unknown_module');
        continue;
      }
      if (!hasOwn(modules, moduleId)) {
        addBroken(owner, moduleId, 'unknown_module');
        continue;
      }
      // A component pointing at a declared-but-broken module file reports the file too.
      const moduleRec = modules[moduleId];
      const mfile = isPlainRecord(moduleRec) ? moduleRec.file : undefined;
      if (typeof mfile === 'string') {
        const state = checkFileState(mfile);
        if (state === 'invalid') addBroken(owner, mfile, 'invalid_path');
        else if (state === 'missing') addBroken(owner, mfile, 'missing_file');
      }
    }
    const media = Array.isArray(activity.media) ? activity.media : [];
    for (const mediaPath of media) {
      if (typeof mediaPath !== 'string') continue;
      used.add(mediaPath);
      const owner = 'activity:' + aid + ':media';
      const state = checkFileState(mediaPath);
      if (state === 'invalid') addBroken(owner, mediaPath, 'invalid_path');
      else if (state === 'missing') addBroken(owner, mediaPath, 'missing_file');
    }
  }

  // Orphan regular assets (recursive; manifest itself and *.map excluded).
  const orphan_assets = walkRegularFiles(directory)
    .filter((rel) => rel !== 'promo-release.json' && !rel.endsWith('.map') && !used.has(rel))
    .sort(compareText);

  const broken_refs = [...brokenMap.values()].sort((a, b) =>
    compareText(a.owner, b.owner) || compareText(a.ref, b.ref) || compareText(a.reason, b.reason));
  const integrity_failures = [...integrityMap.values()].sort((a, b) =>
    compareText(a.owner, b.owner) || compareText(a.file, b.file) || compareText(a.reason, b.reason));

  const module_cycles = findCanonicalCycles(moduleGraph.keys(), moduleGraph);

  // Demo credentials in declared scripts (modules), located through maps.
  const credentialMap = new Map();
  for (const [moduleId, rec] of Object.entries(modules)) {
    const file = isPlainRecord(rec) ? rec.file : undefined;
    if (typeof file !== 'string' || !isValidPackagePath(file) || checkFileState(file) !== 'ok') continue;
    let text;
    try {
      text = readFileSync(join(directory, file), 'utf8');
    } catch {
      continue;
    }
    const markerRe = /PROMO_DEMO_[A-Z0-9]{16,}/g;
    let match;
    while ((match = markerRe.exec(text)) !== null) {
      const index = match.index;
      const line = countPrefixLines(text, index); // 1-based line
      const lineStart = text.lastIndexOf('\n', index - 1) + 1;
      const column = index - lineStart + 1; // JS indices are UTF-16 units
      const location = resolveCredentialMapping(directory, file, text, line, column);
      const record = { file, line, column, ...location };
      credentialMap.set(JSON.stringify(record), record);
    }
  }
  const credential_locations = [...credentialMap.values()].sort((a, b) =>
    compareText(a.file, b.file) || a.line - b.line || a.column - b.column);

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    integrity_failures,
    module_cycles,
    credential_locations,
  };
}

/* ------------------------------------------------------------------ */
/* CLI                                                                 */
/* ------------------------------------------------------------------ */

function main(argv) {
  const [command, target, ...extra] = argv;
  if (!target || extra.length > 0 || !['clean', 'audit'].includes(command)) {
    throw new Error('usage: node promoshield.mjs clean CONFIG | audit DIRECTORY');
  }
  if (command === 'clean') {
    const value = JSON.parse(readFileSync(target, 'utf8'));
    return cleanConfig(value);
  }
  return auditRelease(target);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (error) {
    console.log(JSON.stringify({ ok: false, error: error && error.message ? error.message : String(error) }));
    process.exitCode = 1;
  }
}

