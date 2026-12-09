import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve, dirname, relative, sep } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';

const CHAIN_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const STRONG_SRI_ALGS = new Set(['sha256', 'sha384', 'sha512']);
const SRI_LENGTHS = { sha256: 32, sha384: 48, sha512: 64 };
const ALLOWED_SIGNATURE_ALGS = new Set(['hmac-sha256', 'hmac-sha512', 'ed25519']);
const ENDPOINT_MODES = new Map([
  ['notifyurl', 'public'],
  ['returnurl', 'relative'],
  ['cancelurl', 'relative'],
]);

function cmpText(a, b) {
  const sa = String(a);
  const sb = String(b);
  return sa < sb ? -1 : sa > sb ? 1 : 0;
}

function compareCycle(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i += 1) {
    const c = cmpText(a[i], b[i]);
    if (c !== 0) return c;
  }
  return a.length - b.length;
}

function decodePercentDeep(input, rounds = 16) {
  let s = String(input);
  for (let i = 0; i < rounds; i += 1) {
    if (!s.includes('%')) return s;
    let next;
    try {
      next = decodeURIComponent(s);
    } catch {
      return null;
    }
    if (next === s) return s;
    s = next;
  }
  return s;
}

const CONTROL_OR_ZW_RE = /[\x00-\x1f\x7f\u0080-\u009f\u200b-\u200f\u2028-\u202e\ufeff]/;

function parseNumericHostComponent(token) {
  const t = String(token);
  let base = 10;
  let body = t;
  if (/^0[xX][0-9a-fA-F]+$/.test(t)) {
    base = 16;
    body = t.slice(2);
  } else if (/^0[oO][0-7]+$/.test(t)) {
    base = 8;
    body = t.slice(2);
  } else if (/^0[0-7]+$/.test(t) && t.length > 1) {
    base = 8;
    body = t.slice(1);
  } else if (/^[0-9]+$/.test(t)) {
    base = 10;
  } else {
    return null;
  }
  const n = Number.parseInt(body, base);
  return Number.isFinite(n) ? n : null;
}

function parseIPv4Address(raw) {
  if (typeof raw !== 'string') return null;
  const s = raw.trim().replace(/^\[|\]$/g, '');
  if (!s || s.includes(':') || s.includes('/')) return null;
  const labels = s.split('.');
  if (labels.length < 1 || labels.length > 4) return null;
  const nums = labels.map(parseNumericHostComponent);
  if (nums.some((n) => n === null)) return null;
  let value = 0;
  if (labels.length === 1) {
    if (nums[0] > 0xffffffff) return null;
    value = nums[0] >>> 0;
  } else if (labels.length === 2) {
    if (nums[0] > 255 || nums[1] > 0xffffff) return null;
    value = nums[0] * 0x1000000 + nums[1];
  } else if (labels.length === 3) {
    if (nums[0] > 255 || nums[1] > 255 || nums[2] > 0xffff) return null;
    value = nums[0] * 0x1000000 + nums[1] * 0x10000 + nums[2];
  } else {
    if (nums.some((n) => n > 255)) return null;
    value = ((nums[0] * 256 + nums[1]) * 256 + nums[2]) * 256 + nums[3];
  }
  return value >>> 0;
}

function isBlockedIPv4Number(n) {
  const v = Number(n) >>> 0;
  const a = (v >>> 24) & 255;
  const b = (v >>> 16) & 255;
  const c = (v >>> 8) & 255;
  if (a === 0) return true;
  if (a === 10) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  if (a === 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return true;
  if (a === 192 && b === 88 && c === 99) return true;
  if (a === 198 && (b === 18 || b === 19)) return true;
  if (a === 198 && b === 51 && c === 100) return true;
  if (a === 203 && b === 0 && c === 113) return true;
  if (a >= 224) return true;
  return false;
}

function parseIPv6Groups(raw) {
  if (typeof raw !== 'string') return null;
  let s = raw.trim();
  if (s.startsWith('[')) s = s.slice(1);
  if (s.endsWith(']')) s = s.slice(0, -1);
  s = s.split('%')[0];
  if (!s) return null;
  const lastColon = s.lastIndexOf(':');
  const tail = lastColon >= 0 ? s.slice(lastColon + 1) : s;
  if (tail.includes('.')) {
    const v4 = parseIPv4Address(tail);
    if (v4 === null) return null;
    s = `${s.slice(0, lastColon + 1)}${(v4 >>> 16).toString(16)}:${(v4 & 0xffff).toString(16)}`;
  }
  let groups;
  const dd = s.indexOf('::');
  if (dd !== -1) {
    if (s.indexOf('::', dd + 2) !== -1) return null;
    const left = s.slice(0, dd).split(':').filter(Boolean);
    const right = s.slice(dd + 2).split(':').filter(Boolean);
    const missing = 8 - left.length - right.length;
    if (missing < 0) return null;
    groups = [...left, ...Array.from({ length: missing }, () => '0'), ...right];
  } else {
    groups = s.split(':');
  }
  if (groups.length !== 8) return null;
  const nums = groups.map((g) => (/^[0-9a-fA-F]{1,4}$/.test(g) ? Number.parseInt(g, 16) : null));
  return nums.some((n) => n === null) ? null : nums;
}

function isBlockedIPv6Address(raw) {
  const g = parseIPv6Groups(raw);
  if (!g) return false;
  const first = g[0];
  const second = g[1];
  if (g.every((x, i) => x === (i === 7 ? 1 : 0))) return true;
  if (g.every((x) => x === 0)) return true;
  if ((first & 0xfe00) === 0xfc00) return true;
  if ((first & 0xffc0) === 0xfe80) return true;
  if ((first & 0xffc0) === 0xfec0) return true;
  if ((first & 0xff00) === 0xff00) return true;
  if (first === 0x2001 && second === 0x0db8) return true;
  if (first === 0x2001 && second === 0x0000) {
    const serverV4 = ((g[2] << 16) | g[3]) >>> 0;
    if (isBlockedIPv4Number(serverV4)) return true;
    const clientV4 = (((g[6] ^ 0xffff) << 16) | (g[7] ^ 0xffff)) >>> 0;
    if (isBlockedIPv4Number(clientV4)) return true;
  }
  if (first === 0x2002) {
    const embeddedV4 = ((g[1] << 16) | g[2]) >>> 0;
    if (isBlockedIPv4Number(embeddedV4)) return true;
  }
  if (first === 0x0064 && second === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    if (isBlockedIPv4Number(((g[6] << 16) | g[7]) >>> 0)) return true;
  }
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
    if (isBlockedIPv4Number(((g[6] << 16) | g[7]) >>> 0)) return true;
  }
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0xffff && g[5] === 0) {
    if (isBlockedIPv4Number(((g[6] << 16) | g[7]) >>> 0)) return true;
  }
  return false;
}

