import { createHash, timingSafeEqual } from 'node:crypto';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const ALLOWED_SCOPES = new Set(['IDENTITY', 'LICENSE', 'TAX', 'NOTARY', 'EDUCATION']);
const ALLOWED_SEAL_ALGS = new Set(['sm2-sm3', 'ecdsa-p256', 'ed25519']);
const PROTOTYPE_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const STRONG_SRI_ALGS = new Set(['sha256', 'sha384', 'sha512']);
const SRI_LENGTHS = { sha256: 32, sha384: 48, sha512: 64 };

const ENDPOINT_FORBIDDEN_RE = /[\s\p{Cc}\p{Cf}]/u;
const ENDPOINT_DECODED_FORBIDDEN_RE = /[\x00-\x1f\x7f-\x9f\p{Cf}]/u;
const HEADER_NAME_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const HEADER_VALUE_FORBIDDEN_RE = /[\p{Cc}\p{Cf}]/u;
const LOCAL_HOST_SUFFIXES = [
  'localhost', 'localhost.localdomain', 'localdomain', 'local', 'internal', 'intranet',
  'private', 'corp', 'corporate', 'office', 'lan', 'home', 'home.arpa', 'test', 'testing',
  'invalid', 'example.local', 'ip6-localhost', 'ip6-loopback', 'broadcasthost',
];

function compareCodePoints(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function compareStringArrays(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i += 1) {
    const c = compareCodePoints(String(a[i]), String(b[i]));
    if (c !== 0) return c;
  }
  return a.length - b.length;
}

/* ------------------------------------------------------------------ */
/* Policy sanitization                                                 */
/* ------------------------------------------------------------------ */

function sanitizeScopes(value, removed) {
  if (!Array.isArray(value)) {
    removed.scopes += 1;
    return [];
  }
  const seen = new Set();
  const result = [];
  for (const item of value) {
    const normalized = typeof item === 'string' ? item.trim().toUpperCase() : '';
    if (ALLOWED_SCOPES.has(normalized)) {
      if (!seen.has(normalized)) {
        seen.add(normalized);
        result.push(normalized);
      }
    } else {
      removed.scopes += 1;
    }
  }
  return result;
}

function sanitizeGatewayHeaders(value, removed) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return sanitizeValue(value, removed);
  }

  const entries = [];
  const counts = new Map();
  const output = {};

  for (const [rawName, headerValue] of Object.entries(value)) {
    if (PROTOTYPE_KEYS.has(rawName)) {
      removed.keys += 1;
      continue;
    }
    const name = rawName.toLowerCase();
    if (!HEADER_NAME_RE.test(rawName) ||
        typeof headerValue !== 'string' ||
        HEADER_VALUE_FORBIDDEN_RE.test(headerValue)) {
      removed.headers += 1;
      continue;
    }
    counts.set(name, (counts.get(name) || 0) + 1);
    entries.push({ rawName, name, headerValue });
  }

  for (const entry of entries) {
    if (counts.get(entry.name) > 1) {
      removed.headers += 1;
    } else {
      output[entry.rawName] = entry.headerValue;
    }
  }
  return output;
}

/* Percent decoding is used only for security inspection.  Repeated decoding */
/* exposes nested encodings such as %252e%252e%252f.                        */
function deepDecodePercent(input) {
  let current = input;
  for (let round = 0; round < 16; round += 1) {
    const next = current.replace(/%([0-9a-fA-F]{2})/g, (_match, hex) =>
      String.fromCharCode(parseInt(hex, 16)));
    if (next === current) return { ok: true, value: current };
    current = next;
  }
  return { ok: false, value: current };
}

function pathContainsTraversal(pathOnly) {
  const decoded = deepDecodePercent(pathOnly);
  if (!decoded.ok || ENDPOINT_DECODED_FORBIDDEN_RE.test(decoded.value)) return true;
  if (decoded.value.includes('\\')) return true;
  const segments = decoded.value.split('/');
  return segments.some(segment => segment === '.' || segment === '..');
}

function parseStrictIPv4(host) {
  const parts = host.split('.');
  if (parts.length !== 4) return null;
  let value = 0;
  for (const part of parts) {
    if (!/^(0|[1-9][0-9]*)$/.test(part)) return null;
    const octet = Number(part);
    if (octet > 255) return null;
    value = ((value << 8) | octet) >>> 0;
  }
  return value;
}

function isPublicIPv4(value) {
  const matches = (mask, base) => ((value & mask) >>> 0) === base;
  return !(
    value <= 0x00ffffff ||                                  // 0.0.0.0/8
    matches(0xff000000, 0x0a000000) ||                      // 10/8
    matches(0xffc00000, 0x64400000) ||                      // 100.64/10 CGNAT
    matches(0xff000000, 0x7f000000) ||                      // 127/8 loopback
    matches(0xffff0000, 0xa9fe0000) ||                      // 169.254/16 link-local
    matches(0xfff00000, 0xac100000) ||                      // 172.16/12
    matches(0xffffff00, 0xc0000000) ||                      // 192.0.0/24
    matches(0xffffff00, 0xc0000200) ||                      // 192.0.2/24
    matches(0xffff0000, 0xc0a80000) ||                      // 192.168/16
    matches(0xfffe0000, 0xc6120000) ||                      // 198.18/15 benchmark
    matches(0xffffff00, 0xc6336400) ||                      // 198.51.100/24
    matches(0xffffff00, 0xcb007100) ||                      // 203.0.113/24
    matches(0xffffff00, 0xc0586300) ||                      // 192.88.99/24 relay
    matches(0xf0000000, 0xe0000000) ||                      // 224/4 multicast
    matches(0xf0000000, 0xf0000000)                         // 240/4 reserved
  );
}

function parseIPv6Groups(input) {
  let text = String(input).toLowerCase();
  const lastColon = text.lastIndexOf(':');
  const tail = lastColon >= 0 ? text.slice(lastColon + 1) : '';
  if (tail.includes('.')) {
    const ipv4 = parseStrictIPv4(tail);
    if (ipv4 === null) return null;
    const high = (ipv4 >>> 16) & 0xffff;
    const low = ipv4 & 0xffff;
    text = `${text.slice(0, lastColon + 1)}${high.toString(16)}:${low.toString(16)}`;
  }

  let groups;
  const doubleColon = text.indexOf('::');
  if (doubleColon !== -1) {
    if (text.indexOf('::', doubleColon + 1) !== -1) return null;
    const left = text.slice(0, doubleColon).split(':').filter(Boolean);
    const right = text.slice(doubleColon + 2).split(':').filter(Boolean);
    const missing = 8 - left.length - right.length;
    if (missing < 0) return null;
    groups = [...left, ...Array.from({ length: missing }, () => '0'), ...right];
  } else {
    groups = text.split(':');
  }
  if (groups.length !== 8) return null;

  const result = [];
  for (const group of groups) {
    if (!/^[0-9a-f]{1,4}$/.test(group)) return null;
    result.push(parseInt(group, 16));
  }
  return result;
}

