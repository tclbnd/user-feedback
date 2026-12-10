import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, existsSync, statSync } from 'node:fs';
import { join, resolve, relative, isAbsolute, sep, posix, dirname } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';

/* ------------------------------------------------------------------ */
/* Shared constants and small helpers                                  */
/* ------------------------------------------------------------------ */

const STRONG_SRI = { sha256: 32, sha384: 48, sha512: 64 };
const CONNECTOR_TYPES = new Set(['GBT_DC', 'GBT_AC', 'CCS2', 'CHADEMO', 'NACS']);
const BILLING_RULES = new Set(['tou-tier', 'flat-kwh', 'idle-penalty']);
const PROTO_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const ZERO_WIDTH_CODEPOINTS = new Set([0x200b, 0x200c, 0x200d, 0x200e, 0x200f, 0x2028, 0x2029, 0x202a, 0x202b, 0x202c, 0x202d, 0x202e, 0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0xfeff]);
function hasControlOrZeroWidth(s) {
  const str = String(s);
  for (let i = 0; i < str.length; i++) {
    const cp = str.codePointAt(i);
    if (cp <= 0x1f || cp === 0x7f || ZERO_WIDTH_CODEPOINTS.has(cp)) return true;
    if (cp > 0xffff) i++; // advance past surrogate pair second unit
  }
  return false;
}
const TOKEN_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const DOMAIN_HOST_RE = /^[A-Za-z0-9._-]+$/;

function cmpStr(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function cmpCycle(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const c = cmpStr(String(a[i]), String(b[i]));
    if (c !== 0) return c;
  }
  return a.length - b.length;
}

/* ------------------------------------------------------------------ */
/* Percent-decoding (multi-layer) and safe site paths                  */
/* ------------------------------------------------------------------ */

function decodePercentLayers(s) {
  let cur = String(s);
  for (let round = 0; round < 8; round++) {
    const next = cur
      .replace(/%u([0-9a-fA-F]{4})/g, (_, h) => String.fromCharCode(parseInt(h, 16)))
      .replace(/%([0-9a-fA-F]{2})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function pathHasTraversal(decodedPath) {
  return decodedPath.split('/').some((seg) => seg === '.' || seg === '..');
}

function isSafeSitePath(p) {
  if (typeof p !== 'string' || p.length === 0) return false;
  if (!p.startsWith('/') || p[1] === '/') return false;
  if (p.includes('//') || p.includes('\\')) return false;
  if (hasControlOrZeroWidth(p)) return false;
  let pathPart = p;
  const cuts = [p.indexOf('?'), p.indexOf('#')].filter((i) => i >= 0);
  if (cuts.length) pathPart = p.slice(0, Math.min(...cuts));
  if (pathHasTraversal(pathPart)) return false;
  const decoded = decodePercentLayers(pathPart);
  if (decoded.includes('//') || decoded.includes('\\')) return false;
  if (hasControlOrZeroWidth(decoded)) return false;
  if (pathHasTraversal(decoded)) return false;
  return true;
}

/* ------------------------------------------------------------------ */
/* IPv4 / IPv6 classification                                          */
/* ------------------------------------------------------------------ */

function parseCanonicalIPv4(host) {
  const parts = String(host).split('.');
  if (parts.length !== 4) return null;
  const nums = [];
  for (const part of parts) {
    if (!/^(0|[1-9][0-9]*)$/.test(part)) return null;
    const n = Number(part);
    if (!Number.isInteger(n) || n > 255) return null;
    nums.push(n);
  }
  return ((nums[0] << 24) >>> 0) + ((nums[1] << 16) >>> 0) + ((nums[2] << 8) >>> 0) + nums[3];
}

function looksLikeIPv4Variant(host) {
  const h = String(host);
  if (!/^[0-9a-fA-FxX.]+$/.test(h) || h.includes(':')) return false;
  const parts = h.split('.');
  const numToken = /^(?:0[xX][0-9a-fA-F]+|0[0-7]+|[1-9][0-9]*|0)$/;
  if (parts.length === 1) return /^(?:0[xX][0-9a-fA-F]+|[0-9]+)$/.test(h);
  if (parts.length >= 2 && parts.length <= 4) return parts.every((p) => numToken.test(p));
  return false;
}

function ipv4IsPublic(n) {
  const a = (n >>> 24) & 255;
  const b = (n >>> 16) & 255;
  const c = (n >>> 8) & 255;
  if (a === 0) return false; // 0.0.0.0/8 "this network" / zero segment
  if (a === 10) return false; // RFC1918
  if (a === 127) return false; // loopback
  if (a === 169 && b === 254) return false; // link-local
  if (a === 172 && b >= 16 && b <= 31) return false; // RFC1918
  if (a === 100 && b >= 64 && b <= 127) return false; // CGNAT shared 100.64/10
  if (a === 192 && b === 0 && c === 0) return false; // IETF protocol assignments
  if (a === 192 && b === 0 && c === 2) return false; // TEST-NET-1
  if (a === 192 && b === 168) return false; // RFC1918
  if (a === 192 && b === 88 && c === 99) return false; // 6to4 relay anycast
  if (a === 198 && (b === 18 || b === 19)) return false; // benchmarking
  if (a === 198 && b === 51 && c === 100) return false; // TEST-NET-2
  if (a === 203 && b === 0 && c === 113) return false; // TEST-NET-3
  if (a >= 224) return false; // multicast 224/4 + reserved 240/4 + broadcast
  return true;
}

function parseIPv6Groups(raw) {
  let s = String(raw).trim();
  const zone = s.indexOf('%');
  if (zone >= 0) s = s.slice(0, zone);
  const lastColon = s.lastIndexOf(':');
  const tail = lastColon >= 0 ? s.slice(lastColon + 1) : '';
  if (tail.includes('.')) {
    const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(tail);
    if (!m) return null;
    const oct = m.slice(1).map(Number);
    if (oct.some((o) => o > 255)) return null;
    const hi = (oct[0] << 8) | oct[1];
    const lo = (oct[2] << 8) | oct[3];
    s = s.slice(0, lastColon + 1) + hi.toString(16) + ':' + lo.toString(16);
  }
  const halves = s.split('::');
  if (halves.length > 2) return null;
  const head = halves[0] ? halves[0].split(':') : [];
  const tailGroups = halves.length === 2 && halves[1] ? halves[1].split(':') : [];
  let groups;
  if (halves.length === 2) {
    const missing = 8 - head.length - tailGroups.length;
    if (missing < 0) return null;
    groups = [...head, ...Array(missing).fill('0'), ...tailGroups];
  } else {
    groups = head;
  }
  if (groups.length !== 8) return null;
  const nums = groups.map((g) => (/^[0-9a-fA-F]{1,4}$/.test(g) ? parseInt(g, 16) : NaN));
  if (nums.some((n) => Number.isNaN(n))) return null;
  return nums;
}

function ipv6IsPublic(g) {
  const allZero = g.every((x) => x === 0);
  if (allZero) return false; // :: unspecified
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0 && g[6] === 0 && g[7] === 1) return false; // ::1
  if ((g[0] & 0xff00) === 0xff00) return false; // multicast ff00::/8
  if ((g[0] & 0xfe00) === 0xfc00) return false; // ULA fc00::/7
  if ((g[0] & 0xffc0) === 0xfe80) return false; // link-local fe80::/10
  if ((g[0] & 0xffc0) === 0xfec0) return false; // site-local fec0::/10
  if (g[0] === 0x0100 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0 && g[6] === 0 && g[7] === 0) return false; // 100::/64 discard
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false; // 2001:db8::/32 documentation
  const v4InTail = ((g[6] << 16) >>> 0) | g[7];
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
    return ipv4IsPublic(v4InTail >>> 0); // ::ffff:a.b.c.d mapped
  }
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return ipv4IsPublic(v4InTail >>> 0); // IPv4-compatible ::a.b.c.d
  }
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return ipv4IsPublic(v4InTail >>> 0); // NAT64 well-known 64:ff9b::/96
  }
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0001 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return false; // NAT64 local prefix 64:ff9b:1::/48
  }
  if (g[0] === 0x2001 && g[1] === 0x0000) {
    return ipv4IsPublic(v4InTail >>> 0); // Teredo 2001::/32, client IPv4 in tail
  }
  if (g[0] === 0x2002) {
    const embedded = (((g[1] << 16) >>> 0) | g[2]) >>> 0; // 6to4 2002::/16
    return ipv4IsPublic(embedded);
  }
  return true;
}

