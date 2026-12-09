import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';

/* =========================================================================
 * Shared low-level helpers
 * ========================================================================= */

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const SAFE_TOK_ALGS = new Set(['eddsa', 'es256', 'rs256']);
const CTRL_RE = /[\u0000-\u001F\u007F]/;
const ZERO_WIDTH_RE = /[​-‏‪-‮⁠-⁤﻿]/;
const BACKSLASH_RE = /[\\]/;

/** Fully percent-decode a string to a fixpoint; return null on malformed escapes. */
function fullDecode(s) {
  let cur = s;
  for (let i = 0; i < 8; i++) {
    let next;
    try {
      next = decodeURIComponent(cur);
    } catch {
      return null;
    }
    if (next === cur) return cur;
    cur = next;
  }
  return cur;
}

/** Path traversal check that survives arbitrary layers of percent encoding. */
function hasTraversal(pathname) {
  const decoded = fullDecode(pathname);
  if (decoded === null) return true;
  if (CTRL_RE.test(decoded) || ZERO_WIDTH_RE.test(decoded)) return true;
  // check both the raw segments (encoded dots) and the fully decoded path
  for (const seg of pathname.split('/')) {
    if (seg === '..' || seg === '.') return true;
    if (seg.includes('%')) {
      const d = fullDecode(seg);
      if (d === null || d === '..' || d === '.') return true;
    }
  }
  for (let i = 0; i < decoded.length; i++) {
    const ch = decoded[i];
    if (ch !== '.') continue;
    const prev = i === 0 ? '/' : decoded[i - 1];
    if (prev !== '/' && prev !== '\\') continue;
    const next = decoded[i + 1];
    if (next === undefined || next === '/' || next === '\\') return true;
    if (next === '.') {
      const after = decoded[i + 2];
      if (after === undefined || after === '/' || after === '\\') return true;
    }
  }
  return false;
}

/* --------------------------- IPv4 classification ------------------------ */

function parseIpv4(host) {
  const m = IPV4_RE.exec(host);
  if (!m) return null;
  const parts = [Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4])];
  for (const p of parts) {
    if (p > 255) return null;
  }
  if (LEADING_ZERO_OCTET_RE.test(host)) return { invalid: true, parts };
  return { invalid: false, parts };
}

function isPrivateIpv4(parts) {
  const [a, b] = parts;
  if (a === 0) return true;                 // 0.0.0.0/8 "this network"
  if (a === 10) return true;                // private
  if (a === 127) return true;               // loopback
  if (a === 169 && b === 254) return true;  // link-local
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 100 && b >= 64 && b <= 127) return true; // CGNAT 100.64/10
  if (a === 192 && b === 0 && parts[2] === 0) return true; // 192.0.0.0/24
  if (a === 192 && b === 0 && parts[2] === 2) return true; // 192.0.2.0/24 TEST-NET-1
  if (a === 198 && (b === 18 || b === 19)) return true;    // benchmarking
  if (a === 198 && b === 51 && parts[2] === 100) return true; // TEST-NET-2
  if (a === 203 && b === 0 && parts[2] === 113) return true; // TEST-NET-3
  if (a >= 224) return true;                // multicast + reserved 224/4..255/4
  if (a === 240) return true;               // 240.0.0.0/4 reserved
  return false;
}

/* --------------------------- IPv6 classification ------------------------ */

function expandIpv6(host) {
  let h = host.toLowerCase();
  if (h[0] === '[' && h[h.length - 1] === ']') h = h.slice(1, -1);
  if (h === '') return null;
  if (h.includes('%')) h = h.split('%')[0]; // drop zone id
  // optional embedded dotted-quad in the final 32 bits
  let quad = null;
  const dqMatch = EMBEDDED_DOTTED_RE.exec(h);
  if (dqMatch) {
    const parts = dqMatch[2].split('.').map(Number);
    if (parts.some(p => p > 255)) return null;
    quad = [parts[0] * 256 + parts[1], parts[2] * 256 + parts[3]];
    h = h.slice(0, h.length - dqMatch[2].length) + '0:0';
  }
  const dc = h.indexOf('::');
  let groups;
  if (dc !== -1) {
    if (h.indexOf('::', dc + 1) !== -1) return null;
    const left = dc === 0 ? [] : h.slice(0, dc).split(':');
    const right = h.endsWith('::') ? [] : h.slice(dc + 2).split(':');
    const missing = 8 - left.length - right.length;
    if (missing < 0) return null;
    groups = left.concat(new Array(missing).fill('0')).concat(right);
  } else {
    groups = h.split(':');
  }
  if (groups.length !== 8) return null;
  const words = new Uint16Array(8);
  for (let i = 0; i < 8; i++) {
    const g = groups[i];
    if (!HEX_GROUP_RE.test(g)) return null;
    words[i] = parseInt(g, 16);
  }
  if (quad) {
    words[6] = quad[0];
    words[7] = quad[1];
  }
  return words;
}

function hi16(w) { return Math.floor(w / 256); }
function lo16(w) { return w % 256; }
function wordToBytes(w) { return [hi16(w), lo16(w)]; }

function ipv4MappedFromV6(words) {
  for (let i = 0; i < 5; i++) if (words[i] !== 0) return null;
  if (words[5] === 0xffff) {
    return wordToBytes(words[7]);
  }
  if (words[5] === 0 && words[6] === 0 && words[7] <= 0xff) {
    // deprecated IPv4-compatible ::a.b.c.d (last word holds a single byte)
    return [0, words[7]];
  }
  return null;
}