function extractRawAuthorityHost(authority) {
  let a = String(authority || '');
  const at = a.lastIndexOf('@');
  if (at >= 0) a = a.slice(at + 1);
  if (a.startsWith('[')) {
    const end = a.indexOf(']');
    return end >= 0 ? a.slice(1, end) : a;
  }
  return a.split(':')[0];
}

function isBlockedHost(hostname, rawHost = '') {
  const h = String(hostname || '').toLowerCase().replace(/\.$/, '');
  const candidates = [h, String(rawHost || '').toLowerCase().replace(/\.$/, '')].filter(Boolean);
  for (const host of candidates) {
    if (host === 'localhost' || host === 'ip6-localhost' || host === 'ip6-loopback') return true;
    if (host.endsWith('.localhost')) return true;
    if (host === 'local' || host.endsWith('.local')) return true;
    if (host === 'internal' || host.endsWith('.internal')) return true;
    if (host === 'home.arpa' || host.endsWith('.home.arpa')) return true;
    const v4 = parseIPv4Address(host);
    if (v4 !== null && isBlockedIPv4Number(v4)) return true;
    if (host.includes(':') && isBlockedIPv6Address(host)) return true;
  }
  return false;
}

function rawPathHasTraversal(rawUrl) {
  const m = /^[a-z][a-z0-9+.-]*:\/\/[^/?#]*(\/[^?#]*)?/i.exec(String(rawUrl));
  if (!m) return false;
  const decoded = decodePercentDeep(m[1] || '');
  if (decoded === null) return true;
  const segments = decoded.replace(/\\/g, '/').split('/');
  return segments.some((segment) => segment === '.' || segment === '..');
}

function isSafeRelativePath(value) {
  const s = String(value);
  if (s.length < 1 || s[0] !== '/' || s[1] === '/') return false;
  if (CONTROL_OR_ZW_RE.test(s) || /\s/.test(s) || s.includes('\\')) return false;
  const queryOrHash = s.search(/[?#]/);
  const rawPath = queryOrHash < 0 ? s : s.slice(0, queryOrHash);
  const decodedPath = decodePercentDeep(rawPath);
  if (decodedPath === null) return false;
  if (CONTROL_OR_ZW_RE.test(decodedPath) || decodedPath.includes('\\') || decodedPath.includes('//')) return false;
  return decodedPath.split('/').every((segment) => segment !== '.' && segment !== '..');
}

function isSafeHttpsUrl(value) {
  const s = String(value);
  if (CONTROL_OR_ZW_RE.test(s) || /\s/.test(s)) return false;
  let url;
  try {
    url = new URL(s);
  } catch {
    return false;
  }
  if (url.protocol !== 'https:') return false;
  if (!url.hostname) return false;
  if (url.username !== '' || url.password !== '') return false;
  if (rawPathHasTraversal(s)) return false;
  const scheme = /^[a-z][a-z0-9+.-]*:\/\//i.exec(s);
  let authority = '';
  if (scheme) {
    const rest = s.slice(scheme[0].length);
    const slash = rest.indexOf('/');
    const query = rest.search(/[?#]/);
    const end = slash < 0 ? query : slash;
    authority = end < 0 ? rest : rest.slice(0, end);
  }
  const rawHost = extractRawAuthorityHost(authority);
  return !isBlockedHost(url.hostname, rawHost);
}

function isSafeEndpoint(value, allowRelative) {
  if (typeof value !== 'string' || value.length === 0) return false;
  if (allowRelative && isSafeRelativePath(value)) return true;
  return isSafeHttpsUrl(value);
}

const HTML_ENTITIES = new Map(Object.entries({
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©',
  reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”', laquo: '«',
  raquo: '»', times: '×', divide: '÷', deg: '°', micro: 'µ',
  para: '¶', sect: '§', middot: '·', bull: '•', ensp: ' ', emsp: ' ',
  thinsp: ' ', nbsp: ' ',
}));

function codePointToString(cp) {
  try {
    return String.fromCodePoint(cp);
  } catch {
    return '�';
  }
}

function decodeHtmlEntitiesOnce(s) {
  return s.replace(/&(?:#x[0-9a-f]{1,6};?|#[0-9]{1,7};?|[a-zA-Z][a-zA-Z0-9]{1,31};?)/gi, (token) => {
    const m = /^&(?:#x([0-9a-f]+)|#([0-9]+)|([a-zA-Z][a-zA-Z0-9]{1,31}));?$/i.exec(token);
    if (!m) return token;
    if (m[1] !== undefined) return codePointToString(Number.parseInt(m[1], 16));
    if (m[2] !== undefined) return codePointToString(Number.parseInt(m[2], 10));
    const named = HTML_ENTITIES.get(m[3].toLowerCase());
    return named === undefined ? token : named;
  });
}

function decodeHtmlEntitiesToFixed(input) {
  let s = String(input ?? '');
  for (let i = 0; i < 32; i += 1) {
    const next = decodeHtmlEntitiesOnce(s);
    if (next === s) break;
    s = next;
  }
  return s;
}

const HTML_ALLOWED_TAGS = new Set([
  'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'cite', 'code', 'col', 'colgroup',
  'dd', 'del', 'div', 'dl', 'dt', 'em', 'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4',
  'h5', 'h6', 'hr', 'i', 'img', 'ins', 'kbd', 'li', 'mark', 'ol', 'p', 'pre', 'q', 's',
  'samp', 'small', 'span', 'strong', 'sub', 'sup', 'table', 'tbody', 'td', 'tfoot', 'th',
  'thead', 'time', 'tr', 'u', 'ul', 'var', 'wbr',
]);

const HTML_DANGEROUS_TAGS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'form', 'input', 'button', 'textarea',
  'select', 'option', 'link', 'meta', 'base', 'svg', 'math', 'template', 'noscript',
  'noembed', 'noframes', 'frame', 'frameset', 'applet', 'audio', 'video', 'source',
  'track', 'canvas', 'portal',
]);

const HTML_SAFE_ATTRIBUTES = new Set([
  'title', 'alt', 'class', 'id', 'lang', 'dir', 'colspan', 'rowspan', 'width', 'height',
  'start', 'reversed', 'datetime', 'type', 'scope', 'headers',
]);

function escapeHtmlText(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttribute(s) {
  return escapeHtmlText(s).replace(/"/g, '&quot;');
}

function parseHtmlTagAt(s, start) {
  let i = start + 1;
  const closing = s[i] === '/';
  if (closing) i += 1;
  const nameMatch = /^[a-zA-Z][a-zA-Z0-9:-]*/.exec(s.slice(i));
  if (!nameMatch) return null;
  const name = nameMatch[0].toLowerCase();
  const nameEnd = i + nameMatch[0].length;
  let j = nameEnd;
  let quote = null;
  while (j < s.length) {
    const ch = s[j];
    if (quote !== null) {
      if (ch === quote) quote = null;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === '>') {
      break;
    }
    j += 1;
  }
  const end = j < s.length ? j + 1 : s.length;
  const raw = s.slice(nameEnd, j);
  const selfClosing = /\/\s*$/.test(raw);
  const attributes = [];
  const attrRe = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*(?:"([\s\S]*?)"|'([\s\S]*?)'|([^\s"'=<>`]+)))?/g;
  let match;
  while ((match = attrRe.exec(raw)) !== null) {
    attributes.push({ name: match[1].toLowerCase(), value: match[2] ?? match[3] ?? match[4] ?? '' });
  }
  return { name, closing, selfClosing, attributes, end };
}

function skipDangerousHtmlElement(s, startTag) {
  let depth = 1;
  let i = startTag.end;
  while (i < s.length) {
    const next = s.indexOf('<', i);
    if (next === -1) return s.length;
    if (s.startsWith('<!--', next)) {
      const end = s.indexOf('-->', next + 4);
      i = end === -1 ? s.length : end + 3;
      continue;
    }
    if (s.startsWith('<![CDATA[', next)) {
      const end = s.indexOf(']]>', next + 9);
      i = end === -1 ? s.length : end + 3;
      continue;
    }
    const tag = parseHtmlTagAt(s, next);
    if (!tag) {
      i = next + 1;
      continue;
    }
    if (tag.closing && tag.name === startTag.name) {
      depth -= 1;
      if (depth === 0) return tag.end;
    } else if (!tag.closing && tag.name === startTag.name && !tag.selfClosing) {
      depth += 1;
    }
    i = tag.end;
  }
  return s.length;
}

function sanitizeHtmlAttributes(tagName, attributes) {
  const kept = [];
  let forceNoopener = false;
  for (const attr of attributes) {
    const name = attr.name;
    const value = attr.value === undefined || attr.value === null ? '' : String(attr.value);
    if (name.startsWith('on')) continue;
    if (name === 'style' || name === 'formaction' || name === 'xlink:href' || name === 'xmlns') continue;
    if (name === 'href') {
      if (tagName !== 'a') continue;
      const v = value.trim();
      if (/^#[\w.-]+$/.test(v) || isSafeEndpoint(v, true)) kept.push(['href', v]);
      continue;
    }
    if (name === 'src') {
      if (tagName !== 'img') continue;
      const v = value.trim();
      if (isSafeEndpoint(v, true)) kept.push(['src', v]);
      continue;
    }
    if (name === 'target') {
      if (value.trim().toLowerCase() === '_blank') {
        kept.push(['target', '_blank']);
        forceNoopener = true;
      }
      continue;
    }
    if (name === 'rel') continue;
    if (!HTML_SAFE_ATTRIBUTES.has(name)) continue;
    const trimmed = value.trim();
    if ((name === 'class' || name === 'id') && !/^[A-Za-z0-9_-]+(?:[ \t]+[A-Za-z0-9_-]+)*$/.test(trimmed)) continue;
    if (name === 'lang' && !/^[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*$/.test(trimmed)) continue;
    if (name === 'dir' && !/^(?:ltr|rtl|auto)$/i.test(trimmed)) continue;
    if (['colspan', 'rowspan', 'width', 'height', 'start'].includes(name) && !/^\d{1,5}$/.test(trimmed)) continue;
    if (name === 'reversed') kept.push([name, 'reversed']);
    else if (name === 'type' && tagName === 'ol' && !/^[1aAiI]$/.test(trimmed)) continue;
    else kept.push([name, value]);
  }
  if (forceNoopener) kept.push(['rel', 'noopener noreferrer']);
  return kept;
}

function serializeHtmlOpenTag(tagName, attributes, selfClosing) {
  let out = `<${tagName}`;
  for (const [name, value] of attributes) {
    out += ` ${name}="${escapeHtmlAttribute(value)}"`;
  }
  if (selfClosing) out += ' /';
  return `${out}>`;
}

export function sanitizeHtml(input) {
  const html = decodeHtmlEntitiesToFixed(input);
  let out = '';
  let i = 0;
  const appendText = (text) => {
    if (text) out += escapeHtmlText(text);
  };
  while (i < html.length) {
    const lt = html.indexOf('<', i);
    if (lt === -1) {
      appendText(html.slice(i));
      break;
    }
    appendText(html.slice(i, lt));
    if (html.startsWith('<!--', lt)) {
      const end = html.indexOf('-->', lt + 4);
      i = end === -1 ? html.length : end + 3;
      continue;
    }
    if (html.startsWith('<![CDATA[', lt)) {
      const end = html.indexOf(']]>', lt + 9);
      i = end === -1 ? html.length : end + 3;
      continue;
    }
    if (html[lt + 1] === '!' || html[lt + 1] === '?') {
      const gt = html.indexOf('>', lt);
      i = gt === -1 ? html.length : gt + 1;
      continue;
    }
    const tag = parseHtmlTagAt(html, lt);
    if (!tag) {
      appendText(html[lt]);
      i = lt + 1;
      continue;
    }
    if (tag.closing) {
      if (HTML_ALLOWED_TAGS.has(tag.name)) out += `</${tag.name}>`;
      i = tag.end;
      continue;
    }
    if (HTML_DANGEROUS_TAGS.has(tag.name)) {
      i = skipDangerousHtmlElement(html, tag);
      continue;
    }
    if (HTML_ALLOWED_TAGS.has(tag.name)) {
      const attrs = sanitizeHtmlAttributes(tag.name, tag.attributes);
      out += serializeHtmlOpenTag(tag.name, attrs, tag.selfClosing);
    }
    i = tag.end;
  }
  return out;
}

const SAFE_CSS_PROPERTIES = new Set(`
  color background-color background background-image background-position background-repeat background-size
  font font-family font-size font-weight font-style font-variant font-stretch line-height letter-spacing word-spacing
  text-align text-decoration text-decoration-color text-decoration-line text-decoration-style text-transform text-indent
  text-overflow white-space word-break overflow-wrap
  width min-width max-width height min-height max-height
  margin margin-top margin-right margin-bottom margin-left
  padding padding-top padding-right padding-bottom padding-left
  border border-color border-style border-width border-top border-right border-bottom border-left
  border-top-color border-right-color border-bottom-color border-left-color
  border-top-style border-right-style border-bottom-style border-left-style
  border-top-width border-right-width border-bottom-width border-left-width
  border-radius border-top-left-radius border-top-right-radius border-bottom-left-radius border-bottom-right-radius
  outline outline-color outline-style outline-width
  display visibility opacity vertical-align cursor
  flex flex-grow flex-shrink flex-basis flex-direction flex-wrap justify-content align-items align-self align-content gap row-gap column-gap
  grid-template-columns grid-template-rows grid-column-gap grid-row-gap
  box-shadow text-shadow list-style list-style-type list-style-position table-layout border-collapse border-spacing
`.split(/\s+/).filter(Boolean));

function decodeCssEscapesFixed(input) {
  let s = String(input ?? '');
  for (let round = 0; round < 8; round += 1) {
    const next = s.replace(/\\([0-9a-fA-F]{1,6})(?:[ \t\r\n\f]?)?|\\([\s\S])/g, (match, hex, plain) => {
      if (hex !== undefined) return codePointToString(Number.parseInt(hex, 16));
      return plain;
    });
    if (next === s) break;
    s = next;
  }
  return s;
}

function splitCssDeclarations(css) {
  const chunks = [];
  let start = 0;
  let parenDepth = 0;
  let quote = null;
  for (let i = 0; i < css.length; i += 1) {
    const ch = css[i];
    if (quote !== null) {
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === '(') {
      parenDepth += 1;
    } else if (ch === ')') {
      parenDepth = Math.max(0, parenDepth - 1);
    } else if ((ch === ';' || ch === '{' || ch === '}') && parenDepth === 0) {
      chunks.push(css.slice(start, i));
      start = i + 1;
    }
  }
  chunks.push(css.slice(start));
  return chunks;
}

function isSafeCssValue(value) {
  const v = String(value);
  const lower = v.toLowerCase();
  if (CONTROL_OR_ZW_RE.test(v) || /[<>\\]/.test(v)) return false;
  if (/url\s*\(/.test(lower)) return false;
  if (/image-set\s*\(/.test(lower)) return false;
  if (/expression\s*\(/.test(lower)) return false;
  if (/\bbehavior\b/.test(lower)) return false;
  if (/-moz-binding\b/.test(lower)) return false;
  if (/javascript\s*:/.test(lower) || /vbscript\s*:/.test(lower) || /data\s*:/.test(lower)) return false;
  if (/@(?:import|charset|namespace|document|supports)\b/.test(lower)) return false;
  return true;
}

export function sanitizeThemeCss(input) {
  let css = String(input ?? '');
  css = css.replace(/\/\*[\s\S]*?(?:\*\/|$)/g, '');
  css = decodeCssEscapesFixed(css);
  const kept = [];
  for (const chunk of splitCssDeclarations(css)) {
    const match = /^\s*([a-zA-Z_][a-zA-Z0-9_-]*)\s*:\s*([\s\S]*?)\s*$/.exec(chunk);
    if (!match) continue;
    const property = match[1].toLowerCase();
    const value = match[2].trim();
    if (!SAFE_CSS_PROPERTIES.has(property) || !isSafeCssValue(value)) continue;
    kept.push(`${property}: ${value.replace(/\s+/g, ' ')}`);
  }
  return kept.join('; ');
}

function addGraphEdge(graph, from, to) {
  const a = from === null || from === undefined ? '' : String(from);
  const b = to === null || to === undefined ? '' : String(to);
  if (!a || !b) return;
  if (!graph.has(a)) graph.set(a, new Set());
  graph.get(a).add(b);
}

export function canonicalSimpleCycles(adjacency) {
  const graph = adjacency instanceof Map ? adjacency : new Map(Object.entries(adjacency || {}).map(([k, v]) => [k, new Set(Array.isArray(v) ? v : [])]));
  const nodes = new Set(graph.keys());
  for (const targets of graph.values()) for (const target of targets) nodes.add(String(target));
  const starts = [...nodes].sort(cmpText);
  const cycles = [];
  const seen = new Set();
  for (const start of starts) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (current) => {
      const targets = graph.get(current);
      if (!targets) return;
      for (const rawTarget of targets) {
        const target = String(rawTarget);
        if (target === start) {
          const cycle = [...path, start];
          const key = cycle.join('\u0001');
          if (!seen.has(key)) {
            seen.add(key);
            cycles.push(cycle);
          }
        } else if (cmpText(target, start) > 0 && !onPath.has(target)) {
          onPath.add(target);
          path.push(target);
          dfs(target);
          path.pop();
          onPath.delete(target);
        }
      }
    };
    dfs(start);
  }
  return cycles.sort(compareCycle);
}

function normalizeSkuCode(value) {
  return String(value ?? '')
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .toUpperCase();
}

function collectPromoEdges(node, graph, depth = 0) {
  if (!node || typeof node !== 'object' || depth > 12) return;
  if (Array.isArray(node)) {
    for (const item of node) collectPromoEdges(item, graph, depth + 1);
    return;
  }
  if (Object.prototype.hasOwnProperty.call(node, 'promoRequires')) {
    const source = node.promoId ?? node.promoCode ?? node.promoKey ?? node.code ?? node.id ?? node.checkoutId;
    const requires = node.promoRequires;
    if (Array.isArray(requires)) {
      for (const target of requires) {
        if (target && typeof target === 'object') collectPromoEdges(target, graph, depth + 1);
        else addGraphEdge(graph, source, target);
      }
    } else if (requires && typeof requires === 'object') {
      for (const [target, dependencies] of Object.entries(requires)) {
        if (Array.isArray(dependencies)) dependencies.forEach((dep) => addGraphEdge(graph, target, dep));
        else addGraphEdge(graph, target, dependencies);
      }
    } else {
      addGraphEdge(graph, source, requires);
    }
  }
  for (const [key, value] of Object.entries(node)) {
    if (key === 'promoRequires') continue;
    if (value && typeof value === 'object') collectPromoEdges(value, graph, depth + 1);
  }
}

function buildMerchantTopology(config) {
  const checkouts = config && Array.isArray(config.checkouts) ? config.checkouts : [];
  const skuByMerchant = new Map();
  const promoGraphs = new Map();
  checkouts.forEach((checkout, index) => {
    if (!checkout || typeof checkout !== 'object') return;
    const merchant = checkout.merchant === null || checkout.merchant === undefined ? '' : String(checkout.merchant);
    const checkoutId = checkout.id === null || checkout.id === undefined ? String(index) : String(checkout.id);
    if (!skuByMerchant.has(merchant)) skuByMerchant.set(merchant, new Map());
    const skuMap = skuByMerchant.get(merchant);
    const items = Array.isArray(checkout.items) ? checkout.items : [];
    for (const item of items) {
      const rawCode = typeof item === 'string' ? item : item?.skuCode ?? item?.sku ?? item?.code ?? item?.skuCodeValue;
      const skuCode = normalizeSkuCode(rawCode);
      if (!skuCode) continue;
      if (!skuMap.has(skuCode)) skuMap.set(skuCode, new Set());
      skuMap.get(skuCode).add(checkoutId);
    }
    if (!promoGraphs.has(merchant)) promoGraphs.set(merchant, new Map());
    collectPromoEdges(checkout, promoGraphs.get(merchant));
  });
  const duplicate_skus = [];
  for (const [merchant, skuMap] of skuByMerchant) {
    for (const [skuCode, checkoutSet] of skuMap) {
      if (checkoutSet.size > 1) {
        duplicate_skus.push({ merchant, skuCode, checkouts: [...checkoutSet].sort(cmpText) });
      }
    }
  }
  duplicate_skus.sort((a, b) => cmpText(a.merchant, b.merchant) || cmpText(a.skuCode, b.skuCode));
  const promo_cycles = [];
  for (const [merchant, graph] of promoGraphs) {
    for (const cycle of canonicalSimpleCycles(graph)) promo_cycles.push({ merchant, cycle });
  }
  promo_cycles.sort((a, b) => cmpText(a.merchant, b.merchant) || compareCycle(a.cycle, b.cycle));
  return { duplicate_skus, promo_cycles };
}

function sanitizeMerchantHeaders(input, removed) {
  const groups = new Map();
  for (const [key, value] of Object.entries(input)) {
    if (CHAIN_KEYS.has(key)) {
      removed.keys += 1;
      continue;
    }
    const lowerKey = key.toLowerCase();
    if (!groups.has(lowerKey)) groups.set(lowerKey, []);
    groups.get(lowerKey).push({ key, value });
  }
  const result = {};
  const forbidden = (s) => typeof s !== 'string' || /[\r\n\0]/.test(s);
  for (const entries of groups.values()) {
    if (entries.length > 1) {
      removed.headers += entries.length;
      continue;
    }
    const entry = entries[0];
    if (forbidden(entry.key) || forbidden(entry.value)) {
      removed.headers += 1;
      continue;
    }
    result[entry.key] = entry.value;
  }
  return result;
}

function cleanNode(value, removed) {
  if (Array.isArray(value)) return value.map((item) => cleanNode(item, removed));
  if (!value || typeof value !== 'object') return value;
  const out = {};
  for (const [key, val] of Object.entries(value)) {
    if (CHAIN_KEYS.has(key)) {
      removed.keys += 1;
      continue;
    }
    const lowerKey = key.toLowerCase();
    const endpointMode = ENDPOINT_MODES.get(lowerKey);
    if (endpointMode) {
      if (typeof val === 'string' && isSafeEndpoint(val, endpointMode === 'relative')) {
        out[key] = val;
      } else {
        removed.addresses += 1;
      }
      continue;
    }
    if (key === 'merchantHeaders' && val && typeof val === 'object' && !Array.isArray(val)) {
      out[key] = sanitizeMerchantHeaders(val, removed);
      continue;
    }
    if (key === 'allowedCurrencies' && Array.isArray(val)) {
      const kept = [];
      for (const currency of val) {
        const code = typeof currency === 'string' ? currency.trim().toUpperCase() : '';
        if (/^[A-Z]{3}$/.test(code)) {
          if (!kept.includes(code)) kept.push(code);
        } else {
          removed.currencies += 1;
        }
      }
      out[key] = kept;
      continue;
    }
    if (key === 'signatureAlg') {
      if (typeof val === 'string' && ALLOWED_SIGNATURE_ALGS.has(val.trim().toLowerCase())) {
        out[key] = val.trim().toLowerCase();
      } else {
        removed.policies += 1;
      }
      continue;
    }
    if ((key === 'checkoutNoticeHtml' || key === 'refundPolicyHtml')) {
      out[key] = typeof val === 'string' ? sanitizeHtml(val) : cleanNode(val, removed);
      continue;
    }
    if (key === 'themeCss') {
      out[key] = typeof val === 'string' ? sanitizeThemeCss(val) : cleanNode(val, removed);
      continue;
    }
    out[key] = cleanNode(val, removed);
  }
  return out;
}

export function cleanCheckouts(val) {
  const removed = { addresses: 0, currencies: 0, headers: 0, keys: 0, policies: 0 };
  const source = Array.isArray(val) ? { checkouts: val } : val && typeof val === 'object' ? val : {};
  const config = cleanNode(source, removed);
  const topology = buildMerchantTopology(config);
  return { ok: true, config, removed, ...topology };
}

const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map([...VLQ_ALPHABET].map((ch, index) => [ch, index]));

function decodeVlqSegment(segment) {
  const values = [];
  let pos = 0;
  while (pos < segment.length) {
    let result = 0;
    let shift = 0;
    let digit = 0;
    do {
      if (pos >= segment.length) throw new Error('truncated VLQ');
      const ch = segment[pos];
      pos += 1;
      digit = VLQ_VALUE.get(ch);
      if (digit === undefined) throw new Error(`invalid VLQ character ${ch}`);
      result += (digit & 31) * (2 ** shift);
      shift += 5;
    } while (digit & 32);
    const negative = (result & 1) === 1;
    const magnitude = result >> 1;
    values.push(negative ? -magnitude : magnitude);
  }
  return values;
}

function parseSourceMapMappings(mappings) {
  const lines = new Map();
  if (typeof mappings !== 'string') return lines;
  const rawLines = mappings.split(';');
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  for (let lineIndex = 0; lineIndex < rawLines.length; lineIndex += 1) {
    const entries = [];
    let generatedColumn = 0;
    const line = rawLines[lineIndex];
    if (line) {
      for (const segment of line.split(',')) {
        if (!segment) continue;
        try {
          const values = decodeVlqSegment(segment);
          if (values.length === 0) continue;
          generatedColumn += values[0];
          const entry = { generatedLine: lineIndex, generatedColumn };
          if (values.length >= 4) {
            sourceIndex += values[1];
            originalLine += values[2];
            originalColumn += values[3];
            entry.sourceIndex = sourceIndex;
            entry.originalLine = originalLine;
            entry.originalColumn = originalColumn;
          }
          entries.push(entry);
        } catch {
          // A malformed segment/line must not discard the rest of the SourceMap.
        }
      }
    }
    entries.sort((a, b) => a.generatedColumn - b.generatedColumn);
    lines.set(lineIndex, entries);
  }
  return lines;
}

function sourceLocationFromEntry(map, entry) {
  if (!entry || entry.sourceIndex === undefined || entry.sourceIndex === null) return null;
  const sources = Array.isArray(map?.sources) ? map.sources : [];
  const sourcesContent = Array.isArray(map?.sourcesContent) ? map.sourcesContent : [];
  return {
    source: sources[entry.sourceIndex] ?? null,
    originalLine: entry.originalLine ?? 0,
    originalColumn: entry.originalColumn ?? 0,
    sourceContent: sourcesContent[entry.sourceIndex] ?? null,
  };
}

function locateInRegularMap(map, generatedLine, generatedColumn) {
  const lines = parseSourceMapMappings(map?.mappings);
  const entries = lines.get(generatedLine);
  if (entries) {
    let best = null;
    for (const entry of entries) {
      if (entry.generatedColumn <= generatedColumn && (!best || entry.generatedColumn > best.generatedColumn)) {
        best = entry;
      }
    }
    if (best) return sourceLocationFromEntry(map, best);
    return null;
  }
  for (let line = generatedLine - 1; line >= 0; line -= 1) {
    const previous = lines.get(line);
    if (previous && previous.length > 0) return sourceLocationFromEntry(map, previous[previous.length - 1]);
  }
  return null;
}

function locateInSourceMap(map, generatedLine, generatedColumn, depth = 0, seen = new WeakSet()) {
  if (!map || typeof map !== 'object' || depth > 12) return null;
  if (seen.has(map)) return null;
  seen.add(map);
  if (Array.isArray(map.sections) && map.sections.length > 0) {
    let chosen = null;
    for (const section of map.sections) {
      const offset = section?.offset || { line: 0, column: 0 };
      const offsetLine = Number(offset.line) || 0;
      const offsetColumn = Number(offset.column) || 0;
      if (generatedLine < offsetLine || (generatedLine === offsetLine && generatedColumn < offsetColumn)) continue;
      if (!chosen || offsetLine > chosen.line || (offsetLine === chosen.line && offsetColumn > chosen.column)) {
        chosen = { section, line: offsetLine, column: offsetColumn };
      }
    }
    if (!chosen || !chosen.section.map) return null;
    const relativeLine = generatedLine - chosen.line;
    const relativeColumn = generatedLine === chosen.line ? generatedColumn - chosen.column : generatedColumn;
    return locateInSourceMap(chosen.section.map, relativeLine, relativeColumn, depth + 1, seen);
  }
  return locateInRegularMap(map, generatedLine, generatedColumn);
}

function extractLastSourceMappingUrl(text) {
  const re = /sourceMappingURL\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s'"<>*)]+))/gi;
  let last = null;
  let match;
  while ((match = re.exec(String(text))) !== null) {
    last = match[1] ?? match[2] ?? match[3];
  }
  return last ? last.trim() : null;
}

function parseInlineSourceMap(url) {
  const comma = url.indexOf(',');
  if (comma < 0) return null;
  const header = url.slice(5, comma).toLowerCase();
  const payload = url.slice(comma + 1);
  try {
    const text = /base64(?:;|$)/.test(header)
      ? Buffer.from(payload, 'base64').toString('utf8')
      : decodeURIComponent(payload);
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function loadSourceMap(url, scriptAbs) {
  if (url.startsWith('data:')) return { map: parseInlineSourceMap(url), abs: null };
  const cleanUrl = url.split(/[?#]/)[0];
  let mapAbs;
  if (/^file:\/\//i.test(cleanUrl)) {
    mapAbs = fileURLToPath(cleanUrl);
  } else if (/^[a-z][a-z0-9+.-]*:\/\//i.test(cleanUrl)) {
    return null;
  } else {
    mapAbs = resolve(dirname(scriptAbs), cleanUrl);
  }
  try {
    return { map: JSON.parse(readFileSync(mapAbs, 'utf8')), abs: mapAbs };
  } catch {
    return null;
  }
}

function confirmCredentialMapping(secret, location) {
  const content = location?.sourceContent;
  if (typeof content !== 'string') return false;
  const lines = content.split(/\r\n|\n|\r/);
  const line = lines[location.originalLine];
  if (typeof line === 'string') {
    const column = location.originalColumn;
    if (column >= 0 && line.slice(column).startsWith(secret)) return true;
    const credentialRe = /PAY_SECRET_[A-Z0-9]{16,}/g;
    let match;
    while ((match = credentialRe.exec(line)) !== null) {
      if (match[0] === secret && Math.abs(match.index - column) <= 4) return true;
    }
  }
  const index = content.indexOf(secret);
  if (index >= 0) {
    const before = content.slice(0, index);
    const lineNumber = before.split('\n').length - 1;
    const lastNewline = before.lastIndexOf('\n');
    const column = index - lastNewline - 1;
    if (lineNumber === location.originalLine && Math.abs(column - location.originalColumn) <= 4) return true;
  }
  return false;
}

const CREDENTIAL_RE = /PAY_SECRET_[A-Z0-9]{16,}/g;

function analyzeScriptCredentials(root, rel, abs, text) {
  const locations = [];
  const mapReferences = [];
  const sourceMapUrl = extractLastSourceMappingUrl(text);
  let mapInfo = null;
  if (sourceMapUrl) {
    mapInfo = loadSourceMap(sourceMapUrl, abs);
    if (mapInfo?.abs) {
      const mapRel = relative(root, mapInfo.abs).split(sep).join('/');
      if (!mapRel.startsWith('../') && !mapRel.startsWith('/')) mapReferences.push(mapRel);
    }
  }
  CREDENTIAL_RE.lastIndex = 0;
  let match;
  while ((match = CREDENTIAL_RE.exec(text)) !== null) {
    const start = match.index;
    const line = text.slice(0, start).split('\n').length;
    const lineStart = text.lastIndexOf('\n', start - 1) + 1;
    const column = start - lineStart + 1;
    let source = null;
    let sourceLine = null;
    let sourceColumn = null;
    let confirmed = false;
    if (mapInfo?.map) {
      const location = locateInSourceMap(mapInfo.map, line - 1, column - 1);
      if (location) {
        source = location.source;
        sourceLine = location.originalLine + 1;
        sourceColumn = location.originalColumn + 1;
        confirmed = confirmCredentialMapping(match[0], location);
      }
    }
    locations.push({ file: rel, line, column, source, source_line: sourceLine, source_column: sourceColumn, confirmed });
  }
  return { locations, mapReferences };
}

function listFilesRecursive(root) {
  const files = [];
  const stack = [''];
  while (stack.length > 0) {
    const rel = stack.pop();
    const abs = rel ? join(root, rel) : root;
    let entries;
    try {
      entries = readdirSync(abs, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const childRel = rel ? `${rel}/${entry.name}` : entry.name;
      try {
        if (entry.isDirectory()) {
          stack.push(childRel);
        } else if (entry.isFile()) {
          files.push(childRel);
        } else if (entry.isSymbolicLink()) {
          const stat = statSync(join(abs, entry.name));
          if (stat.isFile()) files.push(childRel);
        }
      } catch {
        // Unreadable or broken symlink entries are not audit resources.
      }
    }
  }
  return files.sort(cmpText);
}

function resolveManifestReference(root, ref) {
  if (typeof ref !== 'string' || ref.trim() === '') {
    return { inside: false, rel: String(ref ?? ''), abs: null };
  }
  const raw = ref.trim().replace(/\\/g, '/');
  if (raw.startsWith('/') || raw.startsWith('//') || /^[a-zA-Z]:\//.test(raw)) {
    return { inside: false, rel: raw, abs: null };
  }
  const decoded = decodePercentDeep(raw);
  if (decoded !== null) {
    const parts = [];
    for (const segment of decoded.replace(/\\/g, '/').split('/')) {
      if (segment === '' || segment === '.') continue;
      if (segment === '..') {
        if (parts.length > 0) parts.pop();
        else return { inside: false, rel: raw, abs: null, traversal: true };
      } else {
        parts.push(segment);
      }
    }
  }
  const abs = resolve(root, raw);
  const rootPrefix = root.endsWith(sep) ? root : `${root}${sep}`;
  const inside = abs === root || abs.startsWith(rootPrefix);
  return { inside, rel: inside ? relative(root, abs).split(sep).join('/') : raw, abs };
}

const STANDARD_BASE64_RE = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;

function classifySriIntegrity(integrity, buffer) {
  if (integrity === undefined || integrity === null || integrity === '') return 'missing';
  if (typeof integrity !== 'string') return 'malformed';
  const tokens = integrity.trim().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return 'missing';
  for (const token of tokens) {
    const dash = token.indexOf('-');
    if (dash <= 0) return 'malformed';
    const algorithm = token.slice(0, dash).toLowerCase();
    const encoded = token.slice(dash + 1);
    if (!STRONG_SRI_ALGS.has(algorithm)) return 'weak_algorithm';
    const expectedLength = SRI_LENGTHS[algorithm];
    const expectedEncodedLength = 4 * Math.ceil(expectedLength / 3);
    if (encoded.length !== expectedEncodedLength || !STANDARD_BASE64_RE.test(encoded)) return 'malformed';
    let digest;
    try {
      digest = Buffer.from(encoded, 'base64');
    } catch {
      return 'malformed';
    }
    if (digest.length !== expectedLength) return 'malformed';
    const actual = createHash(algorithm).update(buffer).digest();
    if (!actual.equals(digest)) return 'mismatch';
  }
  return null;
}

function normalizeManifestSpec(rawSpec) {
  if (typeof rawSpec === 'string') return { file: rawSpec, imports: [] };
  if (rawSpec && typeof rawSpec === 'object') return rawSpec;
  return {};
}

function manifestAssetReferences(assets) {
  const result = [];
  if (Array.isArray(assets)) {
    for (const asset of assets) {
      if (typeof asset === 'string') result.push({ ref: asset, integrity: undefined });
      else if (asset && typeof asset === 'object') {
        result.push({ ref: asset.file ?? asset.path ?? asset.url ?? asset.name ?? '', integrity: asset.integrity });
      }
    }
  } else if (assets && typeof assets === 'object') {
    for (const [key, asset] of Object.entries(assets)) {
      if (typeof asset === 'string') result.push({ ref: asset, integrity: undefined });
      else if (asset && typeof asset === 'object') {
        result.push({ ref: asset.file ?? asset.path ?? asset.url ?? key, integrity: asset.integrity });
      } else {
        result.push({ ref: key, integrity: undefined });
      }
    }
  }
  return result;
}

function isScriptResource(rel) {
  return /\.(?:js|mjs|cjs)$/i.test(String(rel));
}

function normalizeImportTarget(target, chunkIds, fileToChunk, root) {
  let value = target;
  if (value && typeof value === 'object') value = value.id ?? value.chunk ?? value.name ?? value.file ?? value.path;
  if (typeof value !== 'string' || value === '') return '';
  if (chunkIds.has(value)) return value;
  const withoutDotSlash = value.replace(/^\.\//, '').replace(/\\/g, '/');
  if (chunkIds.has(withoutDotSlash)) return withoutDotSlash;
  const resolved = resolveManifestReference(root, value);
  if (resolved.inside && fileToChunk.has(resolved.rel)) return fileToChunk.get(resolved.rel);
  const baseName = value.split('/').pop() || value;
  const baseWithoutExtension = baseName.replace(/\.[^.]+$/, '');
  if (chunkIds.has(baseWithoutExtension)) return baseWithoutExtension;
  return resolved.inside ? resolved.rel : withoutDotSlash;
}

export function auditCheckoutDist(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'checkout-sdk-manifest.json'), 'utf8'));
  const chunks = manifest?.chunks && typeof manifest.chunks === 'object' ? manifest.chunks : {};
  const chunkEntries = Object.entries(chunks);
  const chunkIds = new Set(chunkEntries.map(([id]) => id));
  const allFiles = listFilesRecursive(root);
  const fileSet = new Set(allFiles);
  const referenced = new Set(['checkout-sdk-manifest.json']);
  const broken_refs = [];
  const sri_issues = [];
  const credential_locations = [];
  const scannedScripts = new Set();
  const fileToChunk = new Map();

  for (const [id, rawSpec] of chunkEntries) {
    const spec = normalizeManifestSpec(rawSpec);
    if (typeof spec.file === 'string') {
      const resolved = resolveManifestReference(root, spec.file);
      if (resolved.inside) fileToChunk.set(resolved.rel, id);
    }
  }

  const addReference = (chunkId, ref) => {
    if (ref === null || ref === undefined || String(ref).trim() === '') {
      broken_refs.push({ chunk: chunkId, path: String(ref) });
      return null;
    }
    const resolved = resolveManifestReference(root, ref);
    if (!resolved.inside || !fileSet.has(resolved.rel)) {
      broken_refs.push({ chunk: chunkId, path: typeof ref === 'string' ? ref : String(ref) });
      return null;
    }
    referenced.add(resolved.rel);
    return resolved;
  };

  const scanScript = (rel, abs, text) => {
    if (scannedScripts.has(abs)) return;
    scannedScripts.add(abs);
    const source = text === undefined ? readFileSync(abs, 'utf8') : text;
    const result = analyzeScriptCredentials(root, rel, abs, source);
    credential_locations.push(...result.locations);
    for (const mapRel of result.mapReferences) referenced.add(mapRel);
  };

  for (const [id, rawSpec] of chunkEntries) {
    const spec = normalizeManifestSpec(rawSpec);
    if (spec.file !== undefined && spec.file !== null && String(spec.file).trim() !== '') {
      const primary = addReference(id, spec.file);
      if (primary) {
        const buffer = readFileSync(primary.abs);
        const reason = classifySriIntegrity(spec.integrity, buffer);
        if (reason) sri_issues.push({ chunk: id, path: primary.rel, reason });
        scanScript(primary.rel, primary.abs, buffer.toString('utf8'));
      }
    }
    const extraAssets = [
      ...manifestAssetReferences(spec.assets),
      ...(spec.asset !== undefined ? manifestAssetReferences([spec.asset]) : []),
    ];
    for (const asset of extraAssets) {
      const resolved = addReference(id, asset.ref);
      if (resolved && isScriptResource(resolved.rel)) {
        scanScript(resolved.rel, resolved.abs);
      }
    }
  }

  const orphan_assets = allFiles.filter((file) => {
    const lower = file.toLowerCase();
    return file !== 'checkout-sdk-manifest.json' && !referenced.has(file) && !lower.endsWith('.map');
  });

  const moduleGraph = new Map();
  for (const [id, rawSpec] of chunkEntries) {
    const spec = normalizeManifestSpec(rawSpec);
    const targets = Array.isArray(spec.imports) ? spec.imports : [];
    const edges = new Set();
    for (const target of targets) {
      const normalized = normalizeImportTarget(target, chunkIds, fileToChunk, root);
      if (normalized) edges.add(normalized);
    }
    moduleGraph.set(id, edges);
  }
  const module_cycles = canonicalSimpleCycles(moduleGraph);

  credential_locations.sort((a, b) => cmpText(a.file, b.file) || a.line - b.line || a.column - b.column);

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}

export function benchmark(cfgPath, distDir) {
  const source = JSON.parse(readFileSync(cfgPath, 'utf8'));
  const started = process.hrtime.bigint();
  const cleaned = cleanCheckouts(source);
  const audit = auditCheckoutDist(distDir);
  const seconds = Number(process.hrtime.bigint() - started) / 1e9;
  return {
    ok: true,
    checkouts: (cleaned.config.checkouts || []).length,
    removed: cleaned.removed,
    duplicate_skus: cleaned.duplicate_skus.length,
    promo_cycles: cleaned.promo_cycles.length,
    orphan_assets: audit.orphan_assets.length,
    broken_refs: audit.broken_refs.length,
    sri_issues: audit.sri_issues.length,
    module_cycles: audit.module_cycles.length,
    credentials: audit.credential_locations.length,
    seconds,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([command, first, second]) {
  if (command === 'clean') return cleanCheckouts(JSON.parse(readFileSync(first, 'utf8')));
  if (command === 'audit') return auditCheckoutDist(first);
  if (command === 'bench') return benchmark(first, second);
  throw new Error('usage: node payguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2)), null, 2));
}
