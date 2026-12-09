import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { join, resolve, relative, dirname } from 'node:path';
import { pathToFileURL } from 'node:url';

const CURRENCIES = new Set(['CNY', 'USD', 'EUR', 'GBP', 'JPY', 'HKD', 'SGD']);
const SIGN_ALGS = new Set(['ed25519', 'es256', 'sm2-sm3']);
const DANGEROUS_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const SRI_LENGTHS = { sha256: 32, sha384: 48, sha512: 64 };

const cmpCode = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

function compareCycleArrays(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const c = cmpCode(a[i], b[i]);
    if (c) return c;
  }
  return a.length - b.length;
}

/* ---------------- endpoint validation ---------------- */

function hasBadUrlChar(s) {
  for (const ch of String(s)) {
    const c = ch.codePointAt(0);
    if (c <= 0x20 || (c >= 0x7f && c <= 0x9f) || c === 0xa0 || c === 0x1680 || c === 0x180e ||
        c === 0x2028 || c === 0x2029 || c === 0x202f || c === 0x205f || c === 0x3000 || c === 0xfeff ||
        (c >= 0x2000 && c <= 0x200a) || (c >= 0x200b && c <= 0x200f) || (c >= 0x2060 && c <= 0x2064)) return true;
  }
  return false;
}

