// castshield: podcast catalogue sanitization and front-end bundle auditing.
// Pure local analysis: no network access, no code execution from bundles.
// Requires Node.js 20+. No third-party runtime dependencies.

import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, lstatSync } from 'node:fs';
import { dirname, join, normalize, relative, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';

const PROTO_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const URL_KEYS = new Set(['feedUrl', 'audioUrl', 'coverUrl']);
const BLOCK_TLDS = new Set(['local', 'internal', 'localhost', 'home', 'corp', 'lan']);

function isPlainContainer(value) {
  return value !== null && typeof value === 'object';
}

function hasControlChar(text) {
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    if (code < 0x20 || code === 0x7f) return true;
  }
  return false;
}

function parseIPv4Parts(host) {
  // Numeric IPv4 literal in decimal / 0x-hex / leading-zero-octal spellings,
  // including the 1- and 2-part compressed integer forms.
  const parts = host.split('.');
  if (parts.length < 1 || parts.length > 4) return null;
  const values = [];
  for (const raw of parts) {
    if (raw === '') return null;
    let base = 10;
    let digits = raw;
    if (raw.length > 2 && raw[0] === '0' && (raw[1] === 'x' || raw[1] === 'X')) {
      base = 16;
      digits = raw.slice(2);
    } else if (raw.length > 1 && raw[0] === '0' && /^[0-9]+$/.test(raw.slice(1))) {
      base = 8;
      digits = raw.slice(1);
    }
    const digitRe = base === 16 ? /^[0-9a-fA-F]+$/
      : base === 8 ? /^[0-7]+$/ : /^[0-9]+$/;
    if (!digits || !digitRe.test(digits)) return null;
    const value = parseInt(digits, base);
    if (!Number.isSafeInteger(value) || value < 0) return null;
    values.push(value);
  }
  if (parts.length === 1) {
    if (values[0] > 0xffffffff) return null;
    return values[0] >>> 0;
  }
  const remaining = (4 - parts.length) * 8;
  const limit = remaining === 0 ? 255 : 2 ** remaining - 1;
  if (values[values.length - 1] > limit) return null;
  for (const value of values.slice(0, -1)) {
    if (value > 255) return null;
  }
  // inet_aton semantics: leading parts each occupy one byte; the final
  // part occupies all remaining byte slots (at least one byte).
  const octets = values.slice(0, -1);
  const tail = values[values.length - 1];
  const tailSlots = 4 - octets.length;
  for (let i = tailSlots - 1; i >= 0; i--) {
    octets.push((tail >>> (8 * i)) & 0xff);
  }
  let acc = 0;
  for (const octet of octets) acc = acc * 256 + octet;
  return acc >>> 0;
}

function isBlockedIPv4(value) {
  const a = (value >>> 24) & 0xff;
  const b = (value >>> 16) & 0xff;
  const c = (value >>> 8) & 0xff;
  if (a === 0) return true;
  if (a === 10) return true;
  if (a === 100 && (b & 0xc0) === 64) return true;
  if (a === 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && (b & 0xf0) === 16) return true;
  if (a === 192 && b === 0 && c === 0) return true;
  if (a === 192 && b === 0 && c === 2) return true;
  if (a === 192 && b === 168) return true;
  if (a === 198 && (b === 18 || b === 19)) return true;
  if (a === 198 && b === 51 && c === 100) return true;
  if (a === 203 && b === 0 && c === 113) return true;
  if (a >= 224) return true;
  return false;
}

function parseIPv6Groups(inside) {
  const groups = new Array(8).fill(0);
  const doubleAt = inside.indexOf('::');
  let leftPart;
  let rightPart;
  if (doubleAt !== -1) {
    if (inside.indexOf('::', doubleAt + 1) !== -1) return null;
    leftPart = inside.slice(0, doubleAt);
    rightPart = inside.slice(doubleAt + 2);
  } else {
    leftPart = inside;
    rightPart = null;
  }
  const left = leftPart === '' ? [] : leftPart.split(':');
  const right = rightPart === null ? null
    : (rightPart === '' ? [] : rightPart.split(':'));
  const groupRe = /^[0-9a-fA-F]{1,4}$/;
  if (right === null) {
    if (left.length !== 8) return null;
    for (let i = 0; i < 8; i++) {
      if (!groupRe.test(left[i])) return null;
      groups[i] = parseInt(left[i], 16);
    }
    return groups;
  }
  if (!left.every((token) => groupRe.test(token))) return null;
  if (!right.every((token) => groupRe.test(token))) return null;
  if (left.length + right.length > 7) return null;
  for (let i = 0; i < left.length; i++) groups[i] = parseInt(left[i], 16);
  const fill = 8 - left.length - right.length;
  for (let i = 0; i < right.length; i++) {
    groups[left.length + fill + i] = parseInt(right[i], 16);
  }
  return groups;
}

function isGlobalIPv6(groups) {
  const first = groups[0];
  if ((first & 0xe000) !== 0x2000) return false;
  const g1 = groups[1];
  if (first === 0x2001 && g1 === 0x0000) return false;
  if (first === 0x2001 && g1 === 0x0002) return false;
  if (first === 0x2001 && g1 === 0x0db8) return false;
  if (first === 0x2001 && (g1 & 0xfff0) === 0x0010) return false;
  if (first === 0x2002) return false;
  return true;
}