function isPublicIPv6(groups) {
  // ::/96, including ::, ::1 and IPv4-compatible addresses.
  if (groups.slice(0, 5).every(group => group === 0)) return false;
  if ((groups[0] & 0xffc0) === 0xfe80) return false;      // fe80::/10 link-local
  if ((groups[0] & 0xfe00) === 0xfc00) return false;      // fc00::/7 ULA
  if ((groups[0] & 0xff00) === 0xff00) return false;      // ff00::/8 multicast
  if (groups[0] === 0x2002) return false;                  // 2002::/16 6to4
  if (groups[0] === 0x2001 && groups[1] === 0x0000) return false; // Teredo
  if (groups[0] === 0x2001 && groups[1] === 0x0002) return false; // benchmark
  if (groups[0] === 0x2001 && groups[1] === 0x0db8) return false; // documentation
  if (groups[0] === 0x2001 && (groups[1] & 0xfff0) === 0x0010) return false; // ORCHID
  if (groups[0] === 0x0064 && groups[1] === 0xff9b) return false; // NAT64 well-known /32
  if ((groups[0] & 0xe000) !== 0x2000) return false;       // only 2000::/3 global unicast
  return true;
}

function isObfuscatedNumericHost(host) {
  if (/^\d+$/.test(host)) return true;
  if (/^0x[0-9a-f]+$/i.test(host)) return true;
  if (/^0[0-9]+$/.test(host)) return true;
  if (/^\d+(?:\.\d+)+$/.test(host) && parseStrictIPv4(host) === null) return true;
  return false;
}

function isPublicHost(hostName) {
  if (!hostName || typeof hostName !== 'string') return false;
  let host = hostName.toLowerCase();
  if (host.startsWith('[') && host.endsWith(']')) host = host.slice(1, -1);
  if (host.includes('%')) {
    if (!/^[0-9a-f:%.]+$/i.test(host)) return false;
    host = host.split('%')[0];
  }
  if (!host) return false;
  if (host.includes('%')) return false;
  if (host.endsWith('.')) host = host.slice(0, -1);
  if (!host) return false;

  if (/^\d+(?:\.\d+)*$/.test(host)) {
    const ipv4 = parseStrictIPv4(host);
    return ipv4 !== null && isPublicIPv4(ipv4);
  }
  const ipv6 = parseIPv6Groups(host);
  if (ipv6) return isPublicIPv6(ipv6);
  if (isObfuscatedNumericHost(host)) return false;

  for (const suffix of LOCAL_HOST_SUFFIXES) {
    if (host === suffix || host.endsWith(`.${suffix}`)) return false;
  }
  // Conservative domain syntax check; DNS resolution is intentionally not performed.
  return /^[\p{L}\p{N}](?:[\p{L}\p{N}_-]{0,61}[\p{L}\p{N}])?(?:\.[\p{L}\p{N}](?:[\p{L}\p{N}_-]{0,61}[\p{L}\p{N}])?)*\.?$/u.test(host);
}