/* ------------------------------------------------------------------ */
/* Endpoint validation                                                  */
/* ------------------------------------------------------------------ */

function splitAuthority(raw) {
  const m = /^([a-zA-Z][a-zA-Z0-9+.-]*):\/\//.exec(raw);
  if (!m) return null;
  const rest = raw.slice(m[0].length);
  const end = rest.search(/[/?#]/);
  const authority = end === -1 ? rest : rest.slice(0, end);
  const pathStart = end === -1 ? rest.length : end;
  let pathPart = end === -1 ? '' : rest.slice(pathStart);
  const q = pathPart.search(/[?#]/);
  if (q >= 0) pathPart = pathPart.slice(0, q);
  return { scheme: m[1], authority, pathPart, rest };
}

function validateEndpoint(value, { allowRelative }) {
  if (typeof value !== 'string' || value.length === 0) return false;
  if (hasControlOrZeroWidth(value)) return false;
  if (allowRelative && value.startsWith('/')) return isSafeSitePath(value);

  const parts = splitAuthority(value);
  if (!parts) return false;
  if (parts.scheme.toLowerCase() !== 'https') return false; // only encrypted public links
  if (parts.authority.includes('@')) return false; // embedded credentials

  let u;
  try {
    u = new URL(value);
  } catch {
    return false;
  }
  if (u.protocol.toLowerCase() !== 'https:') return false;
  if (u.username !== '' || u.password !== '') return false;

  let auth = parts.authority;
  const at = auth.lastIndexOf('@');
  if (at >= 0) auth = auth.slice(at + 1);

  if (auth.startsWith('[')) {
    const close = auth.indexOf(']');
    if (close === -1) return false;
    const ipv6Raw = auth.slice(1, close);
    const groups = parseIPv6Groups(ipv6Raw);
    if (!groups || !ipv6IsPublic(groups)) return false;
  } else {
    const colon = auth.lastIndexOf(':');
    const host = colon >= 0 ? auth.slice(0, colon) : auth;
    if (!DOMAIN_HOST_RE.test(host)) return false;
    const canonicalV4 = parseCanonicalIPv4(host);
    if (canonicalV4 !== null) {
      if (!ipv4IsPublic(canonicalV4)) return false;
    } else if (looksLikeIPv4Variant(host)) {
      return false; // octal / hex / single-integer / short-form numeric deformation
    } else {
      const h = host.replace(/\.$/, '').toLowerCase();
      if (h === 'localhost') return false;
      if (h.endsWith('.local') || h.endsWith('.internal') || h.endsWith('.localhost') || h.endsWith('.home.arpa')) {
        return false;
      }
    }
  }

  const rawPath = parts.pathPart;
  if (rawPath) {
    if (rawPath.includes('\\')) return false;
    if (pathHasTraversal(rawPath)) return false;
    const decoded = decodePercentLayers(rawPath);
    if (decoded.includes('\\')) return false;
    if (hasControlOrZeroWidth(decoded)) return false;
    if (pathHasTraversal(decoded)) return false;
  }
  return true;
}

/* ------------------------------------------------------------------ */
/* HTML sanitizer (entity-normalized streaming whitelist filter)        */
/* ------------------------------------------------------------------ */

const HTML_NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©', reg: '®',
  trade: '™', hellip: '…', mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’', ldquo: '“',
  rdquo: '”', laquo: '«', raquo: '»', middot: '·', deg: '°', times: '×', divide: '÷',
  micro: 'µ', para: '¶', sect: '§', bull: '•', thinsp: ' ', zwnj: '‌', zwj: '‍',
  feff: '﻿',
};

function decodeHtmlEntitiesOnce(s) {
  return s
    .replace(/&#x([0-9a-fA-F]+);?/g, (_, h) => {
      try { return String.fromCodePoint(parseInt(h, 16)); } catch { return _; }
    })
    .replace(/&#(\d+);?/g, (_, d) => {
      try { return String.fromCodePoint(parseInt(d, 10)); } catch { return _; }
    })
    .replace(/&([a-zA-Z][a-zA-Z0-9]+);?/g, (m, name) =>
      Object.prototype.hasOwnProperty.call(HTML_NAMED_ENTITIES, name) ? HTML_NAMED_ENTITIES[name] : m);
}

function decodeHtmlEntitiesToFixedPoint(s) {
  let cur = String(s);
  for (let i = 0; i < 10; i++) {
    const next = decodeHtmlEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const HTML_DANGEROUS = new Set([
  'script', 'style', 'iframe', 'frame', 'frameset', 'object', 'embed', 'applet',
  'svg', 'math', 'template', 'form', 'button', 'select', 'textarea', 'input',
  'link', 'meta', 'base', 'basefont', 'isindex', 'xml', 'noscript', 'noembed',
  'noframes', 'portal', 'audio', 'video', 'source', 'track',
]);
const HTML_ALLOWED = new Set([
  'a', 'abbr', 'address', 'article', 'aside', 'b', 'bdi', 'bdo', 'blockquote', 'br',
  'caption', 'cite', 'code', 'col', 'colgroup', 'data', 'dd', 'del', 'details', 'dfn',
  'div', 'dl', 'dt', 'em', 'figcaption', 'figure', 'footer', 'h1', 'h2', 'h3', 'h4',
  'h5', 'h6', 'header', 'hr', 'i', 'img', 'ins', 'kbd', 'li', 'main', 'mark', 'nav',
  'ol', 'p', 'pre', 'q', 'rp', 'rt', 'ruby', 's', 'samp', 'section', 'small', 'span',
  'strong', 'sub', 'summary', 'sup', 'table', 'tbody', 'td', 'tfoot', 'th', 'thead',
  'time', 'tr', 'u', 'ul', 'var', 'wbr',
]);
const HTML_VOID = new Set(['br', 'hr', 'img', 'col', 'wbr']);
const HTML_GLOBAL_ATTRS = new Set(['class', 'lang', 'title']);


function escapeHtmlText(t) {
  return String(t).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttr(v) {
  return escapeHtmlText(v).replace(/"/g, '&quot;');
}

const HTML_VOID_ALL = new Set(['br', 'hr', 'img', 'col', 'wbr', 'input', 'link', 'meta', 'base', 'embed', 'source', 'track', 'area', 'param']);

function parseHtmlStartTag(html, i) {
  const nameMatch = /^<([a-zA-Z][a-zA-Z0-9-]*)/.exec(html.slice(i, i + 256));
  if (!nameMatch) return null;
  const name = nameMatch[1].toLowerCase();
  const N = html.length;
  let j = i + nameMatch[0].length;
  const attrs = [];
  let selfClosing = false;
  let closed = false;
  while (j < N) {
    const c = html[j];
    if (/\s/.test(c)) { j++; continue; }
    if (c === '>') { closed = true; j++; break; }
    if (c === '/' && html[j + 1] === '>') { selfClosing = true; closed = true; j += 2; break; }
    if (c === '/') { j++; continue; }
    let an = '';
    while (j < N && !/[\s=/>"']/.test(html[j])) { an += html[j]; j++; }
    let av = '';
    while (j < N && /\s/.test(html[j])) j++;
    if (html[j] === '=') {
      j++;
      while (j < N && /\s/.test(html[j])) j++;
      if (html[j] === '"' || html[j] === "'") {
        const q = html[j];
        j++;
        while (j < N && html[j] !== q) { av += html[j]; j++; }
        if (j < N) j++;
      } else {
        while (j < N && !/[\s>]/.test(html[j])) { av += html[j]; j++; }
      }
    }
    if (an) attrs.push({ name: an, value: av });
  }
  return { name, attrs, selfClosing, closed, end: j };
}

function filterHtmlAttrs(name, attrs) {
  const kept = [];
  for (const a of attrs) {
    const an = String(a.name || '').toLowerCase();
    if (!an || /[\x00-\x1f\x7f]/.test(an)) continue;
    if (an.startsWith('on')) continue; // all event handler attributes
    if (an === 'style') continue; // inline style injection
    if (HTML_GLOBAL_ATTRS.has(an)) { kept.push({ name: an, value: a.value }); continue; }
    if (name === 'img' && an === 'alt') { kept.push({ name: 'alt', value: a.value }); continue; }
    if (name === 'a' && an === 'href') {
      const v = String(a.value == null ? '' : a.value);
      if (/^#[\w.-]+$/.test(v) || validateEndpoint(v, { allowRelative: true })) {
        kept.push({ name: 'href', value: v });
      }
      continue;
    }
    if (name === 'img' && an === 'src') {
      const v = String(a.value == null ? '' : a.value);
      if (validateEndpoint(v, { allowRelative: true })) kept.push({ name: 'src', value: v });
      continue;
    }
    // every other attribute (id, target, srcset, formaction, ...) is dropped
  }
  return kept;
}

// Single-pass streaming sanitizer: entity-normalized input, whitelist output,
// whole dangerous subtrees skipped (rawtext-aware for script/style).
function sanitizeHtml(s) {
  if (typeof s !== 'string') return s;
  const html = decodeHtmlEntitiesToFixedPoint(s);
  const N = html.length;
  let out = '';
  let i = 0;
  const stack = [];
  let skipDepth = 0;
  let skipRaw = null;

  const skipCommentLike = () => {
    if (html.startsWith('<!--', i)) { const e = html.indexOf('-->', i + 4); i = e === -1 ? N : e + 3; return true; }
    if (html.startsWith('<![CDATA[', i)) { const e = html.indexOf(']]>', i + 9); i = e === -1 ? N : e + 3; return true; }
    if (html.startsWith('<!', i) || html.startsWith('<?', i)) { const e = html.indexOf('>', i); i = e === -1 ? N : e + 1; return true; }
    return false;
  };

  while (i < N) {
    if (skipRaw) {
      const re = new RegExp('</\\s*' + skipRaw + '\\s*>', 'gi');
      re.lastIndex = i;
      const m = re.exec(html);
      i = m ? m.index + m[0].length : N;
      skipRaw = null;
      continue;
    }

    if (skipDepth > 0) {
      if (skipCommentLike()) continue;
      if (html[i] === '<' && html[i + 1] === '/') {
        const m = /^<\/\s*([a-zA-Z][a-zA-Z0-9-]*)\s*>/.exec(html.slice(i, i + 200));
        if (m) { skipDepth--; i += m[0].length; }
        else { const e = html.indexOf('>', i); i = e === -1 ? N : e + 1; }
        continue;
      }
      if (html[i] === '<' && /[a-zA-Z]/.test(html[i + 1] || '')) {
        const tag = parseHtmlStartTag(html, i);
        if (tag && tag.closed) {
          if ((tag.name === 'script' || tag.name === 'style') && !tag.selfClosing) skipRaw = tag.name;
          else if (!tag.selfClosing && !HTML_VOID_ALL.has(tag.name)) skipDepth++;
          i = tag.end;
        } else { i++; }
        continue;
      }
      i++;
      continue;
    }

    if (skipCommentLike()) continue;

    if (html[i] === '<' && html[i + 1] === '/') {
      const m = /^<\/\s*([a-zA-Z][a-zA-Z0-9-]*)\s*>/.exec(html.slice(i, i + 200));
      if (m) {
        const name = m[1].toLowerCase();
        for (let d = stack.length - 1; d >= 0; d--) {
          if (stack[d].name === name) {
            const entry = stack[d];
            stack.length = d;
            if (entry.kept && !HTML_VOID.has(name)) out += '</' + name + '>';
            break;
          }
        }
        i += m[0].length;
      } else {
        const e = html.indexOf('>', i);
        i = e === -1 ? N : e + 1;
      }
      continue;
    }

    if (html[i] === '<' && /[a-zA-Z]/.test(html[i + 1] || '')) {
      const tag = parseHtmlStartTag(html, i);
      if (!tag || !tag.closed) { out += escapeHtmlText('<'); i++; continue; }
      const name = tag.name;
      if (HTML_DANGEROUS.has(name)) {
        if (name === 'script' || name === 'style') skipRaw = name;
        else if (!tag.selfClosing && !HTML_VOID_ALL.has(name)) skipDepth = 1;
        // void dangerous tags (input/meta/link/embed/...) are dropped as a single tag
        i = tag.end;
        continue;
      }
      if (!HTML_ALLOWED.has(name)) {
        if (!tag.selfClosing && !HTML_VOID.has(name)) stack.push({ name, kept: false });
        i = tag.end;
        continue;
      }
      const keptAttrs = filterHtmlAttrs(name, tag.attrs);
      out += '<' + name;
      for (const a of keptAttrs) out += ' ' + a.name + '="' + escapeHtmlAttr(a.value) + '"';
      out += '>';
      if (!tag.selfClosing && !HTML_VOID.has(name)) stack.push({ name, kept: true });
      i = tag.end;
      continue;
    }

    if (html[i] === '<') { out += escapeHtmlText('<'); i++; continue; }
    let j = html.indexOf('<', i);
    if (j === -1) j = N;
    out += escapeHtmlText(html.slice(i, j));
    i = j;
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* CSS card style sanitizer                                            */
/* ------------------------------------------------------------------ */

function splitCssDeclarations(s) {
  const out = [];
  let depth = 0;
  let quote = null;
  let start = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (quote) {
      if (c === quote && s[i - 1] !== '\\') quote = null;
      continue;
    }
    if (c === '"' || c === "'") { quote = c; continue; }
    if (c === '(') depth++;
    else if (c === ')') depth = Math.max(0, depth - 1);
    else if (c === ';' && depth === 0) { out.push(s.slice(start, i)); start = i + 1; }
  }
  out.push(s.slice(start));
  return out;
}

function decodeCssEscapes(s) {
  return s
    .replace(/\\([0-9a-fA-F]{1,6})(?:[ \t\n\r\f]?)/g, (_, h) => {
      try { return String.fromCodePoint(parseInt(h, 16)); } catch { return ''; }
    })
    .replace(/\\(.)/g, '$1');
}

function sanitizeCss(s) {
  if (typeof s !== 'string') return s;
  let css = s.replace(/\/\*[\s\S]*?\*\//g, '');
  css = css.replace(/\/\*[\s\S]*$/g, ''); // unterminated comment
  css = decodeCssEscapes(css);
  const kept = [];
  for (const rawDecl of splitCssDeclarations(css)) {
    const d = rawDecl.trim();
    if (!d) continue;
    if (/[{}]/.test(d) || d.startsWith('@')) continue; // rule blocks / at-rules such as @import
    const colon = d.indexOf(':');
    if (colon <= 0) continue;
    const prop = d.slice(0, colon).trim().toLowerCase();
    const probe = d.toLowerCase();
    if (prop === 'behavior' || prop === '-moz-binding') continue;
    if (/expression\s*\(/.test(probe)) continue;
    if (/url\s*\(/.test(probe)) continue;
    if (/image-set\s*\(/.test(probe)) continue;
    if (/(?:^|[\s;])behavior\s*:/.test(probe) || /-moz-binding\s*:/.test(probe)) continue;
    if (/javascript\s*:/.test(probe) || /vbscript\s*:/.test(probe)) continue;
    if (/data\s*:\s*text\/html/i.test(probe)) continue;
    kept.push(d);
  }
  return kept.join('; ');
}

/* ------------------------------------------------------------------ */
/* OCPI custom headers                                                 */
/* ------------------------------------------------------------------ */

function cleanOcpiHeaders(obj, rem) {
  const out = {};
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return out;
  const accepted = [];
  for (const [key, value] of Object.entries(obj)) {
    if (PROTO_KEYS.has(key)) { rem.keys++; continue; }
    if (typeof key !== 'string' || !TOKEN_RE.test(key) || /[\x00-\x1f\x7f]/.test(key)) {
      rem.headers++;
      continue;
    }
    if (typeof value !== 'string') { rem.headers++; continue; }
    if (/[\x00-\x08\x0a-\x1f\x7f]/.test(value)) { rem.headers++; continue; } // \r \n \0 and other controls
    accepted.push({ key, value, lower: key.toLowerCase() });
  }
  const groups = new Map();
  for (const e of accepted) {
    if (!groups.has(e.lower)) groups.set(e.lower, []);
    groups.get(e.lower).push(e);
  }
  for (const group of groups.values()) {
    if (group.length > 1) { rem.headers += group.length; continue; } // all case-insensitive dupes dropped
    out[group[0].key] = group[0].value;
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* Recursive policy cleaning                                           */
/* ------------------------------------------------------------------ */

function cleanNode(v, rem) {
  if (Array.isArray(v)) return v.map((item) => cleanNode(item, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (PROTO_KEYS.has(k)) { rem.keys++; continue; }
    if (k === 'roamingPushUrl') {
      if (typeof val === 'string' && validateEndpoint(val, { allowRelative: false })) out[k] = val;
      else rem.addresses++;
    } else if (k === 'tariffTableUrl' || k === 'stationGuideUrl') {
      if (typeof val === 'string' && validateEndpoint(val, { allowRelative: true })) out[k] = val;
      else rem.addresses++;
    } else if (k === 'connectorTypes') {
      if (Array.isArray(val)) {
        const kept = [];
        const seen = new Set();
        for (const c of val) {
          if (typeof c !== 'string') { rem.types++; continue; }
          const norm = c.trim().toUpperCase();
          if (!CONNECTOR_TYPES.has(norm)) { rem.types++; continue; }
          if (seen.has(norm)) continue;
          seen.add(norm);
          kept.push(norm);
        }
        out[k] = kept;
      } else {
        out[k] = cleanNode(val, rem);
      }
    } else if (k === 'billingRule') {
      if (typeof val === 'string') {
        const norm = val.trim().toLowerCase();
        if (BILLING_RULES.has(norm)) out[k] = norm;
        else rem.policies++;
      } else {
        rem.policies++; // non-string billing enum is abnormal and removed
      }
    } else if (k === 'ocpiHeaders') {
      out[k] = cleanOcpiHeaders(val, rem);
    } else if (k === 'tariffNoteHtml' || k === 'safetyTipHtml') {
      out[k] = typeof val === 'string' ? sanitizeHtml(val) : cleanNode(val, rem);
    } else if (k === 'chargerCardCss') {
      out[k] = typeof val === 'string' ? sanitizeCss(val) : cleanNode(val, rem);
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* Canonical directed simple-cycle enumeration (min-node rotation)     */
/* ------------------------------------------------------------------ */

function findCanonicalCycles(adjacency) {
  const graph = new Map();
  const ensure = (n) => {
    const key = String(n);
    if (!graph.has(key)) graph.set(key, new Set());
    return graph.get(key);
  };
  if (adjacency instanceof Map) {
    for (const [node, neighbors] of adjacency) {
      const set = ensure(node);
      for (const nb of neighbors) set.add(String(nb));
    }
  } else {
    for (const [node, neighbors] of Object.entries(adjacency || {})) {
      const set = ensure(node);
      for (const nb of neighbors || []) set.add(String(nb));
    }
  }
  for (const set of graph.values()) for (const nb of set) ensure(nb);
  const adjSorted = new Map();
  for (const [node, set] of graph) adjSorted.set(node, [...set].sort(cmpStr));
  const nodes = [...graph.keys()].sort(cmpStr);
  const cycles = [];
  for (const start of nodes) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (cur) => {
      for (const nb of adjSorted.get(cur)) {
        if (nb < start) continue;
        if (nb === start) { cycles.push([...path, start]); continue; }
        if (onPath.has(nb)) continue;
        onPath.add(nb);
        path.push(nb);
        dfs(nb);
        path.pop();
        onPath.delete(nb);
      }
    };
    dfs(start);
  }
  cycles.sort(cmpCycle);
  return cycles;
}

function normalizeEvseCode(code) {
  return String(code == null ? '' : code)
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .toUpperCase();
}

export function cleanRoamingPolicies(val) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0, types: 0 };
  const config = cleanNode(val, removed);
  const policies = config && Array.isArray(config.policies) ? config.policies : [];

  // Variant pile-code conflicts per operator
  const pileByOperator = new Map();
  for (const p of policies) {
    if (!p || typeof p !== 'object') continue;
    const op = p.operatorId;
    const pid = p.id;
    const chargers = Array.isArray(p.chargers) ? p.chargers : [];
    for (const ch of chargers) {
      if (!ch || typeof ch !== 'object' || typeof ch.evseCode !== 'string') continue;
      const code = normalizeEvseCode(ch.evseCode);
      if (!code) continue;
      if (!pileByOperator.has(op)) pileByOperator.set(op, new Map());
      const byCode = pileByOperator.get(op);
      if (!byCode.has(code)) byCode.set(code, { count: 0, ids: new Set() });
      const rec = byCode.get(code);
      rec.count++;
      if (pid !== undefined && pid !== null) rec.ids.add(String(pid));
    }
  }
  const duplicate_piles = [];
  for (const [op, byCode] of pileByOperator) {
    for (const [evseCode, rec] of byCode) {
      if (rec.count > 1) {
        duplicate_piles.push({
          operatorId: op,
          evseCode,
          policies: [...rec.ids].sort(cmpStr),
        });
      }
    }
  }
  duplicate_piles.sort((a, b) => cmpStr(String(a.operatorId), String(b.operatorId)) || cmpStr(a.evseCode, b.evseCode));

  // Global roaming partner graph -> all canonical closed loops
  const peerGraph = new Map();
  for (const p of policies) {
    if (!p || typeof p !== 'object' || p.operatorId === undefined || p.operatorId === null) continue;
    const opKey = String(p.operatorId);
    if (!peerGraph.has(opKey)) peerGraph.set(opKey, new Set());
    const peers = Array.isArray(p.partnerPeers) ? p.partnerPeers : [];
    for (const peer of peers) {
      let label = null;
      if (typeof peer === 'string' || typeof peer === 'number') label = String(peer);
      else if (peer && typeof peer === 'object') {
        const candidate = peer.operatorId ?? peer.id ?? peer.peer ?? peer.target ?? peer.partner;
        if (candidate !== undefined && candidate !== null) label = String(candidate);
      }
      if (label !== null) peerGraph.get(opKey).add(label);
    }
  }
  const roaming_cycles = findCanonicalCycles(peerGraph).map((cycle) => ({ operatorId: cycle[0], cycle }));
  roaming_cycles.sort((a, b) => cmpCycle(a.cycle, b.cycle));

  return { ok: true, config, removed, duplicate_piles, roaming_cycles };
}


/* ------------------------------------------------------------------ */
/* Mini-program static package audit                                   */
/* ------------------------------------------------------------------ */

function walkRegularFiles(root) {
  const out = [];
  const walk = (dir, relPrefix) => {
    let entries;
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const ent of entries) {
      const rel = relPrefix ? relPrefix + '/' + ent.name : ent.name;
      if (ent.isDirectory()) walk(join(dir, ent.name), rel);
      else if (ent.isFile()) out.push(rel.split(sep).join('/'));
    }
  };
  walk(root, '');
  return out.sort(cmpStr);
}

function checkDeclaredPath(root, declared) {
  if (typeof declared !== 'string' || declared.trim() === '') return { ok: false };
  const norm = declared.replace(/\\/g, '/');
  const abs = isAbsolute(norm) ? resolve(norm) : resolve(root, norm);
  const rel = relative(root, abs).split(sep).join('/');
  if (rel === '' || rel.startsWith('..') || isAbsolute(rel)) return { ok: false }; // missing/root/out-of-bounds
  let st;
  try {
    st = statSync(abs);
  } catch {
    return { ok: false };
  }
  if (!st.isFile()) return { ok: false };
  return { ok: true, abs, rel };
}

function normalizeAssets(assets) {
  if (assets === undefined || assets === null) return [];
  if (typeof assets === 'string') return [assets];
  if (Array.isArray(assets)) {
    return assets
      .map((a) => (typeof a === 'string' ? a : a && (a.path ?? a.file ?? a.src ?? a.url)))
      .filter((x) => typeof x === 'string' && x.length > 0);
  }
  if (typeof assets === 'object') return Object.keys(assets);
  return [];
}

/* ---------------- Strong SRI ---------------- */

const SRI_REASON_RANK = { malformed: 3, weak_algorithm: 2, mismatch: 1 };

function validateIntegrity(buf, integrity) {
  if (integrity === undefined || integrity === null || String(integrity).trim() === '') return 'missing';
  const tokens = String(integrity).trim().split(/\s+/);
  let worst = null;
  const flag = (reason) => {
    if (!worst || SRI_REASON_RANK[reason] > SRI_REASON_RANK[worst]) worst = reason;
  };
  for (const tok of tokens) {
    const dash = tok.indexOf('-');
    if (dash <= 0) { flag('malformed'); continue; }
    const alg = tok.slice(0, dash).toLowerCase();
    const b64 = tok.slice(dash + 1);
    if (!Object.prototype.hasOwnProperty.call(STRONG_SRI, alg)) { flag('weak_algorithm'); continue; }
    const expectedLen = STRONG_SRI[alg];
    if (!/^[A-Za-z0-9+/]+={0,2}$/.test(b64) || b64.length % 4 !== 0) { flag('malformed'); continue; }
    let digest;
    try {
      digest = Buffer.from(b64, 'base64');
    } catch {
      flag('malformed');
      continue;
    }
    if (digest.length !== expectedLen || digest.toString('base64') !== b64) { flag('malformed'); continue; }
    if (!createHash(alg).update(buf).digest().equals(digest)) flag('mismatch');
  }
  return worst;
}

/* ---------------- Source Map v3 + credential reversal ---------------- */

const CREDENTIAL_RE = /EVSE_API_[A-Z0-9]{16,}/g;
const VLQ_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const SOURCEMAP_DIRECTIVE_RE = /(?:\/\/[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\r\n]*))|(?:\/\*[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^*]*?)\*\/)/gi;

function extractMapDirectives(src) {
  const out = [];
  SOURCEMAP_DIRECTIVE_RE.lastIndex = 0;
  let m;
  while ((m = SOURCEMAP_DIRECTIVE_RE.exec(src)) !== null) {
    const url = (m[1] !== undefined ? m[1] : m[2] || '').trim();
    if (url) out.push({ url, index: m.index });
  }
  return out;
}

function parseDataMap(spec) {
  const comma = spec.indexOf(',');
  if (comma === -1) return null;
  const meta = spec.slice(5, comma);
  const payload = spec.slice(comma + 1);
  let text;
  if (/;base64/i.test(meta)) text = Buffer.from(payload, 'base64').toString('utf8');
  else text = decodeURIComponent(payload);
  return JSON.parse(text);
}

function loadExternalMap(spec, baseDir, stack) {
  let url = String(spec);
  const cut = url.search(/[?#]/);
  if (cut >= 0) url = url.slice(0, cut);
  let abs;
  if (url.startsWith('data:')) return null;
  if (url.startsWith('file:')) {
    try { abs = fileURLToPath(url); } catch { return null; }
  } else if (/^[a-z][a-z0-9+.-]*:/i.test(url)) {
    return null; // remote / unsupported scheme: offline audit cannot fetch
  } else if (isAbsolute(url)) {
    abs = url;
  } else {
    abs = resolve(baseDir, url.replace(/\\/g, '/'));
  }
  if (stack.has(abs)) return null; // circular map reference guard
  stack.add(abs);
  let text;
  try {
    text = readFileSync(abs, 'utf8');
  } catch {
    return null;
  }
  let map;
  try {
    map = JSON.parse(text);
  } catch {
    return null;
  }
  if (!map || typeof map !== 'object') return null;
  return { map, abs, baseDir: dirname(abs) };
}

function vlqDecodeAt(str, pos) {
  let result = 0;
  let shift = 0;
  while (pos < str.length) {
    const digit = VLQ_CHARS.indexOf(str[pos]);
    pos++;
    if (digit < 0) return null;
    const continuation = digit & 32;
    result += (digit & 31) << shift;
    if (!continuation) break;
    shift += 5;
    if (shift > 35) return null;
  }
  return { value: (result & 1) ? -(result >> 1) : (result >> 1), pos };
}

function compileMapMappings(map, offsetLine, offsetCol, owner, lineIndex) {
  const mappingLines = typeof map.mappings === 'string' ? map.mappings.split(';') : [];
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  for (let li = 0; li < mappingLines.length; li++) {
    const genLine = offsetLine + li;
    const lineStr = mappingLines[li];
    const segments = [];
    lineIndex.set(genLine, segments);
    if (!lineStr) continue;
    try {
      let genCol = 0;
      let lSrcIdx = srcIdx;
      let lSrcLine = srcLine;
      let lSrcCol = srcCol;
      let lNameIdx = nameIdx;
      const segStrings = lineStr.split(',');
      for (const seg of segStrings) {
        if (!seg) continue;
        let p = 0;
        const dGen = vlqDecodeAt(seg, p);
        if (!dGen) throw new Error('bad VLQ');
        p = dGen.pos;
        genCol += dGen.value;
        const rec = { genCol: (li === 0 ? offsetCol : 0) + genCol, mapped: false, owner };
        if (p < seg.length) {
          const dS = vlqDecodeAt(seg, p); if (!dS) throw new Error('bad VLQ'); p = dS.pos;
          const dL = vlqDecodeAt(seg, p); if (!dL) throw new Error('bad VLQ'); p = dL.pos;
          const dC = vlqDecodeAt(seg, p); if (!dC) throw new Error('bad VLQ'); p = dC.pos;
          lSrcIdx += dS.value;
          lSrcLine += dL.value;
          lSrcCol += dC.value;
          rec.mapped = true;
          rec.srcIdx = lSrcIdx;
          rec.srcLine = lSrcLine;
          rec.srcCol = lSrcCol;
          if (p < seg.length) {
            const dN = vlqDecodeAt(seg, p);
            if (!dN) throw new Error('bad VLQ');
            lNameIdx += dN.value;
            rec.nameIdx = lNameIdx;
          }
        }
        segments.push(rec);
      }
      srcIdx = lSrcIdx;
      srcLine = lSrcLine;
      srcCol = lSrcCol;
      nameIdx = lNameIdx;
    } catch {
      segments.length = 0; // isolate a malformed mapping line
    }
  }
}

function buildMapIndex(map, baseDir, root, stack) {
  const lineIndex = new Map();
  const addMap = (m, offsetLine, offsetCol, ownerBaseDir) => {
    if (!m || typeof m !== 'object') return;
    const owner = {
      sources: Array.isArray(m.sources) ? m.sources : [],
      sourcesContent: Array.isArray(m.sourcesContent) ? m.sourcesContent : null,
      sourceRoot: typeof m.sourceRoot === 'string' ? m.sourceRoot : '',
      baseDir: ownerBaseDir,
      root,
    };
    compileMapMappings(m, offsetLine | 0, offsetCol | 0, owner, lineIndex);
    if (Array.isArray(m.sections)) {
      for (const sec of m.sections) {
        if (!sec || typeof sec !== 'object') continue;
        const off = sec.offset || { line: 0, column: 0 };
        let subMap = null;
        let subBase = baseDir;
        if (sec.map && typeof sec.map === 'object') {
          subMap = sec.map;
        } else if (typeof sec.url === 'string') {
          const loaded = loadExternalMap(sec.url, baseDir, stack);
          if (!loaded) continue;
          subMap = loaded.map;
          subBase = loaded.baseDir;
        }
        if (subMap) addMap(subMap, off.line | 0, off.column | 0, subBase);
      }
    }
  };
  addMap(map, 0, 0, baseDir);
  return lineIndex;
}

function resolveEffectiveMap(directives, scriptAbs, root) {
  for (let d = directives.length - 1; d >= 0; d--) {
    const spec = directives[d].url;
    const stack = new Set();
    let map = null;
    let baseDir = dirname(scriptAbs);
    if (spec.startsWith('data:')) {
      try {
        map = parseDataMap(spec);
      } catch {
        continue;
      }
    } else {
      const loaded = loadExternalMap(spec, baseDir, stack);
      if (!loaded) continue;
      map = loaded.map;
      baseDir = loaded.baseDir;
    }
    if (!map || typeof map !== 'object') continue;
    if (map.version !== 3 && typeof map.mappings !== 'string' && !Array.isArray(map.sections)) continue;
    const index = buildMapIndex(map, baseDir, root, stack);
    if (index.size === 0 && typeof map.mappings !== 'string' && !Array.isArray(map.sections)) continue;
    return { index };
  }
  return null;
}

function resolveSourceLogicalPath(sourceRoot, source) {
  let s = String(source == null ? '' : source).replace(/\\/g, '/');
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(s)) {
    try {
      s = new URL(s).pathname || s;
    } catch {
      s = s.replace(/^[a-z][a-z0-9+.-]*:\/\//i, '');
    }
  } else if (s.startsWith('file:')) {
    try { s = fileURLToPath(s).replace(/\\/g, '/'); } catch { /* keep */ }
  }
  const rootPart = String(sourceRoot || '').replace(/\\/g, '/');
  const combined = rootPart ? rootPart.replace(/\/+$/, '') + '/' + s : s;
  return posix.normalize(combined).replace(/^\/+/, '');
}

function locateMapping(index, genLine0, genCol0) {
  const segments = index.get(genLine0);
  if (!segments || segments.length === 0) return null;
  let chosen = null;
  for (const seg of segments) {
    if (seg.genCol <= genCol0 && seg.mapped) chosen = seg;
  }
  return chosen;
}

function confirmAgainstSource(seg, token, logicalSource) {
  const owner = seg.owner;
  let content = null;
  if (owner.sourcesContent && typeof owner.sourcesContent[seg.srcIdx] === 'string') {
    content = owner.sourcesContent[seg.srcIdx];
  } else {
    const candidates = [
      join(owner.root, logicalSource),
      join(owner.baseDir, logicalSource),
      join(owner.baseDir, owner.sourceRoot || '', owner.sources[seg.srcIdx] || ''),
    ];
    for (const cand of candidates) {
      try {
        if (existsSync(cand) && statSync(cand).isFile()) {
          content = readFileSync(cand, 'utf8');
          break;
        }
      } catch { /* try next */ }
    }
  }
  if (typeof content !== 'string') return false;
  const lines = content.split(/\r\n|\n|\r/);
  const line = lines[seg.srcLine];
  if (typeof line !== 'string') return false;
  if (line.slice(seg.srcCol, seg.srcCol + token.length) === token) return true;
  CREDENTIAL_RE.lastIndex = 0;
  let m;
  while ((m = CREDENTIAL_RE.exec(line)) !== null) {
    if (m[0] === token && m.index <= seg.srcCol && m.index + m[0].length >= seg.srcCol + 1) return true;
  }
  return false;
}

function scanScriptCredentials(fileRel, absPath, content, root, sink) {
  const matches = [];
  CREDENTIAL_RE.lastIndex = 0;
  let m;
  while ((m = CREDENTIAL_RE.exec(content)) !== null) matches.push(m);
  if (matches.length === 0) return;
  const directives = extractMapDirectives(content);
  const mapIndex = directives.length > 0 ? resolveEffectiveMap(directives, absPath, root) : null;
  for (const mt of matches) {
    const prefix = content.slice(0, mt.index);
    const line = prefix.split('\n').length;
    const lastNewline = prefix.lastIndexOf('\n');
    const column = mt.index - lastNewline; // 1-based
    let source = fileRel;
    let sourceLine = line;
    let sourceColumn = column;
    let confirmed = false;
    if (mapIndex) {
      const seg = locateMapping(mapIndex.index, line - 1, column - 1);
      if (seg) {
        source = resolveSourceLogicalPath(seg.owner.sourceRoot, seg.owner.sources[seg.srcIdx]);
        sourceLine = seg.srcLine + 1;
        sourceColumn = seg.srcCol + 1;
        confirmed = confirmAgainstSource(seg, mt[0], source);
      }
    }
    sink.push({ file: fileRel, line, column, source, source_line: sourceLine, source_column: sourceColumn, confirmed });
  }
}

export function auditEvseMiniDist(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'evse-mini-manifest.json'), 'utf8'));
  const chunks = manifest && typeof manifest.chunks === 'object' && manifest.chunks ? manifest.chunks : {};

  const allFiles = walkRegularFiles(root);
  const broken_refs = [];
  const sri_issues = [];
  const credential_locations = [];
  const referenced = new Set(['evse-mini-manifest.json']);
  const scriptTargets = [];
  const moduleGraph = {};
  const seenScriptAbs = new Set();

  const rememberScript = (rel, abs) => {
    if (/\.(js|mjs|cjs)$/i.test(rel) && !seenScriptAbs.has(abs)) {
      seenScriptAbs.add(abs);
      scriptTargets.push({ rel, abs });
    }
  };

  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || typeof spec !== 'object') {
      moduleGraph[id] = [];
      continue;
    }
    moduleGraph[id] = Array.isArray(spec.imports) ? spec.imports.map((x) => String(x)) : [];

    if (spec.file !== undefined && spec.file !== null) {
      const checked = checkDeclaredPath(root, spec.file);
      if (!checked.ok) {
        broken_refs.push({ chunk: id, path: String(spec.file) }); // broken only; no SRI duplicate
      } else {
        referenced.add(checked.rel);
        const buf = readFileSync(checked.abs);
        const reason = validateIntegrity(buf, spec.integrity);
        if (reason) sri_issues.push({ chunk: id, path: checked.rel, reason });
        rememberScript(checked.rel, checked.abs);
      }
    }

    for (const assetPath of normalizeAssets(spec.assets)) {
      const checked = checkDeclaredPath(root, assetPath);
      if (!checked.ok) {
        broken_refs.push({ chunk: id, path: assetPath });
      } else {
        referenced.add(checked.rel);
        rememberScript(checked.rel, checked.abs);
      }
    }
  }

  for (const target of scriptTargets) {
    let content;
    try {
      content = readFileSync(target.abs, 'utf8');
    } catch {
      continue;
    }
    scanScriptCredentials(target.rel, target.abs, content, root, credential_locations);
  }

  const orphan_assets = allFiles.filter((rel) => {
    if (rel === 'evse-mini-manifest.json') return false;
    if (/\.map$/i.test(rel)) return false; // companion source maps are not orphan assets
    return !referenced.has(rel);
  });

  const module_cycles = findCanonicalCycles(moduleGraph);

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}

/* ------------------------------------------------------------------ */
/* Benchmark + CLI                                                     */
/* ------------------------------------------------------------------ */

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanRoamingPolicies(src);
  const a = auditEvseMiniDist(dir);
  return {
    ok: true,
    policies: (c.config && c.config.policies ? c.config.policies : []).length,
    removed: c.removed,
    duplicate_piles: c.duplicate_piles.length,
    roaming_cycles: c.roaming_cycles.length,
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
  if (cmd === 'clean') return cleanRoamingPolicies(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditEvseMiniDist(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node evguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