function isSafeHost(host) {
  if (!host) return false;
  if (host[0] === '[' && host[host.length - 1] === ']') {
    const inside = host.slice(1, -1);
    if (inside === '' || inside.includes('%')) return false;
    if (inside.includes('.')) {
      const lastColon = inside.lastIndexOf(':');
      const v4 = parseIPv4Parts(inside.slice(lastColon + 1));
      if (v4 === null) return false;
      let prefix = inside.slice(0, lastColon);
      if (prefix.endsWith(':') && !prefix.endsWith('::')) {
        // the single trailing colon is the "::" zero-compression marker
        prefix += ':';
      }
      const groups = parseIPv6Groups(prefix);
      if (groups === null) return false;
      groups[6] = (v4 >>> 16) & 0xffff;
      groups[7] = v4 & 0xffff;
      return isGlobalIPv6(groups);
    }
    const groups = parseIPv6Groups(inside);
    if (groups === null) return false;
    return isGlobalIPv6(groups);
  }
  if (host.includes(':')) return false;
  if (/^[0-9a-fA-F.xX]+$/.test(host)) {
    const v4 = parseIPv4Parts(host);
    if (v4 !== null) return !isBlockedIPv4(v4);
    return false;
  }
  if (host.endsWith('.')) return false;
  const labels = host.split('.');
  if (labels.length < 2) return false;
  const tld = labels[labels.length - 1].toLowerCase();
  if (/^[0-9]+$/.test(tld)) return false;
  if (BLOCK_TLDS.has(tld)) return false;
  for (const label of labels) {
    if (label === '' || label.length > 63) return false;
    if (!/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/i.test(label)) return false;
  }
  return true;
}

function decodeSafePercent(text) {
  return text.replace(/%([0-9a-fA-F]{2})/g, (_match, hex) =>
    String.fromCharCode(parseInt(hex, 16)));
}

function hasTraversalSegment(rawPath) {
  // Repeatedly percent-decode each raw segment; a segment that decodes
  // into "."/".."(possibly after an encoded separator splits it) is rejected.
  for (const segment of rawPath.split('/')) {
    let current = segment;
    for (let guard = 0; guard < 12; guard++) {
      if (current === '.' || current === '..') return true;
      if (!current.includes('%')) break;
      const decoded = decodeSafePercent(current);
      if (decoded === current) break;
      current = decoded;
    }
    const pieces = current.replace(/\\/g, '/').split('/');
    for (const piece of pieces) {
      if (piece === '.' || piece === '..') return true;
    }
  }
  return false;
}

function rawPathAndQuery(input) {
  // Slice the path/query from the raw string so encoded separators survive
  // any normalization the URL constructor performs.
  const marker = input.indexOf('/', 8);
  return marker === -1 ? '' : input.slice(marker);
}

function rawAuthority(input) {
  // Strip the https:// prefix and return everything before the first
  // path delimiter, so userinfo is inspected on the untouched authority.
  let rest = input.slice(8);
  const slashAt = rest.indexOf('/');
  if (slashAt !== -1) rest = rest.slice(0, slashAt);
  const queryAt = rest.search(/[?#]/);
  return queryAt === -1 ? rest : rest.slice(0, queryAt);
}

export function isSafeUrl(input) {
  if (typeof input !== 'string' || input.length === 0) return false;
  if (!/^https:\/\//i.test(input)) return false;
  if (hasControlChar(input) || /\s/.test(input)) return false;
  if (input.includes('\\')) return false;
  let parsed;
  try {
    parsed = new URL(input);
  } catch {
    return false;
  }
  if (parsed.protocol !== 'https:') return false;
  if (rawAuthority(input).includes('@')) return false;
  if (parsed.port !== '' && parsed.port !== '443') return false;
  const rawPathQuery = rawPathAndQuery(input);
  const queryAt = rawPathQuery.indexOf('?');
  const rawPath = queryAt === -1 ? rawPathQuery : rawPathQuery.slice(0, queryAt);
  if (hasTraversalSegment(rawPath)) return false;
  return isSafeHost(parsed.hostname);
}

/* ------------------------------------------------------------------ */
/* HTML sanitization                                                   */
/* ------------------------------------------------------------------ */

const HTML_ALLOWED_TAGS = new Set([
  'a', 'b', 'br', 'code', 'em', 'i', 'li', 'ol', 'p',
  'small', 'span', 'strong', 'ul',
]);
const HTML_BLOCK_TAGS = new Set([
  'script', 'style', 'svg', 'math', 'template', 'iframe', 'frame',
  'frameset', 'object', 'embed', 'applet', 'form', 'button', 'input',
  'select', 'textarea', 'option', 'optgroup', 'label', 'fieldset',
  'canvas', 'audio', 'video', 'source', 'track', 'picture', 'img',
  'area', 'map', 'noscript', 'noembed', 'noframes', 'portal',
]);
const HTML_GLOBAL_ATTRS = new Set(['class', 'lang', 'title']);
const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0',
  copy: '\u00a9', reg: '\u00ae', trade: '\u2122', hellip: '\u2026',
  mdash: '\u2014', ndash: '\u2013', lsquo: '\u2018', rsquo: '\u2019',
  ldquo: '\u201c', rdquo: '\u201d', deg: '\u00b0',
  times: '\u00d7', divide: '\u00f7', cent: '\u00a2', pound: '\u00a3',
  yen: '\u00a5', euro: '\u20ac', sect: '\u00a7', para: '\u00b6',
  middot: '\u00b7', bullet: '\u2022',
  larr: '\u2190', uarr: '\u2191', rarr: '\u2192', darr: '\u2193',
  forall: '\u2200', part: '\u2202', exist: '\u2203', empty: '\u2205',
  nabla: '\u2207', and: '\u2227', or: '\u2228', cap: '\u2229', cup: '\u222a',
  int: '\u222b', there4: '\u2234', sim: '\u223c', cong: '\u2245',
  asymp: '\u2248', ne: '\u2260', equiv: '\u2261', le: '\u2264', ge: '\u2265',
  sub: '\u2282', sup: '\u2283', nsub: '\u2284', sube: '\u2286', supe: '\u2287',
  oline: '\u203e', permil: '\u2030', prime: '\u2032', prime2: '\u2033',
  frac12: '\u00bd', frac14: '\u00bc', frac34: '\u00be',
};

function decodeCharReferencesOnce(text) {
  return text.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);?/g, (match, body) => {
    if (body[0] === '#') {
      let code;
      if (body[1] === 'x' || body[1] === 'X') {
        code = parseInt(body.slice(2), 16);
      } else {
        code = parseInt(body.slice(1), 10);
      }
      if (!Number.isFinite(code) || code < 0 || code > 0x10ffff) return match;
      try {
        return String.fromCodePoint(code);
      } catch {
        return match;
      }
    }
    const named = NAMED_ENTITIES[body.toLowerCase()];
    return named === undefined ? match : named;
  });
}