function percentDecodeFixed(s) {
  let cur = String(s);
  for (let round = 0; round < 8; round++) {
    const next = cur.replace(/%([0-9a-fA-F]{2})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function parseNumTokenBig(tok) {
  if (/^0x[0-9a-fA-F]+$/.test(tok)) return BigInt('0x' + tok.slice(2));
  if (/^0[0-7]+$/.test(tok) && tok.length > 1) return BigInt('0o' + tok.slice(1));
  if (/^\d+$/.test(tok)) return BigInt(tok);
  return null;
}

function parseIPv4Literal(host) {
  const parts = host.split('.');
  if (parts.length === 1) {
    const n = parseNumTokenBig(parts[0]);
    if (n === null || n < 0n || n > 0xFFFFFFFFn) return null;
    return [(n >> 24n) & 255n, (n >> 16n) & 255n, (n >> 8n) & 255n, n & 255n].map(Number).join('.');
  }
  if (parts.length > 4) return null;
  const octets = [];
  for (let i = 0; i < parts.length; i++) {
    const isLast = i === parts.length - 1;
    const v = parseNumTokenBig(parts[i]);
    if (v === null || v < 0n) return null;
    if (parts.length === 4) {
      if (v > 255n) return null;
      octets.push(Number(v));
    } else if (!isLast) {
      if (v > 255n) return null;
      octets.push(Number(v));
    } else {
      const bytes = (4 - parts.length + 1) * 8;
      const max = (1n << BigInt(bytes)) - 1n;
      if (v > max) return null;
      for (let k = 0; k < bytes / 8; k++) octets.push(Number((v >> BigInt(bytes - 8 * (k + 1))) & 255n));
    }
  }
  return octets.length === 4 ? octets.join('.') : null;
}

const IPV4_BLOCKS = [
  [0, 0, 0, 0, 8], [10, 0, 0, 0, 8], [100, 64, 0, 0, 10], [127, 0, 0, 0, 8],
  [169, 254, 0, 0, 16], [172, 16, 0, 0, 12], [192, 0, 0, 0, 24], [192, 0, 2, 0, 24],
  [192, 88, 99, 0, 24], [192, 168, 0, 0, 16], [198, 18, 0, 0, 15], [198, 51, 100, 0, 24],
  [203, 0, 113, 0, 24], [224, 0, 0, 0, 4], [240, 0, 0, 0, 4],
];

function isBlockedIPv4(o) {
  const num = ((o[0] << 24) >>> 0) + (o[1] << 16) + (o[2] << 8) + o[3];
  for (const [b0, b1, b2, b3, bits] of IPV4_BLOCKS) {
    const base = ((b0 << 24) >>> 0) + (b1 << 16) + (b2 << 8) + b3;
    const mask = bits === 0 ? 0 : (0xFFFFFFFF << (32 - bits)) >>> 0;
    if ((num & mask) === (base & mask)) return true;
  }
  return false;
}

function parseIPv6Literal(input) {
  let s = input.toLowerCase();
  const pct = s.indexOf('%');
  if (pct !== -1) s = s.slice(0, pct);
  const v4m = s.match(/(?:^|:)((?:\d{1,3}\.){3}\d{1,3})$/);
  if (v4m) {
    const v4 = parseIPv4Literal(v4m[1]);
    if (!v4) return null;
    const o = v4.split('.').map(Number);
    s = s.slice(0, s.length - v4m[1].length) + ((o[0] << 8) | o[1]).toString(16) + ':' + ((o[2] << 8) | o[3]).toString(16);
  }
  let groups;
  const dc = s.indexOf('::');
  if (dc !== -1) {
    const left = s.slice(0, dc).split(':').filter(Boolean);
    const right = s.slice(dc + 2).split(':').filter(Boolean);
    const missing = 8 - left.length - right.length;
    if (missing < 0) return null;
    groups = [...left, ...new Array(missing).fill('0'), ...right];
  } else {
    groups = s.split(':');
  }
  if (groups.length !== 8) return null;
  const bytes = [];
  for (const g of groups) {
    if (!/^[0-9a-f]{1,4}$/.test(g)) return null;
    const v = parseInt(g, 16);
    bytes.push((v >> 8) & 255, v & 255);
  }
  return bytes;
}

function isBlockedIPv6(b) {
  if (b.every(x => x === 0)) return true; // ::
  if (b[15] === 1 && b.slice(0, 15).every(x => x === 0)) return true; // ::1
  if (b.slice(0, 10).every(x => x === 0) && b[10] === 0xff && b[11] === 0xff) return true; // ::ffff:
  if ((b[0] & 0xfe) === 0xfc) return true; // ULA fc00::/7
  if (b[0] === 0xfe && (b[1] & 0xc0) === 0x80) return true; // link-local
  if (b[0] === 0xff) return true; // multicast
  const w0 = (b[0] << 8) | b[1];
  const w1 = (b[2] << 8) | b[3];
  if (w0 === 0x2001 && w1 === 0x0000) return true; // Teredo
  if (w0 === 0x2001 && w1 === 0x0db8) return true; // documentation
  if (w0 === 0x2002) return true; // 6to4
  if (w0 === 0x0064 && w1 === 0xff9b) return true; // NAT64
  return (b[0] & 0xe0) !== 0x20; // only 2000::/3 global unicast
}

const LOCAL_DOMAIN_SUFFIXES = ['.localhost', '.local', '.localdomain', '.internal', '.lan', '.home', '.test', '.example', '.invalid', '.corp'];

function isPublicHost(host) {
  if (!host) return false;
  const h = host.toLowerCase();
  if (h.includes(':')) {
    const v6 = parseIPv6Literal(h);
    return !!v6 && !isBlockedIPv6(v6);
  }
  const v4 = parseIPv4Literal(h);
  if (v4) return !isBlockedIPv4(v4.split('.').map(Number));
  if (h === 'localhost' || h === 'ip6-localhost' || h === 'ip6-loopback') return false;
  for (const suf of LOCAL_DOMAIN_SUFFIXES) if (h.endsWith(suf)) return false;
  if (!h.includes('.')) return false;
  if (!/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/.test(h)) return false;
  if (/^\d+$/.test(h.slice(h.lastIndexOf('.') + 1))) return false;
  return true;
}

function pathPartOf(url) {
  const m = /^([^?#]*)([?#][\s\S]*)?$/.exec(url);
  return m ? m[1] : url;
}

function hasTraversal(decodedPath) {
  for (const seg of decodedPath.split('/')) if (seg === '.' || seg === '..') return true;
  return false;
}

function validateRelativePath(raw, decoded) {
  const rawPath = pathPartOf(raw);
  const decPath = pathPartOf(decoded);
  if (rawPath.includes('//') || decPath.includes('//')) return false;
  return !hasTraversal(decPath);
}

function parseHttpsAuthority(raw) {
  const m = /^https:\/\//i.exec(raw);
  if (!m) return null;
  const rest = raw.slice(m[0].length);
  const cut = rest.search(/[\/?#]/);
  const auth = cut === -1 ? rest : rest.slice(0, cut);
  const tail = cut === -1 ? '' : rest.slice(cut);
  if (auth.lastIndexOf('@') !== -1) return { credential: true };
  let hostPort = auth;
  let host;
  let port = null;
  if (hostPort.startsWith('[')) {
    const close = hostPort.indexOf(']');
    if (close === -1) return null;
    host = hostPort.slice(1, close);
    const after = hostPort.slice(close + 1);
    if (after) {
      if (!/^:\d+$/.test(after)) return null;
      port = Number(after.slice(1));
    }
  } else {
    const colon = hostPort.lastIndexOf(':');
    if (colon !== -1) {
      const maybePort = hostPort.slice(colon + 1);
      if (!/^\d+$/.test(maybePort)) return null;
      host = hostPort.slice(0, colon);
      port = Number(maybePort);
    } else {
      host = hostPort;
    }
  }
  if (!host) return null;
  if (port !== null && (!Number.isInteger(port) || port < 1 || port > 65535)) return null;
  return { host, tail };
}

function validateHttpsAbsolute(raw) {
  const parsed = parseHttpsAuthority(raw);
  if (!parsed || parsed.credential) return false;
  if (!isPublicHost(parsed.host)) return false;
  const rawPath = pathPartOf(parsed.tail);
  const decPath = pathPartOf(percentDecodeFixed(parsed.tail));
  if (rawPath.includes('//') || decPath.includes('//')) return false;
  return !hasTraversal(decPath);
}

/**
 * policy: 'public-https' (erpCallbackUrl) | 'site-or-https' (voucherViewUrl / attachmentUrl)
 */
export function validateEndpoint(raw, policy) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (raw.includes('\\') || hasBadUrlChar(raw)) return false;
  const decoded = percentDecodeFixed(raw);
  if (decoded.includes('\\') || hasBadUrlChar(decoded)) return false;
  if (policy === 'public-https') return validateHttpsAbsolute(raw);
  if (raw.startsWith('/')) {
    if (raw.startsWith('//')) return false;
    return validateRelativePath(raw, decoded);
  }
  if (/^https:\/\//i.test(raw)) return validateHttpsAbsolute(raw);
  return false;
}

/* ---------------- rich HTML sanitization ---------------- */

const HTML_NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©', reg: '®',
  trade: '™', hellip: '…', mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’', ldquo: '“',
  rdquo: '”', laquo: '«', raquo: '»', times: '×', divide: '÷', deg: '°', para: '¶',
  middot: '·', bull: '•', cent: '¢', pound: '£', yen: '¥', euro: '€', sect: '§',
  micro: 'µ', dagger: '†', Dagger: '‡', permil: '‰', sup1: '¹', sup2: '²', sup3: '³',
  frac12: '½', frac14: '¼', frac34: '¾', alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ',
  epsilon: 'ε', theta: 'θ', lambda: 'λ', mu: 'μ', pi: 'π', sigma: 'σ', phi: 'φ',
  omega: 'ω', Delta: 'Δ', Theta: 'Θ', Lambda: 'Λ', Pi: 'Π', Sigma: 'Σ', Phi: 'Φ',
  Omega: 'Ω', nbsp: ' ', thinsp: ' ', ensp: ' ', emsp: ' ',
};

function decodeHtmlEntitiesFixed(input) {
  let cur = String(input);
  if (!cur.includes('&')) return cur;
  for (let round = 0; round < 10; round++) {
    const next = cur.replace(/&(#x[0-9a-fA-F]+|#\d+|[a-zA-Z][a-zA-Z0-9]{0,31});?/g, (match, body) => {
      if (body[0] === '#') {
        try {
          const cp = body[1] === 'x' || body[1] === 'X' ? parseInt(body.slice(2), 16) : parseInt(body.slice(1), 10);
          if (Number.isInteger(cp) && cp >= 0 && cp <= 0x10FFFF) return String.fromCodePoint(cp);
        } catch { /* fall through */ }
        return match;
      }
      return Object.prototype.hasOwnProperty.call(HTML_NAMED_ENTITIES, body) ? HTML_NAMED_ENTITIES[body] : match;
    });
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const HTML_ALLOWED_TAGS = new Set([
  'p', 'br', 'b', 'strong', 'i', 'em', 'u', 's', 'del', 'ins', 'mark', 'small', 'sub', 'sup',
  'span', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'blockquote', 'pre',
  'code', 'hr', 'a', 'img', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption',
  'colgroup', 'col', 'figure', 'figcaption', 'abbr', 'cite', 'q', 'time', 'kbd', 'samp',
  'var', 'details', 'summary',
]);

const HTML_DANGER_SUBTREE_TAGS = [
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'svg', 'math', 'template',
  'noscript', 'noembed', 'noframes', 'frame', 'frameset', 'title', 'head', 'xml',
];

const DANGER_TAG_RULES = HTML_DANGER_SUBTREE_TAGS.map(tag => ({
  present: new RegExp('<' + tag + '\\b', 'i'),
  complete: new RegExp('<' + tag + '\\b[^>]*>[\\s\\S]*?<\\/' + tag + '\\s*>', 'gi'),
  openEof: new RegExp('<' + tag + '\\b[^>]*>[\\s\\S]*$', 'gi'),
  close: new RegExp('<\\/' + tag + '\\s*>', 'gi'),
}));

function stripDangerSubtrees(s) {
  let out = s;
  for (const rule of DANGER_TAG_RULES) {
    if (!rule.present.test(out)) continue;
    out = out.replace(rule.complete, '');
    out = out.replace(rule.openEof, '');
    out = out.replace(rule.close, '');
  }
  return out;
}

function stripHtmlStructuralNoise(s) {
  let out = s;
  if (out.indexOf('<!--') !== -1) {
    out = out.replace(/<!--[\s\S]*?-->/g, '').replace(/<!--[\s\S]*$/g, '');
  }
  if (out.indexOf('<![CDATA[') !== -1) {
    out = out.replace(/<!\[CDATA\[[\s\S]*?\]\]>/gi, '').replace(/<!\[CDATA\[[\s\S]*$/gi, '');
  }
  if (out.indexOf('<?') !== -1) out = out.replace(/<\?[\s\S]*?\?>/g, '');
  if (out.indexOf('<!') !== -1) {
    out = out.replace(/<!\s*[^>]*>/g, '').replace(/<![\s\S]*$/g, '');
  }
  return out;
}

function tokenizeHtml(s) {
  const tokens = [];
  let i = 0;
  while (i < s.length) {
    const lt = s.indexOf('<', i);
    if (lt === -1) { tokens.push({ type: 'text', value: s.slice(i) }); break; }
    if (lt > i) tokens.push({ type: 'text', value: s.slice(i, lt) });
    let j = lt + 1;
    let quote = null;
    while (j < s.length) {
      const c = s[j];
      if (quote) { if (c === quote) quote = null; }
      else if (c === '"' || c === "'") quote = c;
      else if (c === '>') break;
      j++;
    }
    if (j >= s.length) { tokens.push({ type: 'text', value: s.slice(lt) }); break; }
    tokens.push({ type: 'tag', raw: s.slice(lt, j + 1) });
    i = j + 1;
  }
  return tokens;
}

function parseHtmlTag(raw) {
  const inner = raw.slice(1, -1);
  let p = 0;
  let closing = false;
  if (inner[p] === '/') { closing = true; p++; }
  const nameStart = p;
  while (p < inner.length && /[a-zA-Z0-9-]/.test(inner[p])) p++;
  const name = inner.slice(nameStart, p);
  let selfClosing = false;
  let end = inner.length;
  if (inner[end - 1] === '/') { selfClosing = true; end--; }
  const attrs = [];
  while (p < end) {
    while (p < end && /\s/.test(inner[p])) p++;
    if (p >= end) break;
    const anStart = p;
    while (p < end && !/[\s=]/.test(inner[p])) p++;
    const an = inner.slice(anStart, p);
    let av = '';
    while (p < end && /\s/.test(inner[p])) p++;
    if (inner[p] === '=') {
      p++;
      while (p < end && /\s/.test(inner[p])) p++;
      if (inner[p] === '"' || inner[p] === "'") {
        const q = inner[p++];
        const vs = p;
        while (p < end && inner[p] !== q) p++;
        av = inner.slice(vs, p);
        if (inner[p] === q) p++;
      } else {
        const vs = p;
        while (p < end && !/\s/.test(inner[p])) p++;
        av = inner.slice(vs, p);
      }
    }
    if (an) attrs.push({ name: an, value: av });
  }
  return { name, closing, selfClosing, attrs };
}

function escapeHtmlText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttr(s) {
  return s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

const DROP_ATTR_NAMES = new Set(['style', 'formaction', 'action', 'background', 'poster', 'cite', 'longdesc', 'srcdoc', 'xmlns', 'xlink:href']);

function safeAnchorHref(href) {
  const h = href.trim();
  if (/^#[\w.-]+$/.test(h)) return h;
  return validateEndpoint(h, 'site-or-https') ? h : null;
}

export function sanitizeRichHtml(input) {
  if (typeof input !== 'string') return input;
  let s = decodeHtmlEntitiesFixed(input);
  s = stripHtmlStructuralNoise(s);
  s = stripDangerSubtrees(s);
  const tokens = tokenizeHtml(s);
  const out = [];
  for (const tok of tokens) {
    if (tok.type === 'text') { out.push(escapeHtmlText(tok.value)); continue; }
    const tag = parseHtmlTag(tok.raw);
    if (!tag.name || !/^[a-zA-Z][a-zA-Z0-9-]*$/.test(tag.name)) { out.push(escapeHtmlText(tok.raw)); continue; }
    const name = tag.name.toLowerCase();
    if (tag.closing) {
      if (HTML_ALLOWED_TAGS.has(name)) out.push('</' + name + '>');
      continue;
    }
    if (!HTML_ALLOWED_TAGS.has(name)) continue; // unwrap disallowed tags, keep inner text
    const kept = [];
    let srcValue = null;
    for (const attr of tag.attrs) {
      const an = attr.name.toLowerCase();
      if (an.startsWith('on')) continue; // event handlers
      if (DROP_ATTR_NAMES.has(an)) continue;
      if (an === 'href') {
        if (name !== 'a') continue;
        const safe = safeAnchorHref(attr.value);
        if (safe === null) continue;
        kept.push({ name: 'href', value: safe });
        continue;
      }
      if (an === 'src') {
        if (name !== 'img') continue;
        if (!validateEndpoint(attr.value.trim(), 'site-or-https')) { srcValue = false; break; }
        srcValue = attr.value.trim();
        kept.push({ name: 'src', value: srcValue });
        continue;
      }
      if (an.startsWith('src') || an === 'href' || an === 'formaction') continue;
      kept.push({ name: an, value: attr.value });
    }
    if (name === 'img' && srcValue === false) continue; // img without valid source: drop element
    let markup = '<' + name;
    for (const a of kept) markup += ' ' + a.name + '="' + escapeHtmlAttr(a.value) + '"';
    markup += '>';
    out.push(markup);
  }
  return out.join('');
}

/* ---------------- report CSS cleaning ---------------- */

const SAFE_CSS_PROPS = new Set([
  'color', 'background-color', 'background', 'background-image', 'background-position',
  'background-repeat', 'background-size', 'background-attachment', 'background-clip', 'background-origin',
  'font', 'font-family', 'font-size', 'font-style', 'font-variant', 'font-weight', 'font-stretch',
  'line-height', 'text-align', 'text-align-last', 'text-decoration', 'text-decoration-line',
  'text-decoration-color', 'text-decoration-style', 'text-decoration-thickness', 'text-indent',
  'text-transform', 'text-overflow', 'white-space', 'word-spacing', 'letter-spacing', 'word-break',
  'word-wrap', 'overflow-wrap', 'hyphens', 'vertical-align',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'border', 'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-width', 'border-style', 'border-color', 'border-top-width', 'border-right-width',
  'border-bottom-width', 'border-left-width', 'border-top-style', 'border-right-style',
  'border-bottom-style', 'border-left-style', 'border-top-color', 'border-right-color',
  'border-bottom-color', 'border-left-color', 'border-radius', 'border-top-left-radius',
  'border-top-right-radius', 'border-bottom-right-radius', 'border-bottom-left-radius',
  'border-collapse', 'border-spacing',
  'width', 'min-width', 'max-width', 'height', 'min-height', 'max-height',
  'display', 'visibility', 'opacity', 'overflow', 'overflow-x', 'overflow-y',
  'float', 'clear', 'position', 'top', 'right', 'bottom', 'left', 'z-index',
  'box-shadow', 'text-shadow', 'list-style', 'list-style-type', 'list-style-position',
  'table-layout', 'caption-side', 'empty-cells',
  'flex', 'flex-direction', 'flex-wrap', 'flex-flow', 'flex-grow', 'flex-shrink', 'flex-basis',
  'justify-content', 'align-items', 'align-self', 'align-content', 'order', 'gap', 'row-gap', 'column-gap',
  'grid', 'grid-template', 'grid-template-columns', 'grid-template-rows', 'grid-column', 'grid-row',
  'object-fit', 'object-position', 'outline', 'outline-color', 'outline-style', 'outline-width',
  'cursor', 'pointer-events', 'user-select', 'resize', 'box-sizing', 'appearance', 'direction',
  'unicode-bidi', 'content', 'quotes', 'counter-reset', 'counter-increment',
]);

const DANGEROUS_CSS_PROPS = new Set(['behavior', '-moz-binding', 'binding', 'filter']);
const CSS_DANGER_RE = /@import|expression\s*\(|url\s*\(|image-set\s*\(|javascript\s*:|vbscript\s*:|data\s*:|<\/?[a-z!]/i;

function stripCssComments(s) {
  return s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\*[\s\S]*$/g, '');
}

function unescapeCss(s) {
  return s.replace(/\\([0-9a-fA-F]{1,6})(?:[ \t\r\n\f]|(?![0-9a-fA-F]))?/g, (_, hex) => {
    try { return String.fromCodePoint(parseInt(hex, 16)); } catch { return ''; }
  }).replace(/\\(.)/g, '$1');
}

function splitCssChunks(s) {
  const chunks = [];
  let depthParen = 0;
  let quote = null;
  let start = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (quote) { if (c === quote) quote = null; continue; }
    if (c === '"' || c === "'") { quote = c; continue; }
    if (c === '(') depthParen++;
    else if (c === ')') depthParen = Math.max(0, depthParen - 1);
    else if ((c === ';' || c === '{' || c === '}') && depthParen === 0) {
      chunks.push(s.slice(start, i));
      start = i + 1;
    }
  }
  chunks.push(s.slice(start));
  return chunks;
}

export function cleanReportCss(input) {
  if (typeof input !== 'string') return input;
  const s = unescapeCss(stripCssComments(input));
  const kept = [];
  for (const rawChunk of splitCssChunks(s)) {
    const chunk = rawChunk.trim();
    if (!chunk) continue;
    const m = /^(-?[a-zA-Z][\w-]*)\s*:\s*([\s\S]*)$/.exec(chunk);
    if (!m) continue; // at-rules, selectors and noise
    const prop = m[1].toLowerCase();
    const value = m[2].trim();
    if (DANGEROUS_CSS_PROPS.has(prop)) continue;
    if (!SAFE_CSS_PROPS.has(prop)) continue;
    if (CSS_DANGER_RE.test(chunk)) continue;
    kept.push(chunk);
  }
  return kept.join('; ');
}

/* ---------------- approval policy cleaning ---------------- */

const URL_FIELD_POLICY = {
  erpCallbackUrl: 'public-https',
  voucherViewUrl: 'site-or-https',
  attachmentUrl: 'site-or-https',
};

const ABSENT = Symbol('absent');

function cleanErpHeaders(val, rem) {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return cleanConfigValue(val, rem);
  const groups = new Map();
  for (const [key, v] of Object.entries(val)) {
    if (DANGEROUS_KEYS.has(key)) { rem.keys++; continue; }
    if (typeof v !== 'string' || /[\r\n\0]/.test(key) || /[\r\n\0]/.test(v)) { rem.headers++; continue; }
    const low = key.toLowerCase();
    let group = groups.get(low);
    if (!group) { group = []; groups.set(low, group); }
    group.push({ key, value: v });
  }
  const out = {};
  for (const group of groups.values()) {
    if (group.length > 1) { rem.headers += group.length; continue; }
    out[group[0].key] = group[0].value;
  }
  return out;
}

function cleanConfigValue(v, rem, keyName) {
  if (Array.isArray(v)) return v.map(item => cleanConfigValue(item, rem));
  if (v && typeof v === 'object') {
    const out = {};
    for (const [k, val] of Object.entries(v)) {
      if (DANGEROUS_KEYS.has(k)) { rem.keys++; continue; }
      const cleaned = cleanConfigField(k, val, rem);
      if (cleaned !== ABSENT) out[k] = cleaned;
    }
    return out;
  }
  return v;
}

function cleanConfigField(k, val, rem) {
  const urlPolicy = URL_FIELD_POLICY[k];
  if (urlPolicy) {
    if (typeof val === 'string' && validateEndpoint(val, urlPolicy)) return val;
    rem.urls++;
    return ABSENT;
  }
  if (k === 'allowedCurrencies') {
    if (!Array.isArray(val)) return cleanConfigValue(val, rem);
    const seen = new Set();
    const out = [];
    for (const item of val) {
      const code = typeof item === 'string' ? item.replace(/\s+/g, '').toUpperCase() : '';
      if (!CURRENCIES.has(code)) { rem.currencies++; continue; }
      if (!seen.has(code)) { seen.add(code); out.push(code); }
    }
    return out;
  }
  if (k === 'signAlg') {
    if (typeof val !== 'string') { rem.policies++; return ABSENT; }
    const alg = val.replace(/\s+/g, '').toLowerCase();
    if (SIGN_ALGS.has(alg)) return alg;
    rem.policies++;
    return ABSENT;
  }
  if (k === 'erpHeaders') return cleanErpHeaders(val, rem);
  if (k === 'memoHtml' || k === 'footnoteHtml') {
    return typeof val === 'string' ? sanitizeRichHtml(val) : cleanConfigValue(val, rem);
  }
  if (k === 'reportCss') {
    return typeof val === 'string' ? cleanReportCss(val) : cleanConfigValue(val, rem);
  }
  return cleanConfigValue(val, rem);
}

/* ---------------- ledger topology ---------------- */

export function normalizeVoucherNo(v) {
  return String(v == null ? '' : v)
    .toUpperCase()
    .replace(/[\s\u200B-\u200F\u202A-\u202E\u2060-\u2064\uFEFF]+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-+|-+$/g, '');
}

export function findSimpleCycles(adjacency) {
  const getDeps = (n) => (adjacency instanceof Map ? adjacency.get(n) : adjacency[n]);
  const nodes = [...new Set([...(adjacency instanceof Map ? adjacency.keys() : Object.keys(adjacency)),
    ...(adjacency instanceof Map ? [...adjacency.values()].flat() : Object.values(adjacency).flat())])]
    .map(String).sort(cmpCode);
  const adj = new Map();
  for (const n of nodes) {
    const deps = getDeps(n);
    adj.set(n, deps ? [...new Set([...deps].map(String))].sort(cmpCode) : []);
  }
  const cycles = [];
  for (const start of nodes) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (cur) => {
      const nexts = adj.get(cur) || [];
      for (const nb of nexts) {
        if (nb === start) { cycles.push(path.slice()); continue; }
        if (nb < start || !adj.has(nb) || onPath.has(nb)) continue;
        path.push(nb);
        onPath.add(nb);
        dfs(nb);
        path.pop();
        onPath.delete(nb);
      }
    };
    dfs(start);
  }
  const seen = new Set();
  const out = [];
  for (const cycle of cycles) {
    const key = JSON.stringify(cycle);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(cycle);
  }
  out.sort(compareCycleArrays);
  return out;
}

function buildTopology(ledgers) {
  const duplicateMap = new Map();
  const entityGraphs = new Map();
  if (Array.isArray(ledgers)) {
    for (const ledger of ledgers) {
      if (!ledger || typeof ledger !== 'object') continue;
      const entity = ledger.entity == null ? '' : String(ledger.entity);
      const ledgerId = ledger.ledgerId == null ? '' : String(ledger.ledgerId);
      if (ledger.voucherNo != null) {
        const norm = normalizeVoucherNo(ledger.voucherNo);
        if (norm) {
          const key = entity + '\u0000' + norm;
          let group = duplicateMap.get(key);
          if (!group) { group = { entity, voucherNo: norm, ledgerIds: [] }; duplicateMap.set(key, group); }
          group.ledgerIds.push(ledgerId);
        }
      }
      if (ledger.approvalsFrom != null) {
        if (!entityGraphs.has(entity)) entityGraphs.set(entity, new Map());
        const graph = entityGraphs.get(entity);
        if (!graph.has(ledgerId)) graph.set(ledgerId, new Set());
        const deps = Array.isArray(ledger.approvalsFrom) ? ledger.approvalsFrom : [];
        for (const dep of deps) if (dep != null) graph.get(ledgerId).add(String(dep));
      }
    }
  }
  const duplicate_vouchers = [...duplicateMap.values()]
    .filter(g => g.ledgerIds.length > 1)
    .sort((a, b) => cmpCode(a.entity, b.entity) || cmpCode(a.voucherNo, b.voucherNo));
  const approval_cycles = [];
  for (const [entity, graph] of entityGraphs) {
    const adj = new Map([...graph].map(([id, deps]) => [id, [...deps]]));
    for (const cycle of findSimpleCycles(adj)) approval_cycles.push({ entity, cycle });
  }
  approval_cycles.sort((a, b) => cmpCode(a.entity, b.entity) || compareCycleArrays(a.cycle, b.cycle));
  return { duplicate_vouchers, approval_cycles };
}

export function cleanLedgerConfig(val) {
  const removed = { urls: 0, currencies: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanConfigValue(val, removed);
  const ledgers = val && typeof val === 'object' && Array.isArray(val.ledgers) ? val.ledgers : [];
  const { duplicate_vouchers, approval_cycles } = buildTopology(ledgers);
  return { ok: true, config, removed, duplicate_vouchers, approval_cycles };
}

/* ---------------- static portal audit ---------------- */

function toPosixRel(root, absPath) {
  return relative(root, absPath).replace(/\\/g, '/');
}

function walkAllFiles(root) {
  const out = [];
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop();
    let entries;
    try { entries = readdirSync(dir, { withFileTypes: true }); } catch { continue; }
    for (const ent of entries) {
      const full = join(dir, ent.name);
      if (ent.isDirectory()) stack.push(full);
      else if (ent.isFile()) out.push(full);
      else if (ent.isSymbolicLink()) {
        try { if (statSync(full).isFile()) out.push(full); } catch { /* ignore broken links */ }
      }
    }
  }
  return out;
}

function resolveRefInside(root, ref) {
  const norm = String(ref).replace(/\\/g, '/');
  const abs = resolve(root, norm);
  const rel = relative(root, abs).replace(/\\/g, '/');
  return { abs, rel: rel || '.', inside: rel === '' ? false : (!rel.startsWith('..') && !rel.startsWith('/')) };
}

/* ---------- SRI ---------- */

function strictBase64LengthOk(b64, byteLen) {
  const expectedLen = Math.ceil(byteLen / 3) * 4;
  if (b64.length !== expectedLen) return false;
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(b64)) return false;
  const pad = byteLen % 3 === 0 ? '' : byteLen % 3 === 1 ? '==' : '=';
  if (pad && !b64.endsWith(pad)) return false;
  if (b64.includes('=') && !/^[A-Za-z0-9+/]*={1,2}$/.test(b64)) return false;
  try {
    const decoded = Buffer.from(b64, 'base64');
    if (decoded.length !== byteLen) return false;
    if (decoded.toString('base64') !== b64) return false; // canonical standard base64 only
  } catch { return false; }
  return true;
}

function classifySri(digest, buf) {
  if (digest === undefined || digest === null || String(digest).length === 0) return 'missing';
  const d = String(digest);
  const dash = d.indexOf('-');
  if (dash <= 0 || dash === d.length - 1) return 'malformed';
  const alg = d.slice(0, dash).toLowerCase();
  const b64 = d.slice(dash + 1);
  if (!Object.prototype.hasOwnProperty.call(SRI_LENGTHS, alg)) return 'weak_algorithm';
  if (!strictBase64LengthOk(b64, SRI_LENGTHS[alg])) return 'malformed';
  let actual;
  try { actual = createHash(alg).update(buf).digest('base64'); } catch { return 'malformed'; }
  return actual === b64 ? null : 'mismatch';
}

/* ---------- SourceMap v3 VLQ ---------- */

const VLQ_B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VAL = new Map();
for (let i = 0; i < 64; i++) VLQ_VAL.set(VLQ_B64[i], i);

function decodeVlqFields(segment) {
  const fields = [];
  let acc = 0;
  let shift = 0;
  for (let i = 0; i < segment.length; i++) {
    const digit = VLQ_VAL.get(segment[i]);
    if (digit === undefined) throw new Error('bad VLQ character');
    acc += (digit & 31) << shift;
    if (digit & 32) { shift += 5; continue; }
    fields.push((acc & 1) ? -(acc >> 1) : (acc >> 1));
    acc = 0;
    shift = 0;
  }
  if (shift !== 0 || fields.length === 0) throw new Error('truncated VLQ segment');
  return fields;
}

/**
 * Parse mappings into per-generated-line arrays of resolved segments.
 * A corrupt line is isolated (skipped) without poisoning other lines.
 */
function parseMappings(mappings) {
  const rawLines = String(mappings).split(/[;\r\n]/);
  const lines = new Array(rawLines.length);
  const state = { src: 0, srcLine: 0, srcCol: 0, name: 0 };
  for (let li = 0; li < rawLines.length; li++) {
    const lineStr = rawLines[li];
    if (lineStr === '') { lines[li] = []; continue; }
    const lineState = { ...state };
    const segs = [];
    let genCol = 0;
    let lineOk = true;
    try {
      const parts = lineStr.split(',');
      for (const part of parts) {
        if (part === '') continue;
        const vals = decodeVlqFields(part);
        if (vals.length !== 1 && vals.length !== 4 && vals.length !== 5) throw new Error('bad segment arity');
        genCol += vals[0];
        const seg = { genCol, src: -1, srcLine: 0, srcCol: 0 };
        if (vals.length >= 4) {
          lineState.src += vals[1];
          lineState.srcLine += vals[2];
          lineState.srcCol += vals[3];
          seg.src = lineState.src;
          seg.srcLine = lineState.srcLine;
          seg.srcCol = lineState.srcCol;
          if (vals.length === 5) lineState.name += vals[4];
        }
        segs.push(seg);
      }
    } catch {
      lineOk = false;
    }
    if (lineOk) { Object.assign(state, lineState); lines[li] = segs; }
    else lines[li] = []; // bad line isolation
  }
  return lines;
}

function directMapResolver(mapObj) {
  const lines = parseMappings(mapObj.mappings || '');
  return (line0, col0) => {
    if (line0 < 0 || line0 >= lines.length) return null;
    const segs = lines[line0];
    let best = null;
    for (const seg of segs) {
      if (seg.genCol <= col0) best = seg;
      else break;
    }
    return best && best.src >= 0 ? { ...best, map: mapObj } : null;
  };
}

function createMapResolver(mapObj) {
  if (mapObj && Array.isArray(mapObj.sections) && mapObj.sections.length) {
    const sections = mapObj.sections
      .map(sec => ({
        line: sec?.offset?.line ?? 0,
        column: sec?.offset?.column ?? 0,
        resolve: createMapResolver(sec.map || {}),
      }))
      .sort((a, b) => cmpCode(a.line, b.line) || cmpCode(a.column, b.column));
    return (line0, col0) => {
      let chosen = null;
      for (const sec of sections) {
        if (line0 > sec.line || (line0 === sec.line && col0 >= sec.column)) chosen = sec;
        else break;
      }
      if (!chosen) return null;
      const localLine = line0 - chosen.line;
      const localCol = line0 === chosen.line ? col0 - chosen.column : col0;
      return chosen.resolve(localLine, localCol);
    };
  }
  return directMapResolver(mapObj || {});
}

function parseDataMapUrl(url) {
  const comma = url.indexOf(',');
  if (comma === -1) throw new Error('bad data url');
  const meta = url.slice(0, comma);
  const payload = url.slice(comma + 1);
  let jsonText;
  if (/;base64(?:;|$)/i.test(meta) || /base64/i.test(meta)) {
    jsonText = Buffer.from(payload, 'base64').toString('utf8');
  } else {
    jsonText = decodeURIComponent(payload);
  }
  return JSON.parse(jsonText);
}

function lastSourceMappingUrl(text) {
  const re = /sourceMappingURL=([^\s*'"]+)/g;
  let last = null;
  let m;
  while ((m = re.exec(text))) last = m[1];
  return last;
}

function buildScriptMap(text, scriptAbs, root, visited) {
  const url = lastSourceMappingUrl(text);
  if (!url) return null;
  let mapObj;
  let mapDir = dirname(scriptAbs);
  if (url.startsWith('data:')) {
    mapObj = parseDataMapUrl(url);
  } else {
    const mapAbs = resolve(mapDir, url);
    const key = mapAbs;
    if (visited.has(key) || visited.size > 64) return null; // cycle / depth protection
    visited.add(key);
    const raw = readFileSync(mapAbs, 'utf8');
    mapObj = JSON.parse(raw);
    mapDir = dirname(mapAbs);
  }
  return { mapObj, resolve: createMapResolver(mapObj), mapDir };
}

function lineColumnAt(text, index) {
  let line = 1;
  let lastNl = -1;
  for (let i = 0; i < index; i++) if (text.charCodeAt(i) === 10) { line++; lastNl = i; }
  return { line, column: index - lastNl };
}

const CREDENTIAL_RE = /ERP_KEY_[A-Z0-9]{16,}/g;

function confirmCredentialInContent(mapObj, hit, cred) {
  const sourcesContent = mapObj?.sourcesContent;
  if (!Array.isArray(sourcesContent)) return false;
  const content = sourcesContent[hit.src];
  if (typeof content !== 'string') return false;
  const lines = content.split('\n');
  const sourceLine = lines[hit.srcLine];
  if (typeof sourceLine !== 'string') return false;
  const at = sourceLine.slice(hit.srcCol);
  const m = /^ERP_KEY_[A-Z0-9]{16,}/.exec(at);
  return !!m && m[0] === cred;
}

function scanScriptCredentials(text, relPath, absPath, root) {
  const records = [];
  let mapInfo = null;
  try { mapInfo = buildScriptMap(text, absPath, root, new Set()); } catch { mapInfo = null; }
  CREDENTIAL_RE.lastIndex = 0;
  let m;
  while ((m = CREDENTIAL_RE.exec(text))) {
    const cred = m[0];
    const { line, column } = lineColumnAt(text, m.index);
    const rec = {
      file: relPath, line, column,
      source: relPath, source_line: line, source_column: column, confirmed: false,
    };
    if (mapInfo) {
      try {
        const hit = mapInfo.resolve(line - 1, column - 1);
        if (hit && hit.src >= 0) {
          const ownerMap = hit.map || mapInfo.mapObj;
          const sources = Array.isArray(ownerMap.sources) ? ownerMap.sources : [];
          if (typeof sources[hit.src] === 'string') rec.source = sources[hit.src];
          rec.source_line = hit.srcLine + 1;
          rec.source_column = hit.srcCol + 1;
          rec.confirmed = confirmCredentialInContent(ownerMap, hit, cred);
        }
      } catch { /* mapping failure keeps best-effort record */ }
    }
    records.push(rec);
  }
  return records;
}

/* ---------------- audit entry point ---------------- */

const MANIFEST_NAME = 'finance-ui-manifest.json';

export function auditFinanceUi(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, MANIFEST_NAME), 'utf8'));
  const chunks = manifest && manifest.chunks && typeof manifest.chunks === 'object' ? manifest.chunks : {};

  const allFiles = walkAllFiles(root);
  const diskRel = new Set(allFiles.map(f => toPosixRel(root, f)));

  const referenced = new Set();
  const broken_refs = [];
  const sri_issues = [];
  const credential_locations = [];
  const moduleAdj = new Map();

  const isScriptPath = p => /\.(m?js|cjs)$/i.test(p);

  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || typeof spec !== 'object') continue;
    const deps = Array.isArray(spec.deps) ? spec.deps.filter(d => d != null).map(String) : [];
    moduleAdj.set(String(id), deps);

    const refs = [];
    if (spec.entry != null) refs.push({ kind: 'entry', path: String(spec.entry) });
    if (Array.isArray(spec.assets)) {
      for (const asset of spec.assets) if (typeof asset === 'string') refs.push({ kind: 'asset', path: asset });
    }

    let entryLoc = null;
    for (const ref of refs) {
      const loc = resolveRefInside(root, ref.path);
      referenced.add(loc.rel);
      const exists = loc.inside && diskRel.has(loc.rel);
      if (!exists) {
        broken_refs.push({ chunk: id, path: ref.path });
        continue;
      }
      if (ref.kind === 'entry') entryLoc = loc;
      if (ref.kind === 'asset' && isScriptPath(ref.path)) {
        try {
          const text = readFileSync(loc.abs, 'utf8');
          credential_locations.push(...scanScriptCredentials(text, loc.rel, loc.abs, root));
        } catch { /* unreadable asset is reported via broken refs where applicable */ }
      }
    }

    if (entryLoc) {
      let buf;
      try { buf = readFileSync(entryLoc.abs); } catch { buf = null; }
      if (buf) {
        const reason = classifySri(spec.digest, buf);
        if (reason) sri_issues.push({ chunk: id, path: String(spec.entry), reason });
        if (isScriptPath(String(spec.entry))) {
          const text = buf.toString('utf8');
          credential_locations.push(...scanScriptCredentials(text, entryLoc.rel, entryLoc.abs, root));
        }
      }
    }
  }

  const orphan_assets = [...diskRel]
    .filter(rel => {
      if (rel === MANIFEST_NAME) return false;
      if (/\.map$/i.test(rel)) return false;
      return !referenced.has(rel);
    })
    .sort(cmpCode);

  const module_cycles = findSimpleCycles(moduleAdj);

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanLedgerConfig(src);
  const a = auditFinanceUi(dir);
  const elapsed = Number(process.hrtime.bigint() - t0) / 1e9;
  return {
    ok: true,
    ledgers: (c.config.ledgers || []).length,
    removed: c.removed,
    duplicate_vouchers: c.duplicate_vouchers.length,
    approval_cycles: c.approval_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: elapsed,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanLedgerConfig(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditFinanceUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node ledgerguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