function isUnsafeIpv6(rawHost) {
  const words = expandIpv6(rawHost);
  if (!words) return true; // malformed literal
  const w0 = words[0];
  // :: / ::1 loopback / unspecified
  if (w0 === 0 && words[1] === 0 && words[2] === 0 && words[3] === 0 &&
      words[4] === 0 && words[5] === 0 && words[6] === 0) return true;
  // ULA fc00::/7
  if (Math.floor(w0 / 0x200) === 0x7e || Math.floor(w0 / 0x200) === 0x7f) return true;
  // link-local fe80::/10
  if (Math.floor(w0 / 0x40) === 0x3fa || Math.floor(w0 / 0x40) === 0x3fb) return true;
  // multicast ff00::/8
  if (Math.floor(w0 / 0x100) === 0xff) return true;
  // 6to4 2002::/16 — embedded v4 lives in words[1..2]
  if (w0 === 0x2002) {
    const v4 = wordToBytes(words[1]).concat(wordToBytes(words[2]));
    if (isPrivateIpv4(v4)) return true;
    return false;
  }
  // Teredo 2001::/32 — obfuscated client v4 is the final 32 bits (words[6..7])
  if (w0 === 0x2001 && words[1] === 0x0000) {
    const v4 = wordToBytes(words[6]).concat(wordToBytes(words[7]));
    if (isPrivateIpv4(v4)) return true;
    return false;
  }
  // NAT64 well-known prefix 64:ff9b::/96 (and variant 64:ff9b:1::/48)
  if (w0 === 0x0064 && words[1] === 0xff9b && words[2] === 0 &&
      (words[3] === 0 || words[3] === 1) && words[4] === 0 && words[5] === 0) {
    const v4 = wordToBytes(words[6]).concat(wordToBytes(words[7]));
    if (isPrivateIpv4(v4)) return true;
    return false;
  }
  // ::ffff:a.b.c.d (and deprecated ::a.b.c.d)
  const mapped = ipv4MappedFromV6(words);
  if (mapped) return isPrivateIpv4(mapped);
  // only global unicast 2000::/3 remains acceptable
  if (w0 < 0x2000 || w0 > 0x3fff) return true;
  // documentation ranges 2001:db8::/32
  if (w0 === 0x2001 && words[1] === 0x0db8) return true;
  return false;
}

/* --------------------------- host / URL parsing ------------------------- */

const BAD_DNS_SUFFIX_RE = /(?:^|\.)(?:localhost|local|internal|home\.arpa)$/i;

function isUnsafeHost(host) {
  if (!host || host.length > 253) return true;
  if (host[0] === '[' || host.includes(':')) return isUnsafeIpv6(host);
  // percent-encoded or non-decimal integer / hex / octal hosts
  if (host.includes('%')) return true;
  const v4 = parseIpv4(host);
  if (v4) {
    if (v4.invalid) return true;
    return isPrivateIpv4(v4.parts);
  }
  if (HEX_OR_INT_HOST_RE.test(host)) return true; // hex / integer host
  if (BAD_DNS_SUFFIX_RE.test(host)) return true;
  // any dotted numeric form (malformed octal/oversized/etc.) is unsafe
  if (DOTTED_NUMERIC_RE.test(host) || DOTTED_NUMERIC_TAIL_RE.test(host)) return true;
  if (!DNS_NAME_RE.test(host)) return true;
  if (host.includes('..') || host.endsWith('.') || host.startsWith('-') ||
      host.split('.').some(l => l.startsWith('-') || l.startsWith('.') || l.length > 63)) return true;
  return false;
}

const ABS_URL_RE = /^([a-zA-Z][a-zA-Z0-9+.-]*):\/\/([^/?#]*)([^?#]*)(?:\?([^#]*))?(?:#(.*))?$/;
const IPV4_RE = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/;
const LEADING_ZERO_OCTET_RE = /(^|\.)0\d/;
const HEX_OR_INT_HOST_RE = /^(?:0x[0-9a-f]+|\d+)$/i;
const DOTTED_NUMERIC_RE = /^\d{1,3}(?:\.\d{0,3}){0,3}\.?$/;
const DOTTED_NUMERIC_TAIL_RE = /\.\d{1,3}(?:\.\d{1,3}){1,2}$/;
const DNS_NAME_RE = /^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$/i;
const HEX_GROUP_RE = /^[0-9a-f]{1,4}$/;
const EMBEDDED_DOTTED_RE = /(^|:)(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})$/;

/** Parse an absolute http(s)/ws(s) URL without relying on WHATWG leniency. */
function parseAbsoluteUrl(s) {
  if (typeof s !== 'string') return null;
  if (CTRL_RE.test(s) || ZERO_WIDTH_RE.test(s) || BACKSLASH_RE.test(s)) return null;
  const m = ABS_URL_RE.exec(s);
  if (!m) return null;
  const scheme = m[1].toLowerCase();
  let authority = m[2];
  const pathname = m[3] || '';
  if (authority === '' || authority.includes('@')) {
    if (authority.includes('@')) return null; // embedded credentials
    return null;
  }
  let host;
  let port = null;
  if (authority[0] === '[') {
    const close = authority.indexOf(']');
    if (close === -1) return null;
    host = authority.slice(0, close + 1);
    const rest = authority.slice(close + 1);
    if (rest !== '' && rest[0] !== ':') return null;
    if (rest !== '') {
      if (!/^:\d{1,5}$/.test(rest)) return null;
      port = Number(rest.slice(1));
      if (port === 0 || port > 65535) return null;
    }
  } else {
    const ci = authority.lastIndexOf(':');
    if (ci === -1) {
      host = authority;
    } else {
      host = authority.slice(0, ci);
      const p = authority.slice(ci + 1);
      if (!/^\d{1,5}$/.test(p)) return null;
      port = Number(p);
      if (port === 0 || port > 65535) return null;
    }
  }
  if (host === '' || isUnsafeHost(host)) return null;
  if (hasTraversal(pathname)) return null;
  return { scheme, host: host.toLowerCase(), port, pathname };
}

function safePublicUrl(s, allowed) {
  const u = parseAbsoluteUrl(s);
  if (!u) return false;
  return allowed.includes(u.scheme);
}

/** Safe in-site relative path: single leading slash, no //, backslashes, etc. */
function safeRelativeUrl(s) {
  if (typeof s !== 'string' || s.length === 0) return false;
  if (s[0] !== '/' || s[1] === '/') return false;
  if (BACKSLASH_RE.test(s) || CTRL_RE.test(s) || ZERO_WIDTH_RE.test(s)) return false;
  if (s.includes('//')) return false;
  // scheme / protocol-relative smuggling inside the path
  if (/^\/[a-zA-Z][a-zA-Z0-9+.-]*:/.test(s)) return false;
  if (hasTraversal(s.split(/[?#]/)[0])) return false;
  return true;
}

function safeEndpoint(s, kind) {
  if (typeof s !== 'string') return false;
  if (kind === 'ingest') {
    return safePublicUrl(s, ['https', 'wss']);
  }
  if (safeRelativeUrl(s)) return true;
  return safePublicUrl(s, ['https']);
}

/* =========================================================================
 * HTML entity decoding + whitelist sanitizer
 * ========================================================================= */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”', laquo: '«', raquo: '»',
  times: '×', divide: '÷', minus: '−', plus: '+', sect: '§', para: '¶',
  middot: '·', bull: '•', deg: '°', micro: 'µ', pound: '£', euro: '€',
  yen: '¥', cent: '¢', dagger: '†', Dagger: '‡', shy: '', zwnj: '‌',
  zwj: '‍', lrm: '', rlm: '', sbquo: '‚', bdquo: '„', permil: '‰',
  prime: '′', Prime: '″', oline: '‾', uarr: '↑', darr: '↓', larr: '←',
  rarr: '→', harr: '↔', spades: '♠', clubs: '♣', hearts: '♥', diams: '♦',
  forall: '∀', part: '∂', exist: '∃', empty: '∅', nabla: '∇',
  alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', epsilon: 'ε', theta: 'θ',
  lambda: 'λ', mu: 'μ', pi: 'π', sigma: 'σ', phi: 'φ', omega: 'ω',
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]{1,15});?/g, (m, body) => {
    if (body[0] === '#') {
      let cp;
      if (body[1] === 'x' || body[1] === 'X') cp = parseInt(body.slice(2), 16);
      else cp = parseInt(body.slice(1), 10);
      if (!Number.isFinite(cp) || cp <= 0 || cp > 0x10FFFF) return m;
      try {
        return cp > 0xFFFF
          ? String.fromCharCode(0xD800 + ((cp - 0x10000) >> 10), 0xDC00 + ((cp - 0x10000) & 0x3FF))
          : String.fromCharCode(cp);
      } catch {
        return m;
      }
    }
    const known = NAMED_ENTITIES[body];
    return known === undefined ? m : known;
  });
}

function decodeEntitiesDeep(s) {
  let cur = String(s);
  for (let i = 0; i < 10; i++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) return cur;
    cur = next;
  }
  return cur;
}