function decodeCharReferences(text) {
  let current = text;
  for (let i = 0; i < 10; i++) {
    const next = decodeCharReferencesOnce(current);
    if (next === current) break;
    current = next;
  }
  return current;
}

function escapeAmpersands(text) {
  // Keep ampersands that already start a valid character reference so
  // re-sanitizing the emitted markup is stable (idempotent output).
  return text.replace(/&(?!#x?[0-9a-fA-F]+;|[a-zA-Z][a-zA-Z0-9]*;)/g, '&amp;');
}

function escapeText(text) {
  return escapeAmpersands(text)
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function escapeAttribute(text) {
  return escapeAmpersands(text)
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function parseTagAttributes(raw) {
  const attrs = [];
  const re = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(\s*=\s*("([^"]*)"|'([^']*)'|[^\s">]+))?/g;
  let match;
  while ((match = re.exec(raw)) !== null) {
    const name = match[1].toLowerCase();
    let value = '';
    if (match[2] !== undefined) {
      value = match[4] !== undefined ? match[4]
        : (match[5] !== undefined ? match[5] : match[6]);
    }
    attrs.push([name, value]);
  }
  return attrs;
}

function isSimpleAnchor(href) {
  if (href === '' || href[0] !== '#') return false;
  if (hasControlChar(href) || /\s/.test(href) || href.includes('\\')) return false;
  return true;
}

const HTML_TOKEN_RE = new RegExp(
  '<!--[\\s\\S]*?--!?>|<!\\[CDATA\\[[\\s\\S]*?\\]\\]>|<![^>]*>|<\\?[\\s\\S]*?\\?>' +
  '|<\\/?([a-zA-Z][-a-zA-Z0-9:_]*)((?:\\s+[^\\s>\\/=]+(?:\\s*=\\s*(?:"[^"]*"|\'[^\']*\'|[^\\s">]+))?)*)\\s*\\/?>',
  'g',
);

function sanitizeNotesHtml(input) {
  let output = '';
  const stack = [];
  // Block (invisible/executable) tags suppress everything until their
  // matching close tag. The blockStack pairs nested containers by tag name
  // so a mismatched close cannot pop an unrelated container.
  const blockStack = [];
  let index = 0;
  const token = HTML_TOKEN_RE;
  token.lastIndex = 0;
  let match;
  while ((match = token.exec(input)) !== null) {
    if (match.index > index && blockStack.length === 0) {
      output += escapeText(input.slice(index, match.index));
    }
    index = token.lastIndex;
    const whole = match[0];
    if (whole.startsWith('<!') || whole.startsWith('<?')) {
      continue;
    }
    const tagName = match[1].toLowerCase();
    const isClose = whole[1] === '/';
    if (HTML_BLOCK_TAGS.has(tagName)) {
      if (isClose) {
        for (let i = blockStack.length - 1; i >= 0; i--) {
          if (blockStack[i] === tagName) {
            blockStack.splice(i, 1);
            break;
          }
        }
      } else {
        blockStack.push(tagName);
      }
      continue;
    }
    if (blockStack.length > 0) continue;
    if (isClose) {
      if (stack[stack.length - 1] === tagName) {
        stack.pop();
        output += '</' + tagName + '>';
      }
      continue;
    }
    if (!HTML_ALLOWED_TAGS.has(tagName)) continue;
    const kept = [];
    for (const [name, rawValue] of parseTagAttributes(match[2] || '')) {
      if (HTML_GLOBAL_ATTRS.has(name)) {
        kept.push(name + '="' + escapeAttribute(rawValue) + '"');
      } else if (name === 'href' && tagName === 'a') {
        const decoded = decodeCharReferences(rawValue);
        if (isSafeUrl(decoded) || isSimpleAnchor(decoded)) {
          kept.push('href="' + escapeAttribute(rawValue) + '"');
        }
      }
    }
    const attrText = kept.length ? ' ' + kept.join(' ') : '';
    if (tagName === 'br') {
      output += '<br' + attrText + '>';
    } else {
      stack.push(tagName);
      output += '<' + tagName + attrText + '>';
    }
  }
  if (index < input.length && blockStack.length === 0) {
    output += escapeText(input.slice(index));
  }
  while (stack.length) output += '</' + stack.pop() + '>';
  return output;
}

/* ------------------------------------------------------------------ */
/* themeCss sanitization                                               */
/* ------------------------------------------------------------------ */

const THEME_COLOR_NAMES = new Set([
  'black', 'white', 'amber', 'violet', 'slate', 'teal', 'transparent',
]);
const THEME_FONT_STYLES = new Set(['normal', 'italic', 'oblique']);
const THEME_TRANSFORMS = new Set(['none', 'uppercase', 'lowercase', 'capitalize']);

function validThemeValue(property, value) {
  if (property === 'accent-color') {
    return /^#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})$/i.test(value) ||
      THEME_COLOR_NAMES.has(value);
  }
  if (property === 'font-style') return THEME_FONT_STYLES.has(value);
  if (property === 'letter-spacing') {
    return value === '0' || /^(?:[1-9]|1[0-6])px$/.test(value);
  }
  if (property === 'opacity') {
    return value === '0' || value === '1' ||
      /^(?:0\.\d{1,2}|1\.0{1,2})$/.test(value);
  }
  if (property === 'text-transform') return THEME_TRANSFORMS.has(value);
  return false;
}

function unescapeCss(text) {
  // CSS escape: backslash + 1..6 hex digits (optionally followed by one
  // whitespace terminator), or backslash + any other literal character.
  // Scanning char by char avoids greedily swallowing a following hex digit.
  let out = '';
  for (let i = 0; i < text.length; i++) {
    if (text[i] !== '\\') {
      out += text[i];
      continue;
    }
    let j = i + 1;
    let hex = '';
    while (j < text.length && /[0-9a-fA-F]/.test(text[j]) && hex.length < 6) {
      hex += text[j];
      j++;
    }
    if (hex.length > 0) {
      try {
        out += String.fromCodePoint(parseInt(hex, 16));
      } catch {
        out += String.fromCodePoint(0xfffd);
      }
      if (j < text.length && /\s/.test(text[j])) j++;
      i = j - 1;
    } else if (j < text.length) {
      out += text[j];
      i = j - 1;
    }
  }
  return out;
}

function sanitizeThemeCss(input) {
  const withoutComments = input.replace(/\/\*[\s\S]*?\*\//g, '');
  const decoded = unescapeCss(withoutComments);
  const order = [];
  const values = new Map();
  for (const chunk of decoded.split(';')) {
    if (!chunk.includes(':')) continue;
    const pivot = chunk.indexOf(':');
    const property = chunk.slice(0, pivot).trim().toLowerCase();
    const value = chunk.slice(pivot + 1).trim().toLowerCase().replace(/\s+/g, ' ');
    if (!validThemeValue(property, value)) continue;
    if (!values.has(property)) order.push(property);
    values.set(property, value);
  }
  return order.map((property) => property + ':' + values.get(property)).join(';');
}

/* ------------------------------------------------------------------ */
/* playerHeaders sanitization                                          */
/* ------------------------------------------------------------------ */

const FORBIDDEN_HEADERS = new Set([
  'host', 'connection', 'content-length', 'cookie', 'expect', 'forwarded',
  'keep-alive', 'te', 'trailer', 'transfer-encoding', 'upgrade', 'via',
  'authorization',
]);
const FORBIDDEN_PREFIXES = ['proxy-', 'sec-', 'x-forwarded-'];

function isHeaderToken(name) {
  return /^[!#$%&'*+\-.^_`|~0-9a-zA-Z]+$/.test(name);
}

function sanitizeHeaders(value, dropped) {
  const seen = new Map();
  for (const [name, text] of Object.entries(value)) {
    const lower = name.toLowerCase();
    if (!seen.has(lower)) seen.set(lower, []);
    seen.get(lower).push(text);
  }
  const kept = [];
  for (const [lower, copies] of seen) {
    let remove = copies.length > 1;
    let finalValue;
    if (!remove) {
      const text = copies[0];
      if (!isHeaderToken(lower)) remove = true;
      else if (typeof text !== 'string' || hasControlChar(text)) remove = true;
      else if (FORBIDDEN_HEADERS.has(lower)) remove = true;
      else if (FORBIDDEN_PREFIXES.some((prefix) => lower.startsWith(prefix))) remove = true;
      else finalValue = text;
    }
    if (remove) {
      dropped.headers += copies.length;
    } else {
      kept.push([lower, finalValue]);
    }
  }
  kept.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  return Object.fromEntries(kept);
}

/* ------------------------------------------------------------------ */
/* Recursive catalogue cleaning                                        */
/* ------------------------------------------------------------------ */

function scrub(rootValue, dropped) {
  // Iterative deep walk over an explicit stack so an adversarially deep
  // catalogue cannot exhaust the call stack. A task carries the source
  // value plus the parent container and key that receives its result.
  const rootOutput = {};
  const tasks = [{ source: rootValue, parent: null, key: null, output: rootOutput }];
  while (tasks.length) {
    const task = tasks.pop();
    const { source, parent, key, output } = task;

    if (Array.isArray(source)) {
      if (parent) parent[key] = output;
      source.forEach((item, index) => {
        if (Array.isArray(item) || isPlainContainer(item)) {
          const child = Array.isArray(item) ? [] : Object.create(null);
          output[index] = child;
          tasks.push({ source: item, parent: output, key: index, output: child });
        } else {
          output[index] = item;
        }
      });
      continue;
    }

    if (!isPlainContainer(source)) {
      if (parent) parent[key] = source;
      continue;
    }

    if (parent) parent[key] = output;
    for (const [itemKey, item] of Object.entries(source)) {
      if (PROTO_KEYS.has(itemKey)) {
        dropped.keys += 1;
        continue;
      }
      if (URL_KEYS.has(itemKey)) {
        if (typeof item === 'string' && isSafeUrl(item)) {
          output[itemKey] = item;
        } else {
          dropped.urls += 1;
        }
        continue;
      }
      if (itemKey === 'notesHtml') {
        output[itemKey] = typeof item === 'string'
          ? sanitizeNotesHtml(item) : scrubChild(item, output, itemKey, tasks);
        continue;
      }
      if (itemKey === 'themeCss') {
        output[itemKey] = typeof item === 'string'
          ? sanitizeThemeCss(item) : scrubChild(item, output, itemKey, tasks);
        continue;
      }
      if (itemKey === 'playerHeaders' && isPlainContainer(item) && !Array.isArray(item)) {
        output[itemKey] = sanitizeHeaders(item, dropped);
        continue;
      }
      scrubChild(item, output, itemKey, tasks);
    }
  }
  return rootOutput;
}

// Assign a primitive directly, or register a container for later processing.
function scrubChild(item, output, key, tasks) {
  if (Array.isArray(item) || isPlainContainer(item)) {
    const child = Array.isArray(item) ? [] : Object.create(null);
    output[key] = child;
    tasks.push({ source: item, parent: output, key, output: child });
    return child;
  }
  output[key] = item;
  return item;
}

export function cleanCatalogue(value) {
  if (!isPlainContainer(value) || Array.isArray(value)) {
    throw new Error('expected a podcast catalogue object');
  }
  const dropped = { urls: 0, keys: 0, headers: 0 };
  return { ok: true, config: scrub(value, dropped), dropped };
}

/* ------------------------------------------------------------------ */
/* Bundle audit                                                        */
/* ------------------------------------------------------------------ */

function isRegularFile(path) {
  try {
    return lstatSync(path).isFile();
  } catch {
    return false;
  }
}

function validBundlePath(path) {
  if (typeof path !== 'string' || path === '') return false;
  if (path.includes('\\') || path.includes(':')) return false;
  if (path.startsWith('/')) return false;
  for (const segment of path.split('/')) {
    if (segment === '' || segment === '.' || segment === '..') return false;
  }
  return true;
}

function walkFiles(root) {
  const found = [];
  const stack = [root];
  while (stack.length) {
    const current = stack.pop();
    let entries;
    try {
      entries = readdirSync(current, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const absolute = join(current, entry.name);
      if (entry.isSymbolicLink()) continue;
      if (entry.isDirectory()) {
        stack.push(absolute);
      } else if (entry.isFile()) {
        found.push(relative(root, absolute).split(sep).join('/'));
      }
    }
  }
  return found;
}

function parseSri(record) {
  let raw = record.sri;
  if (raw === undefined || raw === null) return [];
  if (Array.isArray(raw)) raw = raw.join(' ');
  if (typeof raw !== 'string') return [];
  return raw.split(/\s+/).filter(Boolean);
}

function strongDigest(token) {
  const match = /^(sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/.exec(token);
  if (!match) return null;
  const b64 = match[2];
  if (b64.length % 4 !== 0) return null;
  let decoded;
  try {
    decoded = Buffer.from(b64, 'base64');
  } catch {
    return null;
  }
  const expectedLength = match[1] === 'sha384' ? 48 : 64;
  if (decoded.length !== expectedLength) return null;
  return { algorithm: match[1], digest: b64 };
}

function hashFile(absolute, algorithm) {
  return createHash(algorithm).update(readFileSync(absolute)).digest('base64');
}

function findAllCycles(graph) {
  const nodes = Object.keys(graph).sort();
  const indexOf = new Map(nodes.map((node, i) => [node, i]));
  const seen = new Set();
  const result = [];
  function canonical(path) {
    let minIndex = 0;
    for (let i = 1; i < path.length; i++) {
      if (indexOf.get(path[i]) < indexOf.get(path[minIndex])) minIndex = i;
    }
    const rotated = path.slice(minIndex).concat(path.slice(0, minIndex));
    return rotated.concat(rotated[0]);
  }
  function dfs(start, current, path, onPath) {
    for (const next of graph[current] || []) {
      if (next === start) {
        const cycle = canonical(path);
        const key = cycle.join('>');
        if (!seen.has(key)) {
          seen.add(key);
          result.push(cycle);
        }
      } else if (!onPath.has(next)) {
        onPath.add(next);
        path.push(next);
        dfs(start, next, path, onPath);
        path.pop();
        onPath.delete(next);
      }
    }
  }
  for (const node of nodes) {
    dfs(node, node, [node], new Set([node]));
  }
  result.sort((a, b) => {
    const length = Math.min(a.length, b.length);
    for (let i = 0; i < length; i++) {
      if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
    }
    return a.length - b.length;
  });
  return result;
}

/* ---------------- source map support ---------------- */

const CREDENTIAL_RE = /CASTSHIELD_SAMPLE_[A-Z0-9]{16,}/g;
const SCRIPT_EXTENSIONS = new Set(['.js', '.cjs', '.mjs']);
const B64_VLQ = new Map();
'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'
  .split('').forEach((char, index) => B64_VLQ.set(char, index));

function decodeVlqFields(encoded, state) {
  let cursor = 0;
  const values = [];
  while (cursor < encoded.length) {
    let result = 0;
    let shift = 0;
    let continuation;
    do {
      if (cursor >= encoded.length) return { broken: true };
      const digit = B64_VLQ.get(encoded[cursor++]);
      if (digit === undefined) return { broken: true };
      continuation = digit & 32;
      result += (digit & 31) << shift;
      shift += 5;
    } while (continuation);
    const negative = result & 1;
    result >>= 1;
    values.push(negative ? -result : result);
  }
  // Valid segments carry 1 field (generated column only, which delimits a
  // range but has no original mapping), or 4/5 fields (source, original
  // line, original column, optional name). 2/3 fields are malformed.
  if (values.length === 0) return { hasOrigin: false };
  if (values.length === 1) return { hasOrigin: false };
  if (values.length === 2 || values.length === 3) return { broken: true };
  state.source += values[0];
  state.originalLine += values[1];
  state.originalColumn += values[2];
  return { hasOrigin: true };
}

function buildGeneratedLines(map) {
  const lines = [];
  for (const encodedLine of (map.mappings || '').split(';')) {
    const state = { source: 0, originalLine: 0, originalColumn: 0 };
    const segments = [];
    let generatedColumn = 0;
    let broken = false;
    if (encodedLine !== '') {
      for (const encoded of encodedLine.split(',')) {
        if (encoded === '') {
          broken = true;
          break;
        }
        let cursor = 0;
        let result = 0;
        let shift = 0;
        let continuation;
        do {
          if (cursor >= encoded.length) {
            broken = true;
            break;
          }
          const digit = B64_VLQ.get(encoded[cursor++]);
          if (digit === undefined) {
            broken = true;
            break;
          }
          continuation = digit & 32;
          result += (digit & 31) << shift;
          shift += 5;
        } while (continuation);
        if (broken) break;
        const negative = result & 1;
        result >>= 1;
        generatedColumn += negative ? -result : result;
        const rest = decodeVlqFields(encoded.slice(cursor), state);
        if (rest.broken) {
          broken = true;
          break;
        }
        segments.push({
          column: generatedColumn,
          hasOrigin: rest.hasOrigin,
          source: state.source,
          originalLine: state.originalLine,
          originalColumn: state.originalColumn,
        });
      }
    }
    lines.push(broken ? null : segments);
  }
  return lines;
}

function extractMappingUrl(text) {
  const lineMatches = [...text.matchAll(/\/\/[#@]\s*sourceMappingURL=([^\s]*)\s*$/gm)];
  const blockMatches = [...text.matchAll(/\/\*[#@]\s*sourceMappingURL=([^*]*?)\s*\*\//g)];
  const all = lineMatches.concat(blockMatches).sort((a, b) => a.index - b.index);
  if (!all.length) return null;
  return all[all.length - 1][1].trim();
}

function loadMapReference(ref, baseDir, root) {
  if (ref.startsWith('data:')) {
    const comma = ref.indexOf(',');
    if (comma === -1) return null;
    const meta = ref.slice(5, comma).toLowerCase();
    const payload = ref.slice(comma + 1);
    try {
      const text = meta.includes('base64')
        ? Buffer.from(payload, 'base64').toString('utf8')
        : decodeURIComponent(payload);
      return JSON.parse(text);
    } catch {
      return null;
    }
  }
  let url = ref;
  const queryAt = url.search(/[?#]/);
  if (queryAt !== -1) url = url.slice(0, queryAt);
  let decoded;
  try {
    decoded = decodeURIComponent(url);
  } catch {
    decoded = url;
  }
  const absolute = resolve(baseDir, decoded);
  if (relative(root, absolute).startsWith('..')) return null;
  if (!isRegularFile(absolute)) return null;
  try {
    return JSON.parse(readFileSync(absolute, 'utf8'));
  } catch {
    return null;
  }
}

function resolveSourcePath(source, mapDir, sourceRoot) {
  // Scheme-prefixed, protocol-relative and root-relative sources keep
  // their original spelling instead of being rewritten to disk paths.
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(source) ||
      source.startsWith('//') || source.startsWith('/')) {
    return source;
  }
  const base = sourceRoot ? resolve(mapDir, sourceRoot) : mapDir;
  return normalize(join(base, source)).split(sep).join('/');
}

function compileStandardMap(map, mapDir) {
  if (!map || map.version !== 3 || !Array.isArray(map.sources) ||
      typeof map.mappings !== 'string') {
    return null;
  }
  const generatedLines = buildGeneratedLines(map);
  const sourceRoot = typeof map.sourceRoot === 'string' ? map.sourceRoot : '';
  const sources = map.sources.map((source) =>
    resolveSourcePath(String(source), mapDir, sourceRoot));
  return { generatedLines, sources };
}

function compileIndexMap(map, mapDir, root) {
  if (!map || map.version !== 3 || !Array.isArray(map.sections)) return null;
  const sections = [];
  for (const section of map.sections) {
    if (!section || !section.offset ||
        typeof section.offset.line !== 'number' ||
        typeof section.offset.column !== 'number') {
      continue;
    }
    let inner = section.map;
    let innerDir = mapDir;
    if (!inner && typeof section.url === 'string') {
      inner = loadMapReference(section.url, mapDir, root);
      if (inner && !section.url.startsWith('data:')) {
        let path = section.url;
        const q = path.search(/[?#]/);
        if (q !== -1) path = path.slice(0, q);
        try {
          innerDir = dirname(resolve(mapDir, decodeURIComponent(path)));
        } catch {
          innerDir = mapDir;
        }
      }
    }
    const compiled = compileStandardMap(inner, innerDir);
    // Keep a placeholder for an unusable section so its offset still
    // participates in section selection; lookups against it yield null.
    sections.push(compiled
      ? { offset: section.offset, ...compiled }
      : { offset: section.offset, generatedLines: [], sources: [], broken: true });
  }
  return { sections };
}

function lookupStandard(compiled, line, column) {
  const segments = compiled.generatedLines[line - 1];
  if (!segments) return null;
  let chosen = null;
  for (const segment of segments) {
    if (segment.column <= column) chosen = segment;
    else break;
  }
  if (!chosen || !chosen.hasOrigin) return null;
  const source = compiled.sources[chosen.source];
  return {
    origin: source === undefined ? null : source,
    originLine: chosen.originalLine + 1,
    originColumn: chosen.originalColumn + 1,
  };
}

function lookupIndex(indexed, line, column) {
  let candidate = null;
  for (const section of indexed.sections) {
    if (section.offset.line + 1 <= line) {
      if (!section.broken) candidate = section;
    } else {
      break;
    }
  }
  if (!candidate) return null;
  const localLine = line - candidate.offset.line;
  const localColumn = line === candidate.offset.line + 1
    ? column - candidate.offset.column
    : column;
  if (localColumn < 0) return null;
  return lookupStandard(candidate, localLine, localColumn);
}

function scanScriptLeaks(absolute, relativePath, root) {
  const text = readFileSync(absolute, 'utf8');
  const mappingRef = extractMappingUrl(text);
  let standard = null;
  let indexed = null;
  if (mappingRef) {
    const mapDir = dirname(absolute);
    const map = loadMapReference(mappingRef, mapDir, root);
    if (map) {
      if (Array.isArray(map.sections)) indexed = compileIndexMap(map, mapDir, root);
      else standard = compileStandardMap(map, mapDir);
    }
  }
  const leaks = [];
  const lines = text.split(/\r\n|\r|\n/);
  for (let lineIndex = 0; lineIndex < lines.length; lineIndex++) {
    const lineText = lines[lineIndex];
    CREDENTIAL_RE.lastIndex = 0;
    let hit;
    while ((hit = CREDENTIAL_RE.exec(lineText)) !== null) {
      const column = lineText.slice(0, hit.index).length + 1;
      let origin = null;
      let originLine = null;
      let originColumn = null;
      try {
        const located = indexed
          ? lookupIndex(indexed, lineIndex + 1, hit.index)
          : standard
            ? lookupStandard(standard, lineIndex + 1, hit.index)
            : null;
        if (located) {
          origin = located.origin;
          originLine = located.originLine;
          originColumn = located.originColumn;
        }
      } catch {
        origin = null;
        originLine = null;
        originColumn = null;
      }
      leaks.push({
        file: relativePath,
        line: lineIndex + 1,
        column,
        origin,
        origin_line: originLine,
        origin_column: originColumn,
      });
    }
  }
  return leaks;
}

function compareIssue(a, b) {
  for (const key of Object.keys(a)) {
    if (a[key] === b[key]) continue;
    return a[key] < b[key] ? -1 : 1;
  }
  return 0;
}

export function auditBundle(directory) {
  const root = resolve(directory);
  const manifestName = 'cast-bundle.json';
  const manifest = JSON.parse(readFileSync(join(root, manifestName), 'utf8'));
  if (!isPlainContainer(manifest) || Array.isArray(manifest)) {
    throw new Error('expected a bundle manifest object');
  }
  const shells = isPlainContainer(manifest.shells) ? manifest.shells : {};
  const bundles = isPlainContainer(manifest.bundles) ? manifest.bundles : {};
  const albums = isPlainContainer(manifest.albums) ? manifest.albums : {};

  const listed = new Set([manifestName]);
  const pathIssues = [];
  const missingDeps = [];
  const sriIssues = [];
  const hashCache = new Map();
  const declaredFiles = [];

  function checkPath(owner, path) {
    if (!validBundlePath(path)) {
      pathIssues.push({ owner, path: String(path), reason: 'out_of_bundle' });
      return null;
    }
    const absolute = resolve(root, path);
    const rel = relative(root, absolute);
    if (rel.startsWith('..') || absolute === root) {
      pathIssues.push({ owner, path, reason: 'out_of_bundle' });
      return null;
    }
    if (!isRegularFile(absolute)) {
      pathIssues.push({ owner, path, reason: 'absent' });
      return null;
    }
    return absolute;
  }

  function scanComponent(label, records) {
    for (const [id, record] of Object.entries(records)) {
      const owner = label + ':' + id;
      if (!isPlainContainer(record) || typeof record.file !== 'string') continue;
      listed.add(record.file);
      const absolute = checkPath(owner, record.file);
      if (absolute) declaredFiles.push({ owner, file: record.file, absolute, record });
      for (const need of Array.isArray(record.needs) ? record.needs : []) {
        if (!Object.prototype.hasOwnProperty.call(bundles, need)) {
          missingDeps.push({ owner, need });
        }
      }
    }
  }
  scanComponent('shell', shells);
  scanComponent('bundle', bundles);

  for (const [id, record] of Object.entries(albums)) {
    if (!isPlainContainer(record)) continue;
    if (record.shell !== undefined &&
        !Object.prototype.hasOwnProperty.call(shells, record.shell)) {
      missingDeps.push({ owner: 'album:' + id + ':shell', need: record.shell });
    }
    const widgets = isPlainContainer(record.widgets) ? record.widgets : {};
    for (const [slot, widget] of Object.entries(widgets)) {
      if (!Object.prototype.hasOwnProperty.call(bundles, widget)) {
        missingDeps.push({ owner: 'album:' + id + ':widget:' + slot, need: widget });
      }
    }
    for (const path of Array.isArray(record.artwork) ? record.artwork : []) {
      const owner = 'album:' + id + ':artwork';
      if (typeof path === 'string') {
        const absolute = checkPath(owner, path);
        if (absolute) listed.add(path);
      } else {
        pathIssues.push({ owner, path: String(path), reason: 'out_of_bundle' });
      }
    }
  }

  for (const entry of declaredFiles) {
    const tokens = parseSri(entry.record);
    let hasStrong = false;
    const seenReason = new Set();
    for (const token of tokens) {
      const strong = strongDigest(token);
      if (!strong) {
        if (!seenReason.has('weak')) {
          sriIssues.push({ owner: entry.owner, file: entry.file, reason: 'weak' });
          seenReason.add('weak');
        }
        continue;
      }
      hasStrong = true;
      if (!hashCache.has(entry.absolute)) hashCache.set(entry.absolute, new Map());
      const perFile = hashCache.get(entry.absolute);
      if (!perFile.has(strong.algorithm)) {
        perFile.set(strong.algorithm, hashFile(entry.absolute, strong.algorithm));
      }
      if (perFile.get(strong.algorithm) !== strong.digest &&
          !seenReason.has('mismatch')) {
        sriIssues.push({ owner: entry.owner, file: entry.file, reason: 'mismatch' });
        seenReason.add('mismatch');
      }
    }
    if (!hasStrong && !seenReason.has('weak')) {
      sriIssues.push({ owner: entry.owner, file: entry.file, reason: 'weak' });
    }
  }

  const reachable = new Set();
  const queue = [];
  let head = 0;
  function enqueue(id) {
    if (Object.prototype.hasOwnProperty.call(bundles, id) && !reachable.has(id)) {
      reachable.add(id);
      queue.push(id);
    }
  }
  for (const record of Object.values(albums)) {
    if (!isPlainContainer(record)) continue;
    const widgets = isPlainContainer(record.widgets) ? record.widgets : {};
    for (const widget of Object.values(widgets)) enqueue(widget);
    if (record.shell !== undefined && shells[record.shell]) {
      for (const need of Array.isArray(shells[record.shell].needs)
        ? shells[record.shell].needs : []) {
        enqueue(need);
      }
    }
  }
  while (head < queue.length) {
    const current = queue[head++];
    const record = bundles[current];
    for (const need of Array.isArray(record?.needs) ? record.needs : []) enqueue(need);
  }
  const unreachedBundles = Object.keys(bundles)
    .filter((id) => !reachable.has(id)).sort();

  const graph = {};
  for (const [id, record] of Object.entries(bundles)) {
    const needs = new Set(Array.isArray(record?.needs) ? record.needs : []);
    graph[id] = [...needs]
      .filter((need) => Object.prototype.hasOwnProperty.call(bundles, need))
      .sort();
  }
  const depCycles = findAllCycles(graph);

  const unlistedFiles = walkFiles(root)
    .filter((path) => !listed.has(path) && !/\.map$/i.test(path))
    .sort();

  const leakSites = [];
  const scanned = new Set();
  for (const entry of declaredFiles) {
    const dotAt = entry.file.lastIndexOf('.');
    const extension = dotAt === -1 ? '' : entry.file.slice(dotAt).toLowerCase();
    if (!SCRIPT_EXTENSIONS.has(extension) || scanned.has(entry.absolute)) continue;
    scanned.add(entry.absolute);
    leakSites.push(...scanScriptLeaks(entry.absolute, entry.file, root));
  }
  leakSites.sort((a, b) => {
    if (a.file !== b.file) return a.file < b.file ? -1 : 1;
    if (a.line !== b.line) return a.line - b.line;
    return a.column - b.column;
  });

  pathIssues.sort(compareIssue);
  missingDeps.sort(compareIssue);
  sriIssues.sort(compareIssue);

  return {
    ok: true,
    unlisted_files: unlistedFiles,
    unreached_bundles: unreachedBundles,
    path_issues: pathIssues,
    missing_deps: missingDeps,
    sri_issues: sriIssues,
    dep_cycles: depCycles,
    leak_sites: leakSites,
  };
}

/* ------------------------------------------------------------------ */
/* Command line                                                        */
/* ------------------------------------------------------------------ */

function readJson(path) {
  return JSON.parse(readFileSync(resolve(path), 'utf8'));
}

function main([command, first, second, ...extra]) {
  if (command === 'clean' && first && second === undefined) {
    return cleanCatalogue(readJson(first));
  }
  if (command === 'audit' && first && second === undefined) {
    return auditBundle(first);
  }
  if (command === 'bench' && first && second && extra.length === 0) {
    return {
      ok: true,
      clean: cleanCatalogue(readJson(first)),
      audit: auditBundle(second),
    };
  }
  throw new Error('usage: node castshield.mjs clean CATALOGUE | audit DIRECTORY | bench CATALOGUE DIRECTORY');
}

const invokedPath = process.argv[1] ? resolve(process.argv[1]) : '';
if (invokedPath && import.meta.url === pathToFileURL(invokedPath).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (error) {
    console.log(JSON.stringify({ ok: false, error: error.message }));
    process.exitCode = 1;
  }
}