function validateEndpoint(kind, value) {
  if (typeof value !== 'string' || value.length === 0 || value.length > 16384) return { ok: false };
  if (ENDPOINT_FORBIDDEN_RE.test(value) || value.includes('\\')) return { ok: false };

  const schemeMatch = /^([A-Za-z][A-Za-z0-9+.-]*):/.exec(value);
  if (schemeMatch) {
    const scheme = schemeMatch[1].toLowerCase();
    if (scheme !== 'https') return { ok: false };
    const afterScheme = value.slice(schemeMatch[0].length);
    if (!afterScheme.startsWith('//')) return { ok: false };

    const authorityAndTail = afterScheme.slice(2);
    const boundary = /^([^/?#]*)([/?#][\s\S]*)$/.exec(authorityAndTail);
    const authority = boundary ? boundary[1] : authorityAndTail;
    const tail = boundary ? boundary[2] : '';
    if (!authority) return { ok: false };

    let hostPort = authority;
    const userInfoAt = authority.lastIndexOf('@');
    if (userInfoAt !== -1) return { ok: false }; // any userinfo/credentials

    if (hostPort.startsWith('[')) {
      const close = hostPort.indexOf(']');
      if (close < 0) return { ok: false };
      const host = hostPort.slice(1, close);
      const portPart = hostPort.slice(close + 1);
      if (portPart && !/^:\d{1,5}$/.test(portPart)) return { ok: false };
      if (portPart) {
        const port = Number(portPart.slice(1));
        if (port > 65535) return { ok: false };
      }
      if (!isPublicHost(host)) return { ok: false };
    } else {
      const colon = hostPort.indexOf(':');
      if (colon !== -1) {
        const host = hostPort.slice(0, colon);
        const port = hostPort.slice(colon + 1);
        if (!/^\d{1,5}$/.test(port) || Number(port) > 65535) return { ok: false };
        if (!isPublicHost(host)) return { ok: false };
      } else if (!isPublicHost(hostPort)) {
        return { ok: false };
      }
    }

    const pathOnly = tail.split(/[?#]/, 1)[0];
    if (pathOnly.includes('//') || pathContainsTraversal(pathOnly)) return { ok: false };
    return { ok: true, value };
  }

  // Root-relative and bare same-site relative paths are allowed only for the
  // verification page and revocation list.  OCSP must be an absolute HTTPS URL.
  if (kind === 'ocspUrl') return { ok: false };
  if (value.startsWith('//') || value.includes('//')) return { ok: false };
  const pathOnly = value.split(/[?#]/, 1)[0];
  if (pathOnly.length === 0 || pathContainsTraversal(pathOnly)) return { ok: false };
  return { ok: true, value };
}

/* ------------------------------------------------------------------ */
/* HTML and CSS sanitization                                           */
/* ------------------------------------------------------------------ */

const HTML_NAMED_ENTITIES = new Map(Object.entries({
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©',
  reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”', laquo: '«',
  raquo: '»', middot: '·', bull: '•', deg: '°', para: '¶',
  sect: '§', times: '×', divide: '÷', minus: '−', plusmn: '±',
  le: '≤', ge: '≥', ne: '≠', eq: '=', uarr: '↑', darr: '↓',
  rarr: '→', larr: '←', crarr: '↵', sphere: '◦', blacksquare: '■',
  nbsp: ' ', thinsp: ' ', ensp: ' ', emsp: ' ',
}));

function decodeHtmlEntitiesOnce(input) {
  return input.replace(/&(?:#x([0-9a-fA-F]+)|#(\d+)|([A-Za-z][A-Za-z0-9]{0,31}));?/g,
    (match, hex, decimal, name) => {
      try {
        if (hex !== undefined) return String.fromCodePoint(parseInt(hex, 16));
        if (decimal !== undefined) return String.fromCodePoint(parseInt(decimal, 10));
        if (name !== undefined) {
          const named = HTML_NAMED_ENTITIES.get(name) ?? HTML_NAMED_ENTITIES.get(name.toLowerCase());
          if (named !== undefined) return named;
        }
      } catch {
        // Keep an undecodable numeric reference untouched.
      }
      return match;
    });
}

function decodeHtmlEntitiesDeep(input) {
  let current = input;
  for (let round = 0; round < 12; round += 1) {
    const next = decodeHtmlEntitiesOnce(current);
    if (next === current) return current;
    current = next;
  }
  return current;
}

function stripHtmlNonElements(input) {
  return input
    .replace(/<!--[\s\S]*?(?:-->|$)/g, '')
    .replace(/<!\[CDATA\[[\s\S]*?(?:\]\]>|$)/g, '')
    .replace(/<\?[\s\S]*?(?:\?>|$)/g, '')
    .replace(/<!(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST|NOTATION)\b[\s\S]*?>/gi, '')
    .replace(/<!\s*[A-Za-z][\s\S]*?>/g, '');
}

function matchHtmlTagEnd(input, start) {
  let quote = '';
  for (let i = start + 1; i < input.length; i += 1) {
    const char = input[i];
    if (quote) {
      if (char === quote) quote = '';
    } else if (char === '"' || char === "'") {
      quote = char;
    } else if (char === '>') {
      return i;
    }
  }
  return -1;
}

function parseHtmlAttributes(text) {
  const attributes = [];
  let i = 0;
  while (i < text.length) {
    while (i < text.length && /\s/.test(text[i])) i += 1;
    if (i >= text.length) break;
    const nameStart = i;
    while (i < text.length && !/[\s=/>]/.test(text[i])) i += 1;
    const name = text.slice(nameStart, i);
    while (i < text.length && /\s/.test(text[i])) i += 1;
    let value = '';
    if (text[i] === '=') {
      i += 1;
      while (i < text.length && /\s/.test(text[i])) i += 1;
      if (text[i] === '"' || text[i] === "'") {
        const quote = text[i];
        i += 1;
        const valueStart = i;
        while (i < text.length && text[i] !== quote) i += 1;
        value = text.slice(valueStart, i);
        if (i < text.length) i += 1;
      } else {
        const valueStart = i;
        while (i < text.length && !/[\s/]/.test(text[i])) i += 1;
        value = text.slice(valueStart, i);
      }
    }
    if (name && name !== '/') attributes.push({ name: name.toLowerCase(), value });
  }
  return attributes;
}

function parseHtmlTag(raw) {
  let inner = raw.slice(1, -1);
  let closing = false;
  if (inner.startsWith('/')) {
    closing = true;
    inner = inner.slice(1);
  }
  const nameMatch = /^[a-zA-Z][a-zA-Z0-9-]*/.exec(inner);
  if (!nameMatch) return null;
  const tag = nameMatch[0].toLowerCase();
  let attributeText = inner.slice(nameMatch[0].length);
  const selfClosing = /\/\s*$/.test(attributeText);
  if (selfClosing) attributeText = attributeText.replace(/\/\s*$/, '');
  return { tag, closing, selfClosing, attributes: parseHtmlAttributes(attributeText) };
}

function escapeHtmlText(value) {
  return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttribute(value) {
  return escapeHtmlText(value).replace(/"/g, '&quot;');
}

const HTML_WHITELIST = new Set([
  'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'cite', 'code', 'col', 'colgroup',
  'dd', 'del', 'div', 'dl', 'dt', 'em', 'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4',
  'h5', 'h6', 'hr', 'i', 'ins', 'kbd', 'li', 'mark', 'ol', 'p', 'pre', 'q', 's',
  'samp', 'section', 'article', 'header', 'footer', 'main', 'aside', 'small', 'span',
  'strong', 'sub', 'sup', 'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'time', 'tr',
  'u', 'ul', 'var', 'img', 'details', 'summary',
]);

const HTML_VOID_TAGS = new Set([
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta',
  'param', 'source', 'track', 'wbr',
]);

const DANGEROUS_HTML_TAGS = new Set([
  'script', 'style', 'iframe', 'frame', 'frameset', 'object', 'embed', 'applet',
  'form', 'input', 'button', 'textarea', 'select', 'option', 'optgroup', 'link',
  'meta', 'base', 'svg', 'math', 'template', 'noscript', 'noembed', 'noframes',
  'canvas', 'audio', 'video', 'source', 'track', 'area', 'map',
]);

const GLOBAL_HTML_ATTRIBUTES = new Set([
  'title', 'alt', 'class', 'id', 'lang', 'dir', 'colspan', 'rowspan', 'width',
  'height', 'datetime', 'scope', 'target', 'rel',
]);
const SAFE_ANCHOR_HASH_RE = /^#[\w.-]+$/;
const SAFE_CLASS_RE = /^[A-Za-z0-9_-][A-Za-z0-9_ -]*$/;
const SAFE_ID_RE = /^[A-Za-z][\w-]*$/;
const SAFE_LANG_RE = /^[A-Za-z0-9-]{1,35}$/;
const SAFE_NUMERIC_RE = /^\d{1,5}$/;
const SAFE_DATETIME_RE = /^[0-9A-Za-zT:\-Z+ .]{1,64}$/;
const SAFE_REL_TOKENS = new Set(['noopener', 'noreferrer', 'nofollow', 'ugc', 'sponsored', 'external']);

function sanitizeHtmlAttributeValue(name, value) {
  const text = String(value ?? '');
  if (name === 'id') return SAFE_ID_RE.test(text) ? text : null;
  if (name === 'class') return SAFE_CLASS_RE.test(text) ? text : null;
  if (name === 'lang') return SAFE_LANG_RE.test(text) ? text : null;
  if (name === 'dir') return ['ltr', 'rtl', 'auto'].includes(text) ? text : null;
  if (name === 'colspan' || name === 'rowspan' || name === 'width' || name === 'height') {
    return SAFE_NUMERIC_RE.test(text) ? text : null;
  }
  if (name === 'datetime') return SAFE_DATETIME_RE.test(text) ? text : null;
  if (name === 'scope') return ['row', 'col', 'rowgroup', 'colgroup'].includes(text) ? text : null;
  if (name === 'target') return ['_self', '_blank', '_parent', '_top'].includes(text) ? text : null;
  if (name === 'rel') {
    const tokens = text.toLowerCase().split(/\s+/).filter(token => SAFE_REL_TOKENS.has(token));
    return tokens.length ? [...new Set(tokens)].join(' ') : null;
  }
  if (name === 'title' || name === 'alt') return text.length <= 1024 ? text : text.slice(0, 1024);
  return text.length <= 2048 ? text : text.slice(0, 2048);
}

function sanitizeHtmlAttributes(tag, attributes) {
  const result = [];
  const seen = new Set();
  for (const attribute of attributes) {
    const name = attribute.name;
    if (!name || name === 'style' || name.startsWith('on') || name.startsWith('x-')) continue;

    if (name === 'href' && tag === 'a') {
      const href = attribute.value.trim();
      const safeHash = SAFE_ANCHOR_HASH_RE.test(href);
      const safeEndpoint = !href.startsWith('#') && validateEndpoint('verifyPageUrl', href).ok;
      if ((safeHash || safeEndpoint) && !seen.has('href')) {
        seen.add('href');
        result.push(['href', href]);
      }
      continue;
    }
    if (name === 'src' && tag === 'img') {
      const src = attribute.value.trim();
      if (!src.startsWith('#') && validateEndpoint('verifyPageUrl', src).ok && !seen.has('src')) {
        seen.add('src');
        result.push(['src', src]);
      }
      continue;
    }
    if (GLOBAL_HTML_ATTRIBUTES.has(name) || name.startsWith('aria-')) {
      const safeValue = sanitizeHtmlAttributeValue(name, attribute.value);
      if (safeValue !== null && !seen.has(name)) {
        seen.add(name);
        result.push([name, safeValue]);
      }
    }
  }
  return result;
}

function serializeHtmlOpenTag(tag, attributes) {
  let result = `<${tag}`;
  for (const [name, value] of attributes) {
    result += ` ${name}="${escapeHtmlAttribute(value)}"`;
  }
  return `${result}>`;
}

export function sanitizeHtml(input) {
  if (typeof input !== 'string') return '';
  const source = stripHtmlNonElements(decodeHtmlEntitiesDeep(input));
  let output = '';
  const stack = [];

  const isSuppressed = () => stack.some(frame => frame.suppress);
  const appendText = text => {
    if (!isSuppressed()) output += escapeHtmlText(text);
  };

  let index = 0;
  while (index < source.length) {
    const nextLt = source.indexOf('<', index);
    if (nextLt === -1) {
      appendText(source.slice(index));
      break;
    }
    appendText(source.slice(index, nextLt));
    const tagEnd = matchHtmlTagEnd(source, nextLt);
    if (tagEnd === -1) {
      appendText(source.slice(nextLt));
      break;
    }

    const rawTag = source.slice(nextLt, tagEnd + 1);
    const parsed = parseHtmlTag(rawTag);
    index = tagEnd + 1;
    if (!parsed) {
      appendText(rawTag);
      continue;
    }

    const { tag, closing, selfClosing, attributes } = parsed;
    if (closing) {
      let matchIndex = -1;
      for (let i = stack.length - 1; i >= 0; i -= 1) {
        if (stack[i].tag === tag) { matchIndex = i; break; }
      }
      if (matchIndex === -1) continue;
      for (let i = stack.length - 1; i >= matchIndex; i -= 1) {
        if (stack[i].emitted) output += `</${stack[i].tag}>`;
      }
      stack.length = matchIndex;
      continue;
    }

    const suppressedByAncestor = isSuppressed();
    if (DANGEROUS_HTML_TAGS.has(tag)) {
      if (!HTML_VOID_TAGS.has(tag)) stack.push({ tag, suppress: true, emitted: false });
      continue;
    }
    if (suppressedByAncestor) {
      if (!selfClosing && !HTML_VOID_TAGS.has(tag)) {
        stack.push({ tag, suppress: true, emitted: false });
      }
      continue;
    }

    if (HTML_WHITELIST.has(tag)) {
      const safeAttributes = sanitizeHtmlAttributes(tag, attributes);
      output += serializeHtmlOpenTag(tag, safeAttributes);
      if (!selfClosing && !HTML_VOID_TAGS.has(tag)) {
        stack.push({ tag, suppress: false, emitted: true });
      }
    } else if (!selfClosing && !HTML_VOID_TAGS.has(tag)) {
      stack.push({ tag, suppress: false, emitted: false });
    }
  }

  for (let i = stack.length - 1; i >= 0; i -= 1) {
    if (stack[i].emitted) output += `</${stack[i].tag}>`;
  }
  return output;
}

const CSS_ALLOWED_PROPERTIES = new Set([
  'color', 'background-color', 'background', 'background-position', 'background-repeat',
  'background-size', 'background-clip', 'background-origin', 'font', 'font-family',
  'font-size', 'font-style', 'font-variant', 'font-weight', 'line-height', 'letter-spacing',
  'word-spacing', 'text-align', 'text-decoration', 'text-decoration-color',
  'text-decoration-line', 'text-decoration-style', 'text-indent', 'text-transform',
  'white-space', 'vertical-align', 'border', 'border-color', 'border-style', 'border-width',
  'border-top', 'border-right', 'border-bottom', 'border-left', 'border-top-color',
  'border-right-color', 'border-bottom-color', 'border-left-color', 'border-top-style',
  'border-right-style', 'border-bottom-style', 'border-left-style', 'border-top-width',
  'border-right-width', 'border-bottom-width', 'border-left-width', 'border-radius',
  'border-top-left-radius', 'border-top-right-radius', 'border-bottom-left-radius',
  'border-bottom-right-radius', 'padding', 'padding-top', 'padding-right', 'padding-bottom',
  'padding-left', 'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'width', 'min-width', 'max-width', 'height', 'min-height', 'max-height', 'display',
  'visibility', 'opacity', 'overflow', 'overflow-x', 'overflow-y', 'box-shadow',
  'text-shadow', 'outline', 'outline-color', 'outline-style', 'outline-width',
  'border-collapse', 'border-spacing', 'table-layout', 'caption-side', 'transform',
  'transform-origin', 'cursor', 'box-sizing', 'position', 'top', 'right', 'bottom',
  'left', 'z-index', 'float', 'clear', 'list-style', 'list-style-type', 'list-style-position',
  'animation', 'animation-name', 'animation-duration', 'animation-timing-function',
  'animation-delay', 'animation-iteration-count', 'animation-direction', 'animation-fill-mode',
  'transition', 'transition-property', 'transition-duration', 'transition-timing-function',
  'transition-delay', 'flex', 'flex-grow', 'flex-shrink', 'flex-basis', 'flex-direction',
  'align-items', 'justify-content', 'gap', 'row-gap', 'column-gap',
]);

function stripCssComments(input) {
  return input.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\*[\s\S]*$/, '');
}

function decodeCssEscapes(input) {
  let output = '';
  for (let i = 0; i < input.length; i += 1) {
    if (input[i] !== '\\') {
      output += input[i];
      continue;
    }
    const next = input[i + 1];
    if (next === undefined) {
      output += '\\';
      continue;
    }
    if (/[0-9a-fA-F]/.test(next)) {
      let hex = '';
      let j = i + 1;
      while (j < input.length && hex.length < 6 && /[0-9a-fA-F]/.test(input[j])) {
        hex += input[j];
        j += 1;
      }
      if (j < input.length && /[ \t\n\r\f]/.test(input[j])) j += 1;
      try {
        output += String.fromCodePoint(parseInt(hex, 16));
      } catch {
        output += hex;
      }
      i = j - 1;
    } else {
      output += next;
      i += 1;
    }
  }
  return output;
}

function splitCssDeclarations(input) {
  const parts = [];
  let start = 0;
  let parenthesesDepth = 0;
  let quote = '';
  for (let i = 0; i < input.length; i += 1) {
    const char = input[i];
    if (quote) {
      if (char === quote) quote = '';
    } else if (char === '"' || char === "'") {
      quote = char;
    } else if (char === '(') {
      parenthesesDepth += 1;
    } else if (char === ')') {
      parenthesesDepth = Math.max(0, parenthesesDepth - 1);
    } else if (char === ';' && parenthesesDepth === 0) {
      parts.push(input.slice(start, i));
      start = i + 1;
    }
  }
  parts.push(input.slice(start));
  return parts;
}

const CSS_DANGEROUS_COMPACT_RE = /@import|expression\(|url\(|image-set\(|behavior|-moz-binding|javascript:|vbscript:|data:/i;

export function sanitizeCss(input) {
  if (typeof input !== 'string') return '';
  const withoutComments = stripCssComments(input);
  const declarations = [];

  for (const rawChunk of splitCssDeclarations(withoutComments)) {
    const chunk = rawChunk.trim();
    if (!chunk || chunk.startsWith('@') || /[{}]/.test(chunk)) continue;
    const colon = chunk.indexOf(':');
    if (colon <= 0) continue;

    const property = decodeCssEscapes(chunk.slice(0, colon)).trim().toLowerCase();
    if (!CSS_ALLOWED_PROPERTIES.has(property)) continue;

    const value = decodeCssEscapes(chunk.slice(colon + 1))
      .replace(/\s+/g, ' ')
      .trim();
    if (!value || /[\x00-\x1f\x7f\p{Cf}]/u.test(value)) continue;
    const compactValue = value
      .replace(/\s+/g, '')
      .replace(/[\u200b-\u200e\u202a-\u202e\u2060-\u2064\ufeff]/g, '')
      .toLowerCase();
    if (CSS_DANGEROUS_COMPACT_RE.test(compactValue)) continue;
    declarations.push(`${property}: ${value}`);
  }
  return declarations.join('; ');
}

/* ------------------------------------------------------------------ */
/* Authority topology                                                  */
/* ------------------------------------------------------------------ */

function normalizeSerialNo(serialNo) {
  return String(serialNo ?? '')
    .replace(/[\u200b-\u200e\u202a-\u202e\u2060-\u2064\ufeff]/g, '')
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-{2,}/g, '-')
    .toUpperCase();
}

function buildDuplicateSerials(policies) {
  const byAuthority = new Map();
  for (const policy of policies) {
    if (!policy || typeof policy !== 'object') continue;
    const authority = typeof policy.authority === 'string'
      ? policy.authority
      : policy.authority == null ? '' : String(policy.authority);
    const serialNo = normalizeSerialNo(policy.serialNo);
    if (!serialNo) continue;
    if (!byAuthority.has(authority)) byAuthority.set(authority, new Map());
    const serialMap = byAuthority.get(authority);
    if (!serialMap.has(serialNo)) {
      serialMap.set(serialNo, { authority, serialNo, policyIds: [] });
    }
    const record = serialMap.get(serialNo);
    record.policyIds.push(policy.policyId ?? policy.id ?? null);
  }

  const duplicates = [];
  for (const serialMap of byAuthority.values()) {
    for (const record of serialMap.values()) {
      if (record.policyIds.length >= 2) duplicates.push(record);
    }
  }
  duplicates.sort((a, b) =>
    compareCodePoints(a.authority, b.authority) || compareCodePoints(a.serialNo, b.serialNo));
  return duplicates;
}

function extractAuthorityNode(value) {
  if (value === null || value === undefined) return null;
  if (typeof value === 'string' || typeof value === 'number') return String(value);
  if (typeof value === 'object') {
    const candidate = value.authority ?? value.id ?? value.name ?? value.issuer ?? value.subject;
    return candidate == null ? null : String(candidate);
  }
  return null;
}

function enumerateCanonicalCycles(adjacency) {
  const nodes = [...adjacency.keys()].sort(compareCodePoints);
  const cycles = [];

  for (const start of nodes) {
    const path = [start];
    const onPath = new Set([start]);

    const dfs = current => {
      const neighbors = [...(adjacency.get(current) || [])].sort(compareCodePoints);
      for (const next of neighbors) {
        if (next === start) {
          cycles.push([...path]);
          continue;
        }
        if (onPath.has(next) || next < start) continue;
        path.push(next);
        onPath.add(next);
        dfs(next);
        path.pop();
        onPath.delete(next);
      }
    };
    dfs(start);
  }

  const unique = new Map();
  for (const cycle of cycles) {
    const key = cycle.join('\u0000');
    if (!unique.has(key)) unique.set(key, cycle);
  }
  return [...unique.values()].sort(compareStringArrays);
}

function buildIssuerCycles(policies) {
  const adjacency = new Map();
  const ensureNode = node => {
    if (node === null || node === undefined || node === '') return null;
    const key = String(node);
    if (!adjacency.has(key)) adjacency.set(key, new Set());
    return key;
  };
  const addEdge = (from, to) => {
    const a = ensureNode(from);
    const b = ensureNode(to);
    if (a && b && a !== b) adjacency.get(a).add(b);
  };

  for (const policy of policies) {
    if (!policy || typeof policy !== 'object') continue;
    const authority = ensureNode(policy.authority);
    const chain = policy.trustChain;

    if (Array.isArray(chain)) {
      const nodes = chain.map(extractAuthorityNode).filter(Boolean);
      for (let i = 0; i + 1 < nodes.length; i += 1) addEdge(nodes[i], nodes[i + 1]);
      if (authority && nodes.length > 0 && nodes[0] !== authority) {
        // The policy authority is the head of its declared chain when the chain
        // omits that repeated anchor node.
        addEdge(authority, nodes[0]);
      }
    } else if (chain && typeof chain === 'object') {
      for (const [fromKey, targets] of Object.entries(chain)) {
        const from = ensureNode(fromKey);
        if (!from) continue;
        const list = Array.isArray(targets)
          ? targets
          : (targets && typeof targets === 'object'
            ? [targets.authority ?? targets.id ?? targets.name ?? targets.issuer]
            : [targets]);
        for (const target of list) addEdge(fromKey, extractAuthorityNode(target));
      }
    } else if (authority && chain != null) {
      addEdge(authority, extractAuthorityNode(chain));
    }
  }

  return enumerateCanonicalCycles(adjacency)
    .map(cycle => ({ authority: cycle[0], cycle }))
    .sort((a, b) => compareCodePoints(a.authority, b.authority) || compareStringArrays(a.cycle, b.cycle));
}

export function cleanPolicies(input) {
  const removed = { endpoints: 0, scopes: 0, headers: 0, keys: 0, policies: 0 };
  const config = sanitizeValue(input, removed);
  const policies = Array.isArray(config?.policies) ? config.policies : [];
  return {
    ok: true,
    config,
    removed,
    duplicate_serials: buildDuplicateSerials(policies),
    issuer_cycles: buildIssuerCycles(policies),
  };
}

function sanitizeValue(value, removed) {
  if (Array.isArray(value)) return value.map(item => sanitizeValue(item, removed));
  if (!value || typeof value !== 'object') return value;

  const output = {};
  for (const key of Object.keys(value)) {
    const item = value[key];
    if (PROTOTYPE_KEYS.has(key)) {
      removed.keys += 1;
      continue;
    }
    if (key === 'ocspUrl' || key === 'verifyPageUrl' || key === 'revocationListUrl') {
      const result = validateEndpoint(key, item);
      if (!result.ok) {
        removed.endpoints += 1;
        continue;
      }
      output[key] = result.value;
    } else if (key === 'trustScopes') {
      output[key] = sanitizeScopes(item, removed);
    } else if (key === 'sealAlg') {
      if (typeof item !== 'string') {
        removed.policies += 1;
        continue;
      }
      const algorithm = item.trim().toLowerCase();
      if (!ALLOWED_SEAL_ALGS.has(algorithm)) {
        removed.policies += 1;
        continue;
      }
      output[key] = algorithm;
    } else if (key === 'gatewayHeaders') {
      output[key] = sanitizeGatewayHeaders(item, removed);
    } else if (key === 'verifyNoticeHtml' || key === 'legalFooterHtml') {
      output[key] = typeof item === 'string' ? sanitizeHtml(item) : item;
    } else if (key === 'stampCss') {
      output[key] = typeof item === 'string' ? sanitizeCss(item) : item;
    } else {
      output[key] = sanitizeValue(item, removed);
    }
  }
  return output;
}

/* ------------------------------------------------------------------ */
/* Static bundle audit                                                 */
/* ------------------------------------------------------------------ */

function listRegularFiles(root) {
  const files = [];
  const directories = [root];
  while (directories.length) {
    const directory = directories.pop();
    let entries;
    try {
      entries = readdirSync(directory, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const absolute = join(directory, entry.name);
      if (entry.isDirectory()) {
        directories.push(absolute);
      } else if (entry.isFile()) {
        files.push(relative(root, absolute).split(sep).join('/'));
      }
    }
  }
  return files.sort(compareCodePoints);
}

function resolveBundlePath(root, reference) {
  if (typeof reference !== 'string' || reference.length === 0) {
    return { ok: false, resolved: null, rel: null };
  }
  const resolved = resolve(root, reference);
  const rel = relative(root, resolved);
  const outside = rel === '' || rel === '..' || rel.startsWith(`..${sep}`) || isAbsolute(rel);
  return { ok: !outside, resolved, rel: rel.split(sep).join('/') };
}

function isRegularFile(path) {
  try {
    return statSync(path).isFile();
  } catch {
    return false;
  }
}

function checkIntegrity(integrity, buffer) {
  if (typeof integrity !== 'string' || integrity.length === 0) return 'missing';
  const dash = integrity.indexOf('-');
  if (dash <= 0) return 'malformed';
  const algorithm = integrity.slice(0, dash);
  const encoded = integrity.slice(dash + 1);
  if (!STRONG_SRI_ALGS.has(algorithm)) return 'weak_algorithm';
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(encoded)) return 'malformed';

  const digest = Buffer.from(encoded, 'base64');
  if (digest.length !== SRI_LENGTHS[algorithm]) return 'malformed';
  if (digest.toString('base64') !== encoded) return 'malformed';

  const actual = createHash(algorithm).update(buffer).digest();
  if (actual.length !== digest.length || !timingSafeEqual(actual, digest)) return 'mismatch';
  return null;
}

function* iterAssetReferences(spec) {
  const assets = spec?.assets;
  if (Array.isArray(assets)) {
    for (const asset of assets) {
      if (typeof asset === 'string') yield asset;
      else if (asset && typeof asset === 'object') {
        yield asset.path ?? asset.file ?? asset.src ?? asset.url ?? asset.name;
      }
    }
  } else if (typeof assets === 'string') {
    yield assets;
  } else if (assets && typeof assets === 'object') {
    for (const value of Object.values(assets)) {
      if (typeof value === 'string') yield value;
      else if (value && typeof value === 'object') {
        yield value.path ?? value.file ?? value.src ?? value.url ?? value.name;
      }
    }
  }
}

function resolveModuleImport(imported, root, adjacency, fileOwners) {
  if (typeof imported !== 'string') {
    if (imported && typeof imported === 'object') {
      return imported.id ?? imported.chunk ?? imported.name ?? imported.target ?? null;
    }
    return null;
  }
  if (adjacency.has(imported)) return imported;
  const pathResult = resolveBundlePath(root, imported);
  if (pathResult.ok && fileOwners.has(pathResult.rel)) return fileOwners.get(pathResult.rel);
  if (fileOwners.has(imported)) return fileOwners.get(imported);

  const base = imported.split(/[?#]/, 1)[0].split('/').pop();
  if (adjacency.has(base)) return base;
  for (const [fileRel, chunkId] of fileOwners) {
    if (fileRel === base || fileRel.endsWith('/' + base)) return chunkId;
  }
  return null;
}

/* ---------------- SourceMap v3 / indexed sections ------------------ */

const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUES = new Map([...VLQ_ALPHABET].map((character, index) => [character, index]));
const mappingDecodeCache = new WeakMap();

function decodeVlqSegment(segment) {
  const values = [];
  let position = 0;
  while (position < segment.length) {
    let decoded = 0;
    let shift = 0;
    let continuation = true;
    while (continuation && position < segment.length) {
      const character = segment[position];
      position += 1;
      const value = VLQ_VALUES.get(character);
      if (value === undefined) throw new Error('invalid VLQ character');
      continuation = (value & 32) !== 0;
      decoded |= (value & 31) << shift;
      shift += 5;
    }
    const negative = (decoded & 1) === 1;
    const magnitude = decoded >> 1;
    values.push(negative ? -magnitude : magnitude);
  }
  return values;
}

function decodeSourceMapMappings(mappings) {
  const lines = String(mappings).replace(/\s+/g, '').split(';');
  const decodedLines = [];
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  let nameIndex = 0;

  for (let lineIndex = 0; lineIndex < lines.length; lineIndex += 1) {
    let generatedColumn = 0;
    const records = [];
    const line = lines[lineIndex];
    if (line) {
      for (const segment of line.split(',')) {
        if (!segment) continue;
        try {
          const fields = decodeVlqSegment(segment);
          if (fields.length === 0) continue;
          generatedColumn += fields[0];
          const record = { generatedColumn, hasSource: false };
          if (fields.length >= 4) {
            sourceIndex += fields[1];
            originalLine += fields[2];
            originalColumn += fields[3];
            record.sourceIndex = sourceIndex;
            record.originalLine = originalLine;
            record.originalColumn = originalColumn;
            record.hasSource = true;
            if (fields.length >= 5) {
              nameIndex += fields[4];
              record.nameIndex = nameIndex;
            }
          }
          records.push(record);
        } catch {
          // Isolate one malformed segment/line continuation without aborting the map.
        }
      }
    }
    decodedLines.push(records);
  }
  return decodedLines;
}

function getDecodedMappings(map) {
  let cached = mappingDecodeCache.get(map);
  if (!cached) {
    cached = { lines: typeof map.mappings === 'string' ? decodeSourceMapMappings(map.mappings) : null };
    mappingDecodeCache.set(map, cached);
  }
  return cached.lines;
}

function parseDataSourceMap(url) {
  const comma = url.indexOf(',');
  if (comma < 0) throw new Error('invalid data source map');
  const metadata = url.slice(5, comma);
  const payload = url.slice(comma + 1);
  const text = /;base64/i.test(metadata)
    ? Buffer.from(payload.replace(/\s+/g, ''), 'base64').toString('utf8')
    : decodeURIComponent(payload);
  return JSON.parse(text);
}

function loadExternalSourceMap(root, scriptAbsolute, url) {
  const cleanUrl = url.split('#', 1)[0].split('?', 1)[0];
  let mapPath;
  if (/^file:\/\//i.test(cleanUrl)) {
    mapPath = fileURLToPath(cleanUrl);
  } else if (/^https?:\/\//i.test(cleanUrl)) {
    return null; // Offline audit does not fetch remote maps.
  } else if (cleanUrl.startsWith('/')) {
    mapPath = resolve(root, cleanUrl.replace(/^\/+/, ''));
  } else {
    mapPath = resolve(dirname(scriptAbsolute), cleanUrl);
  }
  const pathResult = resolveBundlePath(root, relative(root, mapPath));
  if (!pathResult.ok) return null;
  return JSON.parse(readFileSync(mapPath, 'utf8'));
}

function findLastSourceMappingUrl(text) {
  let last = null;
  const remember = (index, rawUrl) => {
    const url = rawUrl.trim().replace(/^["']+|["']+$/g, '').replace(/\*\/$/, '').trim();
    if (url && (!last || index > last.index)) last = { index, url };
  };
  const linePattern = /\/\/[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\r\n]+)/g;
  let match;
  while ((match = linePattern.exec(text)) !== null) {
    remember(match.index, match[1]);
  }
  const blockPattern = /\/\*[ \t]*[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([\s\S]*?)\*\//g;
  while ((match = blockPattern.exec(text)) !== null) {
    remember(match.index, match[1]);
  }
  return last?.url ?? null;
}

function resolveSourcePosition(map, line0, column0, depth = 0, visited = new Set()) {
  if (!map || typeof map !== 'object' || depth > 24 || visited.has(map)) return null;
  visited.add(map);

  if (Array.isArray(map.sections) && map.sections.length > 0) {
    let best = null;
    for (const section of map.sections) {
      if (!section || typeof section !== 'object' || !section.map) continue;
      const offset = section.offset || {};
      const offsetLine = Number.isInteger(offset.line) ? offset.line : 0;
      const offsetColumn = Number.isInteger(offset.column) ? offset.column : 0;
      if (line0 < offsetLine || (line0 === offsetLine && column0 < offsetColumn)) continue;
      const relativeLine = line0 - offsetLine;
      const relativeColumn = relativeLine === 0 ? column0 - offsetColumn : column0;
      const candidate = { section, relativeLine, relativeColumn, offsetLine, offsetColumn };
      if (!best || offsetLine > best.offsetLine ||
          (offsetLine === best.offsetLine && offsetColumn > best.offsetColumn)) {
        best = candidate;
      }
    }
    if (!best) return null;
    return resolveSourcePosition(best.section.map, best.relativeLine, best.relativeColumn, depth + 1, visited);
  }

  const lines = getDecodedMappings(map);
  if (!lines || !Array.isArray(lines[line0])) return null;
  let chosen = null;
  for (const record of lines[line0]) {
    if (record.hasSource && record.generatedColumn <= column0) chosen = record;
  }
  if (!chosen) return null;

  const source = Array.isArray(map.sources) ? (map.sources[chosen.sourceIndex] ?? null) : null;
  const content = Array.isArray(map.sourcesContent)
    ? (map.sourcesContent[chosen.sourceIndex] ?? null)
    : null;
  return {
    source,
    sourceRoot: typeof map.sourceRoot === 'string' ? map.sourceRoot : null,
    sourceLine0: chosen.originalLine,
    sourceColumn0: chosen.originalColumn,
    content,
  };
}

function displaySourceName(info) {
  const source = info?.source;
  if (typeof source !== 'string') return null;
  const root = info.sourceRoot;
  if (!root || /^[a-z][a-z0-9+.-]*:/i.test(source) || source.startsWith('/')) return source;
  return `${root.replace(/\/+$/, '')}/${source.replace(/^\.?\//, '')}`;
}

function verifySourceContent(info, secret) {
  if (!info || typeof info.content !== 'string') return false;
  const lines = info.content.split(/\r\n|\r|\n/);
  const sourceLine = lines[info.sourceLine0];
  if (typeof sourceLine !== 'string') return false;
  const column = Math.max(0, Number(info.sourceColumn0) || 0);
  if (sourceLine.startsWith(secret, column)) return true;
  const tail = sourceLine.slice(column);
  const secretAt = tail.indexOf(secret);
  return secretAt !== -1 && secretAt <= 2;
}

function findLineAndColumn(text, index) {
  let line = 1;
  let lineStart = 0;
  for (let i = 0; i < index; i += 1) {
    if (text.charCodeAt(i) === 10) {
      line += 1;
      lineStart = i + 1;
    }
  }
  return { line, column: index - lineStart + 1 };
}

const CERTIFICATE_KEY_RE = /CERT_KEY_[A-Z0-9]{16,}/g;

function scanCredentialLocations(fileRelative, buffer, root, scriptAbsolute) {
  // Fast byte prefilter avoids decoding every bundled script as UTF-8.
  if (!buffer.includes('CERT_KEY_')) return [];
  const text = buffer.toString('utf8');
  if (!text.includes('CERT_KEY_')) return [];

  const secrets = [];
  CERTIFICATE_KEY_RE.lastIndex = 0;
  let match;
  while ((match = CERTIFICATE_KEY_RE.exec(text)) !== null) {
    secrets.push({ secret: match[0], index: match.index });
    if (match.index === CERTIFICATE_KEY_RE.lastIndex) CERTIFICATE_KEY_RE.lastIndex += 1;
  }
  if (secrets.length === 0) return [];

  let sourceMap = null;
  const mappingUrl = findLastSourceMappingUrl(text);
  if (mappingUrl) {
    try {
      sourceMap = mappingUrl.startsWith('data:')
        ? parseDataSourceMap(mappingUrl)
        : loadExternalSourceMap(root, scriptAbsolute, mappingUrl);
    } catch {
      sourceMap = null;
    }
  }

  const locations = [];
  for (const item of secrets) {
    const position = findLineAndColumn(text, item.index);
    const info = sourceMap
      ? resolveSourcePosition(sourceMap, position.line - 1, position.column - 1)
      : null;
    locations.push({
      file: fileRelative,
      line: position.line,
      column: position.column,
      source: displaySourceName(info),
      source_line: info ? info.sourceLine0 + 1 : null,
      source_column: info ? info.sourceColumn0 + 1 : null,
      confirmed: info ? verifySourceContent(info, item.secret) : false,
    });
  }
  return locations;
}

export function auditVerifyBundle(directory) {
  const root = resolve(directory);
  const manifestPath = join(root, 'cert-verify-manifest.json');
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  const chunks = manifest.chunks && typeof manifest.chunks === 'object' ? manifest.chunks : {};
  const chunkEntries = Object.entries(chunks);

  const brokenRefs = [];
  const sriIssues = [];
  const referenced = new Set(['cert-verify-manifest.json']);
  const fileOwners = new Map();
  const credentialLocations = [];
  const adjacency = new Map(chunkEntries.map(([id]) => [id, new Set()]));

  for (const [chunkId, rawSpec] of chunkEntries) {
    const spec = typeof rawSpec === 'string' ? { file: rawSpec } : (rawSpec && typeof rawSpec === 'object' ? rawSpec : {});
    const fileReference = spec.file;
    const filePath = resolveBundlePath(root, fileReference);

    if (filePath.ok) {
      referenced.add(filePath.rel);
      fileOwners.set(filePath.rel, chunkId);
    }

    if (typeof fileReference !== 'string' || fileReference.length === 0 || !filePath.ok) {
      brokenRefs.push({ chunk: chunkId, path: typeof fileReference === 'string' ? fileReference : String(fileReference ?? '') });
    } else if (!isRegularFile(filePath.resolved)) {
      brokenRefs.push({ chunk: chunkId, path: fileReference });
    } else {
      const buffer = readFileSync(filePath.resolved);
      const integrityReason = checkIntegrity(spec.integrity, buffer);
      if (integrityReason) {
        sriIssues.push({ chunk: chunkId, path: fileReference, reason: integrityReason });
      }
      credentialLocations.push(...scanCredentialLocations(filePath.rel, buffer, root, filePath.resolved));
    }

    for (const assetReference of iterAssetReferences(spec)) {
      const assetPath = resolveBundlePath(root, assetReference);
      if (!assetPath.ok || !isRegularFile(assetPath.resolved)) {
        brokenRefs.push({ chunk: chunkId, path: assetReference });
      } else {
        referenced.add(assetPath.rel);
        if (/\.(?:mjs|cjs|js|jsx|ts|tsx)$/i.test(assetPath.rel)) {
          const assetBuffer = readFileSync(assetPath.resolved);
          credentialLocations.push(...scanCredentialLocations(assetPath.rel, assetBuffer, root, assetPath.resolved));
        }
      }
    }
  }

  for (const [chunkId, spec] of chunkEntries) {
    const imports = Array.isArray(spec?.imports) ? spec.imports : [];
    for (const imported of imports) {
      const target = resolveModuleImport(imported, root, adjacency, fileOwners);
      if (target && adjacency.has(chunkId)) {
        adjacency.get(chunkId).add(target);
      }
    }
  }

  const moduleCycles = enumerateCanonicalCycles(adjacency);
  const allFiles = listRegularFiles(root);
  const orphanAssets = allFiles.filter(file =>
    file !== 'cert-verify-manifest.json' &&
    !/\.map$/i.test(file) &&
    !referenced.has(file));

  return {
    ok: true,
    orphan_assets: orphanAssets.sort(compareCodePoints),
    broken_refs: brokenRefs,
    sri_issues: sriIssues,
    module_cycles: moduleCycles,
    credential_locations: credentialLocations,
  };
}

export function benchmark(configPath, bundleDirectory) {
  let source = JSON.parse(readFileSync(configPath, 'utf8'));
  const started = process.hrtime.bigint();
  let cleaned = cleanPolicies(source);
  const cleanSummary = {
    policies: (cleaned.config.policies || []).length,
    removed: cleaned.removed,
    duplicate_serials: cleaned.duplicate_serials.length,
    issuer_cycles: cleaned.issuer_cycles.length,
  };
  source = null;
  cleaned = null;
  const audited = auditVerifyBundle(bundleDirectory);
  return {
    ok: true,
    ...cleanSummary,
    orphan_assets: audited.orphan_assets.length,
    broken_refs: audited.broken_refs.length,
    sri_issues: audited.sri_issues.length,
    module_cycles: audited.module_cycles.length,
    credentials: audited.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - started) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([command, firstPath, secondPath]) {
  if (command === 'clean') {
    return cleanPolicies(JSON.parse(readFileSync(firstPath, 'utf8')));
  }
  if (command === 'audit') {
    return auditVerifyBundle(firstPath);
  }
  if (command === 'bench') {
    return benchmark(firstPath, secondPath);
  }
  throw new Error('usage: node certguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