const HTML_VOID_TAGS = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img',
  'input', 'link', 'meta', 'param', 'source', 'track', 'wbr']);
const HTML_ALLOWED_TAGS = new Set([
  'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'cite', 'code', 'col',
  'colgroup', 'dd', 'del', 'div', 'dl', 'dt', 'em', 'figcaption', 'figure',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'ins', 'kbd', 'li',
  'mark', 'ol', 'p', 'pre', 'q', 's', 'small', 'span', 'strong', 'sub',
  'sup', 'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'time', 'tr', 'u',
  'ul', 'var',
]);

function isSafeAnchorRef(v) {
  if (/^#[\w.-]+$/.test(v)) return true;
  if (safeRelativeUrl(v)) return true;
  return safePublicUrl(v, ['https']);
}

const HTML_TAG_NAME_RE = /^([a-zA-Z][a-zA-Z0-9-]*)/;
const HTML_ATTR_RE = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
const HTML_SELF_CLOSE_RE = /\/\s*$/;

function tokenizeHtml(html) {
  const tokens = [];
  let i = 0;
  const n = html.length;
  while (i < n) {
    // CDATA sections: consume the whole block including embedded markup
    if (html.startsWith('<![CDATA[', i)) {
      const end = html.indexOf(']]>', i + 9);
      if (end === -1) break; // unterminated CDATA swallows the remainder
      tokens.push({ t: 'decl' });
      i = end + 3;
      continue;
    }
    const lt = html.indexOf('<', i);
    if (lt === -1) {
      if (i < n) tokens.push({ t: 'text', v: html.slice(i) });
      break;
    }
    if (lt > i) tokens.push({ t: 'text', v: html.slice(i, lt) });
    const gt = html.indexOf('>', lt + 1);
    if (gt === -1) {
      tokens.push({ t: 'text', v: html.slice(lt) });
      break;
    }
    const raw = html.slice(lt + 1, gt);
    i = gt + 1;
    if (raw.startsWith('!--')) {
      tokens.push({ t: 'comment' });
      continue;
    }
    if (raw[0] === '!') {
      tokens.push({ t: 'decl' });
      continue;
    }
    if (raw[0] === '?') {
      tokens.push({ t: 'decl' });
      continue;
    }
    const closing = raw[0] === '/';
    const body = closing ? raw.slice(1) : raw;
    // a tag name must start immediately (no leading whitespace) per HTML grammar
    if (!body || !/^[a-zA-Z]/.test(body)) {
      tokens.push({ t: 'text', v: html.slice(lt, gt + 1) });
      continue;
    }
    const nameMatch = HTML_TAG_NAME_RE.exec(body);
    if (!nameMatch) {
      tokens.push({ t: 'text', v: html.slice(lt, gt + 1) });
      continue;
    }
    const name = nameMatch[0].toLowerCase();
    const attrStr = body.slice(nameMatch[0].length);
    const attrs = [];
    HTML_ATTR_RE.lastIndex = 0;
    let am;
    while ((am = HTML_ATTR_RE.exec(attrStr))) {
      attrs.push([am[1].toLowerCase(), am[2] ?? am[3] ?? am[4] ?? '']);
    }
    tokens.push({ t: 'tag', name, closing, attrs, selfClose: HTML_SELF_CLOSE_RE.test(attrStr) });
    // raw-text elements: their content is data until the matching close tag
    if (!closing && (name === 'script' || name === 'style' || name === 'noscript' ||
        name === 'noembed')) {
      const closeRe = new RegExp(`</${name}\\s*>`, 'i');
      const rest = html.slice(i);
      const cm = closeRe.exec(rest);
      if (cm) {
        if (cm.index > 0) tokens.push({ t: 'text', v: rest.slice(0, cm.index) });
        tokens.push({ t: 'tag', name, closing: true, attrs: [], selfClose: false });
        i += cm.index + cm[0].length;
      }
      // if no matching close exists, leave the remainder for normal tokenization
    }
  }
  return tokens;
}

function escapeText(s) {
  // Fully entity-decode to a fixpoint, then re-encode special chars. Raw
  // ampersands that are not entity references are preserved as-is, while
  // nested-encoded markup ends up as inert escaped text.
  const decoded = decodeEntitiesDeep(s);
  return decoded
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function sanitizeHtml(input) {
  // tokenize the RAW stream: entity-encoded brackets stay text and cannot
  // forge structural tags; entities are only decoded at emission time
  const tokens = tokenizeHtml(String(input));
  const out = [];
  const stack = []; // open allowed tags

  const dropTo = (tagName) => {
    while (stack.length && stack[stack.length - 1] !== tagName) stack.pop();
    if (stack.length) stack.pop();
  };

  const autoCloseTags = new Set(['li', 'td', 'th', 'tr', 'option', 'dt', 'dd',
    'thead', 'tbody', 'tfoot', 'p', 'colgroup', 'head']);
  const skipStack = []; // names of currently-suppressed subtrees

  for (const tok of tokens) {
    if (tok.t === 'comment' || tok.t === 'decl') continue;
    if (tok.t === 'text') {
      if (skipStack.length === 0) out.push(escapeText(tok.v));
      continue;
    }
    const { name, closing, attrs, selfClose } = tok;
    const allowed = HTML_ALLOWED_TAGS.has(name);

    if (closing) {
      if (skipStack.length) {
        if (skipStack[skipStack.length - 1] === name) skipStack.pop();
        continue;
      }
      if (allowed && stack.includes(name)) {
        // close any implicitly-closed items (li/td/...) left open inside
        while (stack.length && stack[stack.length - 1] !== name) {
          const t = stack.pop();
          out.push(`</${t}>`);
        }
        dropTo(name);
        out.push(`</${name}>`);
      }
      continue;
    }

    // opening tag
    if (!allowed) {
      if (!HTML_VOID_TAGS.has(name) && !selfClose) skipStack.push(name);
      continue;
    }
    if (skipStack.length) continue; // suppressed subtree content
    // implicit close of the same list/cell item type
    if (autoCloseTags.has(name) && stack[stack.length - 1] === name) {
      out.push(`</${name}>`);
      stack.pop();
    }
    const cleanAttrs = [];
    for (const [ak, avRaw] of attrs) {
      if (ak.startsWith('on') || ak === 'style' || RESERVED_KEYS.has(ak)) continue;
      if (name === 'a' && ak === 'href') {
        const v = decodeEntitiesDeep(avRaw).trim();
        if (!isSafeAnchorRef(v)) continue;
        cleanAttrs.push(`href="${v.replace(/&/g, '&amp;').replace(/"/g, '&quot;')}"`);
      } else if (name === 'img' && ak === 'src') {
        const v = decodeEntitiesDeep(avRaw).trim();
        if (!(safeRelativeUrl(v) || safePublicUrl(v, ['https']))) continue;
        cleanAttrs.push(`src="${v.replace(/&/g, '&amp;').replace(/"/g, '&quot;')}"`);
      } else if (ak === 'alt' || ak === 'title' || (name === 'a' && ak === 'target') ||
                 (name === 'a' && ak === 'rel') || (name === 'img' && ak === 'width') ||
                 (name === 'img' && ak === 'height') || ak === 'colspan' || ak === 'rowspan') {
        const v = decodeEntitiesDeep(avRaw);
        if (CTRL_RE.test(v)) continue;
        cleanAttrs.push(`${ak}="${v.replace(/&/g, '&amp;').replace(/"/g, '&quot;')}"`);
      }
    }
    if (name === 'a' && !cleanAttrs.some(a => a.startsWith('rel='))) {
      cleanAttrs.push('rel="noopener noreferrer"');
    }
    const serialized = `<${name}${cleanAttrs.length ? ' ' + cleanAttrs.join(' ') : ''}>`;
    out.push(serialized);
    if (!HTML_VOID_TAGS.has(name) && !selfClose) stack.push(name);
  }
  return out.join('');
}

/* =========================================================================
 * CSS sanitizer
 * ========================================================================= */

const CSS_ALLOWED_PROPS = new Set([
  'align-content', 'align-items', 'align-self', 'background', 'background-color',
  'border', 'border-bottom', 'border-collapse', 'border-color', 'border-left',
  'border-radius', 'border-right', 'border-style', 'border-top', 'border-width',
  'bottom', 'box-shadow', 'caption-side', 'clear', 'clip', 'color', 'content',
  'direction', 'display', 'empty-cells', 'flex', 'flex-basis', 'flex-direction',
  'flex-flow', 'flex-grow', 'flex-shrink', 'flex-wrap', 'float', 'font',
  'font-family', 'font-size', 'font-style', 'font-variant', 'font-weight',
  'gap', 'height', 'justify-content', 'left', 'letter-spacing', 'line-height',
  'list-style', 'list-style-position', 'list-style-type', 'margin',
  'margin-bottom', 'margin-left', 'margin-right', 'margin-top', 'max-height',
  'max-width', 'min-height', 'min-width', 'object-fit', 'opacity', 'order',
  'outline', 'overflow', 'overflow-wrap', 'padding', 'padding-bottom',
  'padding-left', 'padding-right', 'padding-top', 'pointer-events',
  'position', 'quotes', 'resize', 'right', 'table-layout', 'text-align',
  'text-decoration', 'text-indent', 'text-overflow', 'text-transform', 'top',
  'transform', 'transform-origin', 'transition', 'vertical-align',
  'visibility', 'white-space', 'width', 'word-break', 'word-spacing',
  'word-wrap', 'z-index',
]);
const CSS_DENY_VALUE_RE = /(?:@import|expression\s*\(|url\s*\(|image-set\s*\(|behavior\s*:|-moz-binding|javascript:|vbscript:|data:)/i;

function decodeCssEscapes(s) {
  // strip comments first so escapes hidden inside comments cannot survive
  const noComments = s.replace(/\/\*[\s\S]*?\*\//g, '');
  return noComments.replace(/\\([0-9a-fA-F]{1,6})\s?/g, (m, hex) => {
    const cp = parseInt(hex, 16);
    if (cp > 0x10FFFF) return '';
    return cp > 0xFFFF
      ? String.fromCharCode(0xD800 + ((cp - 0x10000) >> 10), 0xDC00 + ((cp - 0x10000) & 0x3FF))
      : String.fromCharCode(cp);
  }).replace(/\\(.)/g, '$1');
}

function sanitizeCss(input) {
  let css = decodeCssEscapes(String(input));
  // remove at-rules: block at-rules (with optional one-level nested braces) and statement at-rules
  css = css.replace(/@[a-zA-Z-]+[^{};]*\{(?:[^{}]*\{[^{}]*\}|[^{}])*\}/g, ' ');
  css = css.replace(/@[a-zA-Z-]+[^;{}]*;?/g, ' ');
  const kept = [];
  for (const decl of css.split(';')) {
    const d = decl.trim();
    if (!d || d.includes('{') || d.includes('}')) continue;
    const ci = d.indexOf(':');
    if (ci === -1) continue;
    const prop = d.slice(0, ci).trim().toLowerCase();
    const value = d.slice(ci + 1).trim();
    if (!CSS_ALLOWED_PROPS.has(prop)) continue;
    if (CSS_DENY_VALUE_RE.test(value)) continue;
    if (CTRL_RE.test(value) || ZERO_WIDTH_RE.test(value) || value.includes('\\')) continue;
    kept.push(`${prop}: ${value}`);
  }
  return kept.join('; ');
}


/* =========================================================================
 * Room policy cleaning
 * ========================================================================= */

const HEADER_BAD_RE = /[\r\n\0]/;

function normalizeAlias(a) {
  return String(a).trim().replace(/\s+/g, '-').replace(/-+/g, '-').toLowerCase();
}

function cleanHeaders(val, rem) {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return {};
  const lowerSeen = new Map();
  const entries = Object.entries(val);
  const dup = new Set();
  for (const [k] of entries) {
    const lk = k.toLowerCase();
    if (lowerSeen.has(lk)) dup.add(lk);
    else lowerSeen.set(lk, k);
  }
  const out = {};
  for (const [k, v] of entries) {
    if (RESERVED_KEYS.has(k)) {
      rem.keys++;
      continue;
    }
    if (dup.has(k.toLowerCase())) {
      rem.headers++;
      continue;
    }
    if (typeof k !== 'string' || HEADER_BAD_RE.test(k) ||
        typeof v !== 'string' || HEADER_BAD_RE.test(v)) {
      rem.headers++;
      continue;
    }
    out[k] = v;
  }
  return out;
}

function cleanOrigins(arr, rem) {
  const kept = [];
  const seen = new Set();
  if (!Array.isArray(arr)) return kept;
  for (const o of arr) {
    if (typeof o !== 'string') {
      rem.origins++;
      continue;
    }
    if (o.includes('*') || o.includes('@') || HEADER_BAD_RE.test(o) ||
        CTRL_RE.test(o) || ZERO_WIDTH_RE.test(o) || o.includes('\\')) {
      rem.origins++;
      continue;
    }
    const m = /^(https):\/\/([^/?#]+)$/i.exec(o);
    if (!m) {
      rem.origins++;
      continue;
    }
    let host = m[2];
    let port = '';
    if (host[0] === '[') {
      const close = host.indexOf(']');
      if (close === -1) { rem.origins++; continue; }
      const v6host = host.slice(0, close + 1).toLowerCase();
      const tail = host.slice(close + 1);
      if (tail !== '' && !/^:\d{1,5}$/.test(tail)) { rem.origins++; continue; }
      if (tail) {
        const p = Number(tail.slice(1));
        if (p === 0 || p > 65535) { rem.origins++; continue; }
        port = p === 443 ? '' : `:${p}`;
      }
      host = v6host;
      if (isUnsafeHost(host)) { rem.origins++; continue; }
    } else {
      const ci = host.lastIndexOf(':');
      if (ci !== -1) {
        const pstr = host.slice(ci + 1);
        if (!/^\d{1,5}$/.test(pstr)) { rem.origins++; continue; }
        const p = Number(pstr);
        if (p === 0 || p > 65535) { rem.origins++; continue; }
        port = p === 443 ? '' : `:${p}`;
        host = host.slice(0, ci).toLowerCase();
      } else {
        host = host.toLowerCase();
      }
      if (isUnsafeHost(host)) { rem.origins++; continue; }
    }
    const normalized = `https://${host}${port}`;
    if (seen.has(normalized)) continue; // order-preserving dedupe
    seen.add(normalized);
    kept.push(normalized);
  }
  return kept;
}

function collectTopology(room, aliasMap, relayGraph) {
  const region = typeof room.region === 'string' ? room.region : '';
  const roomId = room.id ?? room.name ?? room.roomId ?? '';
  const streams = room.streams;
  if (Array.isArray(streams)) {
    for (const st of streams) {
      if (st && typeof st === 'object' && typeof st.streamKeyAlias === 'string') {
        const alias = normalizeAlias(st.streamKeyAlias);
        if (!alias) continue;
        const key = `${region}\u0000${alias}`;
        if (!aliasMap.has(key)) aliasMap.set(key, { region, alias, rooms: [] });
        const rec = aliasMap.get(key);
        if (!rec.rooms.includes(roomId)) rec.rooms.push(roomId);
      }
    }
  }
  const relays = room.relays;
  if (Array.isArray(relays)) {
    if (!relayGraph.has(region)) relayGraph.set(region, new Map());
    const g = relayGraph.get(region);
    for (const r of relays) {
      if (Array.isArray(r) && r.length >= 2) {
        for (let i = 0; i < r.length - 1; i++) addRelayEdge(g, r[i], r[i + 1]);
      } else if (r && typeof r === 'object') {
        const from = r.from ?? r.source ?? r.src;
        const to = r.to ?? r.target ?? r.dst;
        if (from !== undefined && to !== undefined) addRelayEdge(g, from, to);
      }
    }
  }
}

function addRelayEdge(g, from, to) {
  const a = String(from);
  const b = String(to);
  if (!a || !b) return;
  if (!g.has(a)) g.set(a, new Set());
  g.get(a).add(b);
  if (!g.has(b)) g.set(b, new Set());
}

const MAX_ENUMERATED_CYCLES = 4096;

function findCycles(graph) {
  const cycles = new Set();
  const result = [];
  const nodes = Array.from(graph.keys()).sort();
  const nodeSet = new Set(nodes);
  const onStack = new Set();
  const stack = [];
  let aborted = false;

  const dfs = (u, start) => {
    if (aborted) return;
    stack.push(u);
    onStack.add(u);
    const neighbors = graph.get(u);
    if (neighbors) {
      for (const v of Array.from(neighbors).sort()) {
        if (aborted) break;
        if (v === start && stack.length >= 1) {
          const cyc = stack.slice();
          // rotate so the lexicographically smallest node leads
          let minIdx = 0;
          for (let i = 1; i < cyc.length; i++) {
            if (cyc[i] < cyc[minIdx]) minIdx = i;
          }
          const rotated = cyc.slice(minIdx).concat(cyc.slice(0, minIdx));
          const key = rotated.join('>');
          if (!cycles.has(key)) {
            cycles.add(key);
            result.push(rotated.concat(rotated[0]));
            if (result.length >= MAX_ENUMERATED_CYCLES) aborted = true;
          }
        } else if (!onStack.has(v) && v >= start && nodeSet.has(v)) {
          dfs(v, start);
        }
      }
    }
    stack.pop();
    onStack.delete(u);
  };

  for (const start of nodes) {
    if (aborted) break;
    dfs(start, start);
  }
  result.sort((a, b) => {
    const la = a.length;
    const lb = b.length;
    const n = Math.min(la, lb);
    for (let i = 0; i < n; i++) {
      if (a[i] < b[i]) return -1;
      if (a[i] > b[i]) return 1;
    }
    return la - lb;
  });
  return result;
}

function cleanNode(v, rem) {
  if (Array.isArray(v)) {
    const out = [];
    for (const item of v) out.push(cleanNode(item, rem));
    return out;
  }
  if (!v || typeof v !== 'object') return v;

  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (RESERVED_KEYS.has(k)) {
      rem.keys++;
      continue;
    }
    if (k === 'ingestUrl') {
      if (safeEndpoint(val, 'ingest')) out[k] = val;
      else rem.addresses++;
    } else if (k === 'playbackUrl' || k === 'webhookUrl') {
      if (safeEndpoint(val, 'other')) out[k] = val;
      else rem.addresses++;
    } else if (k === 'corsOrigins') {
      out[k] = cleanOrigins(val, rem);
    } else if (k === 'tokenAlg') {
      if (typeof val === 'string' && SAFE_TOK_ALGS.has(val.trim().toLowerCase())) {
        out[k] = val.trim().toLowerCase();
      } else {
        rem.policies++;
      }
    } else if (k === 'signalHeaders') {
      out[k] = cleanHeaders(val, rem);
    } else if ((k === 'noticeHtml' || k === 'giftBannerHtml')) {
      if (typeof val === 'string') out[k] = sanitizeHtml(val);
      else out[k] = sanitizeHtml('');
    } else if (k === 'overlayCss') {
      if (typeof val === 'string') out[k] = sanitizeCss(val);
      else out[k] = '';
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

export function cleanRooms(val) {
  const removed = { addresses: 0, headers: 0, keys: 0, origins: 0, policies: 0 };
  const aliasMap = new Map();
  const relayGraph = new Map();

  const walkTopology = (node) => {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      for (const x of node) walkTopology(x);
      return;
    }
    if (typeof node.region === 'string' && (Array.isArray(node.streams) || Array.isArray(node.relays))) {
      collectTopology(node, aliasMap, relayGraph);
    }
    for (const [k, v] of Object.entries(node)) {
      if (RESERVED_KEYS.has(k)) continue;
      if (v && typeof v === 'object') walkTopology(v);
    }
  };
  walkTopology(val);

  const config = cleanNode(val, removed);

  const duplicate_aliases = Array.from(aliasMap.values())
    .filter(r => r.rooms.length > 1)
    .map(r => ({ region: r.region, alias: r.alias, rooms: r.rooms.slice().sort() }))
    .sort((a, b) => (a.region === b.region
      ? (a.alias === b.alias ? String(a.rooms).localeCompare(String(b.rooms)) : a.alias < b.alias ? -1 : a.alias > b.alias ? 1 : 0)
      : a.region < b.region ? -1 : 1));

  const relay_cycles = [];
  for (const region of Array.from(relayGraph.keys()).sort()) {
    for (const cycle of findCycles(relayGraph.get(region))) {
      relay_cycles.push({ region, cycle });
    }
  }

  return { ok: true, config, removed, duplicate_aliases, relay_cycles };
}
/* =========================================================================
 * SDK release audit
 * ========================================================================= */

function walkDir(root) {
  const out = [];
  const stack = ['.'];
  while (stack.length) {
    const rel = stack.pop();
    const abs = rel === '.' ? root : join(root, rel);
    let entries;
    try {
      entries = readdirSync(abs, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      if (ent.name.startsWith('.')) continue;
      const childRel = rel === '.' ? ent.name : `${rel}/${ent.name}`;
      if (ent.isDirectory()) {
        stack.push(childRel);
      } else if (ent.isFile()) {
        out.push(childRel);
      }
    }
  }
  return out.sort();
}

function isInside(root, targetRel) {
  if (typeof targetRel !== 'string' || targetRel.length === 0) return false;
  if (targetRel.includes('\0') || targetRel.startsWith('/') || /^[a-zA-Z]:/.test(targetRel)) return false;
  if (targetRel.startsWith('//')) return false;
  const abs = resolve(root, targetRel);
  const r = resolve(root);
  if (abs === r) return false;
  const relCheck = abs.slice(r.length);
  return relCheck.startsWith(sep) && !relCheck.split(sep).includes('..');
}

const SRI_ALGS = new Set(['sha256', 'sha384', 'sha512']);
const SRI_B64_RE = /^[A-Za-z0-9+/]+={0,2}$/;

function classifyIntegrity(integrity, buf) {
  if (!integrity || typeof integrity !== 'string') return 'missing';
  const parts = integrity.trim().split(/\s+/);
  if (!parts.length) return 'malformed';
  let sawWeak = false;
  let sawMalformed = false;
  for (const part of parts) {
    const dash = part.indexOf('-');
    if (dash <= 0) { sawMalformed = true; continue; }
    const alg = part.slice(0, dash).toLowerCase();
    const b64 = part.slice(dash + 1);
    if (!SRI_ALGS.has(alg)) { sawWeak = true; continue; }
    if (!SRI_B64_RE.test(b64) || (b64.length % 4 !== 0)) { sawMalformed = true; continue; }
    let expected;
    try {
      expected = Buffer.from(b64, 'base64');
    } catch {
      sawMalformed = true;
      continue;
    }
    const actual = createHash(alg).update(buf).digest();
    if (expected.length !== actual.length || !expected.equals(actual)) return 'mismatch';
  }
  if (sawMalformed) return 'malformed';
  if (sawWeak) return 'weak_algorithm';
  return null;
}

/* --------------------------- SourceMap v3 ------------------------------- */

const B64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_INDEX = (() => {
  const m = new Int8Array(256).fill(-1);
  for (let i = 0; i < B64_CHARS.length; i++) m[B64_CHARS.charCodeAt(i)] = i;
  return m;
})();

function decodeVlqSegment(seg) {
  const values = [];
  let cur = 0;
  let shift = 0;
  for (let i = 0; i < seg.length; i++) {
    const digit = B64_INDEX[seg.charCodeAt(i) & 0xff];
    if (digit === -1) return null;
    const cont = digit & 32;
    cur |= (digit & 31) << shift;
    if (cont) {
      shift += 5;
      if (shift > 30) return null;
    } else {
      const neg = cur & 1;
      const val = cur >> 1;
      values.push(neg ? -val : val);
      cur = 0;
      shift = 0;
    }
  }
  if (shift !== 0) return null;
  return values;
}

/** Decode mappings into per-line segment arrays; tolerate isolated bad lines. */
function decodeMappings(mappings) {
  const lines = String(mappings).split(';');
  const result = [];
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  for (const line of lines) {
    const segs = [];
    if (line.length) {
      let genCol = 0;
      for (const segStr of line.split(',')) {
        if (!segStr) continue;
        const v = decodeVlqSegment(segStr);
        if (v === null || v.length < 1) continue;
        genCol += v[0];
        const seg = { genCol };
        if (v.length >= 4) {
          srcIdx += v[1];
          srcLine += v[2];
          srcCol += v[3];
          seg.srcIdx = srcIdx;
          seg.srcLine = srcLine;
          seg.srcCol = srcCol;
          if (v.length >= 5) {
            nameIdx += v[4];
            seg.nameIdx = nameIdx;
          }
        }
        segs.push(seg);
      }
    }
    result.push(segs);
  }
  return result;
}

function locateInDecoded(decoded, line, col, offsetLine, offsetCol) {
  const targetLine = line - offsetLine;
  if (targetLine < 0 || targetLine >= decoded.length) return null;
  const segs = decoded[targetLine];
  let best = null;
  for (const seg of segs) {
    const segCol = seg.genCol + (seg.genCol === 0 ? offsetCol : 0);
    if (segCol <= col && (!best || seg.genCol >= best.genCol)) best = seg;
  }
  if (!best || best.srcIdx === undefined) return null;
  return {
    srcIdx: best.srcIdx,
    srcLine: best.srcLine + offsetLine,
    srcCol: best.srcCol + (best.genCol === 0 ? offsetCol : 0),
  };
}

function locateInMap(map, line, col, depth, seen) {
  if (!map || typeof map !== 'object') return null;
  if (depth > 16) return null;
  if (map.version === 3 && Array.isArray(map.sections)) {
    let chosen = null;
    for (const sec of map.sections) {
      const off = sec.offset || {};
      const ol = off.line ?? 0;
      const oc = off.column ?? 0;
      if (ol < line || (ol === line && oc <= col)) {
        if (!chosen || ol > chosen.ol || (ol === chosen.ol && oc > chosen.oc)) {
          chosen = { sec, ol, oc };
        }
      }
    }
    if (!chosen || !chosen.sec.map) return null;
    const key = `s:${chosen.ol}:${chosen.oc}`;
    if (seen.has(key)) return null;
    seen.add(key);
    // translate the generated position into the section's relative coordinates
    const relLine = line - chosen.ol;
    const relCol = line === chosen.ol ? col - chosen.oc : col;
    return locateInMap(chosen.sec.map, relLine, relCol, depth + 1, seen);
  }
  if (map.version !== 3 || !Array.isArray(map.sources) || typeof map.mappings !== 'string') return null;
  const key = `m:${map.sources.length}:${map.mappings.length}`;
  if (seen.has(key)) return null;
  seen.add(key);
  const decoded = decodeMappings(map.mappings);
  const hit = locateInDecoded(decoded, line, col, 0, 0);
  if (!hit) return null;
  return {
    source: map.sources[hit.srcIdx] ?? null,
    source_line: hit.srcLine + 1,
    source_column: hit.srcCol + 1,
    sourcesContent: Array.isArray(map.sourcesContent) ? map.sourcesContent[hit.srcIdx] : undefined,
  };
}

const SOURCE_MAP_URL_RE = /\/\/[#@]\s*sourceMappingURL=([^\s*]+)\s*$/gm;
const liveKeyPattern = 'LIVE_KEY_[A-Z0-9]{16,}';
function liveKeyRegex() { return new RegExp(liveKeyPattern, 'g'); }

function extractLastMappingUrl(code) {
  let last = null;
  let m;
  SOURCE_MAP_URL_RE.lastIndex = 0;
  while ((m = SOURCE_MAP_URL_RE.exec(code))) last = m[1].trim();
  return last;
}

function loadSourceMap(scriptRel, root, ref, cache) {
  if (!ref) return null;
  if (cache.has(ref)) return cache.get(ref);
  let map = null;
  const dataMatch = /^data:application\/json(;[^,]*)?,(.*)$/is.exec(ref);
  if (dataMatch) {
    const params = dataMatch[1] || '';
    const payload = dataMatch[2];
    let text = null;
    if (/;base64/i.test(params)) {
      text = Buffer.from(payload, 'base64').toString('utf8');
    } else {
      text = decodeURIComponent(payload);
    }
    try {
      map = JSON.parse(text);
    } catch {
      map = null;
    }
  } else {
    const cleanRef = ref.split(/[?#]/)[0];
    const base = dirname(scriptRel);
    const rel = base === '.' ? cleanRef : `${base}/${cleanRef}`;
    if (isInside(root, rel)) {
      try {
        map = JSON.parse(readFileSync(join(root, rel), 'utf8'));
      } catch {
        map = null;
      }
    }
  }
  cache.set(ref, map);
  return map;
}

function findCredentials(fileRel, code, root, mapCache) {
  const out = [];
  const lines = code.split('\n');
  const mapRef = extractLastMappingUrl(code);
  const map = loadSourceMap(fileRel, root, mapRef, mapCache);
  const keyRe = liveKeyRegex();
  const confirmRe = liveKeyRegex();
  for (let li = 0; li < lines.length; li++) {
    const line = lines[li];
    keyRe.lastIndex = 0;
    let m;
    while ((m = keyRe.exec(line))) {
      const col = m.index;
      const entry = {
        file: fileRel,
        line: li + 1,
        column: col + 1,
        source: null,
        source_line: null,
        source_column: null,
        confirmed: false,
      };
      if (map) {
        const hit = locateInMap(map, li, col, 0, new Set());
        if (hit) {
          entry.source = hit.source;
          entry.source_line = hit.source_line;
          entry.source_column = hit.source_column;
          if (typeof hit.sourcesContent === 'string' && hit.source_line >= 1) {
            const srcLines = hit.sourcesContent.split('\n');
            const srcLineText = srcLines[hit.source_line - 1] || '';
            confirmRe.lastIndex = 0;
            entry.confirmed = confirmRe.test(srcLineText) || srcLineText.includes(m[0]);
          }
        }
      }
      out.push(entry);
    }
  }
  return out;
}

function findModuleCycles(edges) {
  const nodes = new Set(edges.keys());
  for (const outs of edges.values()) for (const t of outs) nodes.add(t);
  const graph = new Map();
  for (const n of nodes) graph.set(n, new Set(edges.get(n) || []));
  const seen = new Set();
  const result = [];
  const stack = [];
  const onStack = new Set();
  const sorted = Array.from(nodes).sort();
  let aborted = false;

  const dfs = (u, start) => {
    if (aborted) return;
    stack.push(u);
    onStack.add(u);
    for (const v of Array.from(graph.get(u) || []).sort()) {
      if (aborted) break;
      if (v === start) {
        const cyc = stack.slice();
        let minIdx = 0;
        for (let i = 1; i < cyc.length; i++) if (cyc[i] < cyc[minIdx]) minIdx = i;
        const rotated = cyc.slice(minIdx).concat(cyc.slice(0, minIdx));
        const key = rotated.join('>');
        if (!seen.has(key)) {
          seen.add(key);
          result.push(rotated.concat(rotated[0]));
          if (result.length >= MAX_ENUMERATED_CYCLES) aborted = true;
        }
      } else if (!onStack.has(v) && v >= start && nodes.has(v)) {
        dfs(v, start);
      }
    }
    stack.pop();
    onStack.delete(u);
  };
  for (const s of sorted) {
    if (aborted) break;
    dfs(s, s);
  }
  result.sort((a, b) => {
    const n = Math.min(a.length, b.length);
    for (let i = 0; i < n; i++) {
      if (a[i] < b[i]) return -1;
      if (a[i] > b[i]) return 1;
    }
    return a.length - b.length;
  });
  return result;
}

export function auditSdk(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'live-sdk-manifest.json'), 'utf8'));
  const allFiles = walkDir(root);
  const fileSet = new Set(allFiles);
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set();
  const importEdges = new Map();
  const chunkFiles = new Set();
  const mapCache = new Map();
  const credential_locations = [];

  const chunks = manifest.chunks && typeof manifest.chunks === 'object' ? manifest.chunks : {};
  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || typeof spec !== 'object' || typeof spec.file !== 'string') continue;
    const f = spec.file;
    const exists = isInside(root, f) && fileSet.has(f);
    if (!exists) {
      broken_refs.push({ chunk: id, path: f });
    } else {
      referenced.add(f);
      chunkFiles.add(f);
    }
    if (Array.isArray(spec.assets)) {
      for (const asset of spec.assets) {
        if (typeof asset !== 'string' || !isInside(root, asset) || !fileSet.has(asset)) {
          broken_refs.push({ chunk: id, path: typeof asset === 'string' ? asset : String(asset) });
        } else {
          referenced.add(asset);
        }
      }
    }
    importEdges.set(id, Array.isArray(spec.imports) ? spec.imports.filter(x => typeof x === 'string') : []);
    if (exists) {
      const buf = readFileSync(join(root, f));
      const reason = classifyIntegrity(spec.integrity, buf);
      if (reason) sri_issues.push({ chunk: id, path: f, reason });
    }
  }

  const module_cycles = findModuleCycles(importEdges);

  for (const f of Array.from(chunkFiles).sort()) {
    let code;
    try {
      code = readFileSync(join(root, f), 'utf8');
    } catch {
      continue;
    }
    const hits = findCredentials(f, code, root, mapCache);
    for (const h of hits) credential_locations.push(h);
  }

  const orphan_assets = allFiles
    .filter(f => f !== 'live-sdk-manifest.json' && !f.endsWith('.map') && !referenced.has(f))
    .sort();

  const byChunkPath = (a, b) => (a.chunk === b.chunk
    ? (a.path < b.path ? -1 : a.path > b.path ? 1 : 0)
    : a.chunk < b.chunk ? -1 : 1);
  broken_refs.sort(byChunkPath);
  sri_issues.sort(byChunkPath);
  credential_locations.sort((a, b) => (a.file === b.file
    ? (a.line - b.line || a.column - b.column)
    : a.file < b.file ? -1 : 1));

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanRooms(src);
  const a = auditSdk(dir);
  return {
    ok: true, rooms: (c.config.rooms || []).length, removed: c.removed,
    duplicate_aliases: c.duplicate_aliases.length, relay_cycles: c.relay_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanRooms(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditSdk(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node liveguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
