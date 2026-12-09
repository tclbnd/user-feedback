import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { performance } from 'node:perf_hooks';

/* ------------------------------------------------------------------ */
/* Shared utilities                                                    */
/* ------------------------------------------------------------------ */

const isObj = value => value !== null && typeof value === 'object' && !Array.isArray(value);

function compareCodeUnit(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

/* ------------------------------------------------------------------ */
/* Address validation (static, no network)                             */
/* ------------------------------------------------------------------ */

const CONTROL_RE = /[\u0000-\u001F\u007F]/;

function checkPathSegments(pathname) {
  const segments = pathname.split('/');
  for (const segment of segments) {
    if (segment === '' || segment === '.') continue;
    let decoded;
    try {
      decoded = decodeURIComponent(segment);
    } catch {
      return false;
    }
    if (CONTROL_RE.test(decoded)) return false;
    if (decoded.includes('\\') || decoded.includes('/')) return false;
    if (decoded === '.' || decoded === '..') return false;
  }
  return true;
}

function parseIPv4(input) {
  const parts = input.split('.');
  if (parts.length !== 4) return null;
  const bytes = [];
  for (const part of parts) {
    if (!/^[0-9a-fA-F]+$/.test(part)) return null;
    let value;
    if (part.length > 1 && part[0] === '0' && /^[0-7]+$/.test(part)) {
      value = parseInt(part, 8);
    } else if (/^0[xX][0-9a-fA-F]+$/.test(part)) {
      value = parseInt(part, 16);
    } else if (/^[0-9]+$/.test(part)) {
      value = Number(part);
    } else {
      return null;
    }
    if (!Number.isInteger(value) || value < 0 || value > 255) return null;
    bytes.push(value);
  }
  return bytes;
}

function isPrivateIPv4(bytes) {
  const [a, b, c] = bytes;
  if (a === 0 || a === 10 || a === 127) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && (b === 0 || b === 168)) return true;
  if (a === 198 && (b === 18 || b === 19 || (b === 51 && c === 100))) return true;
  if (a === 203 && b === 0 && c === 113) return true;
  if (a >= 224) return true;
  return false;
}

function parseIPv6(input) {
  let head = input;
  let v4Tail = null;
  if (head.includes('.')) {
    const lastColon = head.lastIndexOf(':');
    const v4Part = head.slice(lastColon + 1);
    v4Tail = parseIPv4(v4Part);
    if (!v4Tail) return null;
    head = head.slice(0, lastColon + 1) + '0:0';
  }
  const doubleColon = head.indexOf('::');
  let groups;
  if (doubleColon !== -1) {
    if (head.indexOf('::', doubleColon + 1) !== -1) return null;
    const left = doubleColon === 0 ? [] : head.slice(0, doubleColon).split(':');
    const right = doubleColon + 2 === head.length ? [] : head.slice(doubleColon + 2).split(':');
    const missing = 8 - left.length - right.length;
    if (missing < 1) return null;
    groups = left.concat(new Array(missing).fill('0'), right);
  } else {
    groups = head.split(':');
  }
  if (groups.length !== 8) return null;
  const words = [];
  for (const group of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(group)) return null;
    words.push(parseInt(group, 16));
  }
  const bytes = [];
  for (const word of words) {
    bytes.push(word >> 8, word & 0xff);
  }
  if (v4Tail) bytes.splice(12, 4, ...v4Tail);
  return bytes;
}

function isGlobalIPv6(bytes) {
  // IPv4-mapped (and IPv4-compatible) ranges judged by embedded IPv4.
  if (bytes.slice(0, 10).every(b => b === 0)) {
    if (bytes[10] === 0xff && bytes[11] === 0xff) {
      return !isPrivateIPv4(bytes.slice(12));
    }
    return false;
  }
  const [first, second, third] = bytes;
  if (first === 0) return false;                       // ::/8 unspecified/reserved
  if (first === 0xfe && (second & 0xc0) === 0x80) return false; // fe80::/10 link-local
  if (first === 0xfc || first === 0xfd) return false;  // fc00::/7 unique local
  if (first === 0xff) return false;                    // multicast
  if (first === 0x20 && second === 0x01 && third === 0x00) {
    const fourth = bytes[3];
    if (fourth === 0x00) return false;                 // 2001:0000::/32
    if (fourth === 0x0d && bytes[4] === 0xb8) return false; // 2001:db8::/32 documentation
    if (fourth === 0x02) return false;                 // 2001:0200::/48
    if (fourth === 0x10) return false;                 // 2001:10::/28 ORCHID
  }
  if (first === 0x20 && second === 0x01 && third === 0x0d && bytes[3] === 0xb8) return false;
  if ((first & 0xe0) !== 0x20) return false;           // global unicast is 2000::/3
  return true;
}

const RESERVED_SUFFIXES = ['.localhost', '.local', '.internal', '.test', '.invalid', '.example'];

function hostAllowed(host) {
  if (!host) return false;
  if (host[0] === '[') {
    if (host[host.length - 1] !== ']') return false;
    const bytes = parseIPv6(host.slice(1, -1));
    return Boolean(bytes) && isGlobalIPv6(bytes);
  }
  const v4 = parseIPv4(host);
  if (v4) return !isPrivateIPv4(v4);
  // Numeric-looking but unparseable hosts are not trustworthy public names.
  if (/^[0-9a-fA-F.:]+$/.test(host)) return false;
  if (!host.includes('.')) return false;
  const lowered = host.toLowerCase();
  for (const suffix of RESERVED_SUFFIXES) {
    if (lowered.endsWith(suffix)) return false;
  }
  return true;
}

export function isAllowedAddress(value) {
  if (typeof value !== 'string' || value === '') return false;
  if (CONTROL_RE.test(value) || value.includes('\\')) return false;
  if (value.startsWith('/')) {
    if (value.startsWith('//')) return false;
    return checkPathSegments(value.split('?')[0].split('#')[0]);
  }
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    return false;
  }
  if (parsed.protocol !== 'https:') return false;
  if (parsed.username !== '' || parsed.password !== '') return false;
  if (!hostAllowed(parsed.hostname)) return false;
  return checkPathSegments(parsed.pathname);
}

/* ------------------------------------------------------------------ */
/* HTML entity handling                                                */
/* ------------------------------------------------------------------ */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…',
  mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’',
  ldquo: '“', rdquo: '”', laquo: '«', raquo: '»',
  cent: '¢', pound: '£', yen: '¥', euro: '€',
  times: '×', divide: '÷', deg: '°', micro: 'µ',
  sect: '§', para: '¶', middot: '·', bullet: '•',
  dagger: '†', Dagger: '‡', permil: '‰', prime: '′',
  Prime: '″', lsaquo: '‹', rsaquo: '›', oline: '‾',
  frasl: '⁄', euro2: '€',
};

function decodeEntities(input) {
  return input.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]+);/g, (match, body) => {
    if (body[0] === '#') {
      let code;
      if (body[1] === 'x' || body[1] === 'X') code = parseInt(body.slice(2), 16);
      else code = parseInt(body.slice(1), 10);
      if (!Number.isInteger(code) || code < 0 || code > 0x10ffff ||
          (code >= 0xd800 && code <= 0xdfff)) return '�';
      return String.fromCodePoint(code);
    }
    const named = NAMED_ENTITIES[body];
    return named === undefined ? match : named;
  });
}

function decodeEntitiesFully(input) {
  let current = input;
  for (let i = 0; i < 8; i++) {
    const next = decodeEntities(current);
    if (next === current) break;
    current = next;
  }
  return current;
}

function escapeText(input) {
  return input.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeAttribute(input) {
  return escapeText(input).replace(/"/g, '&quot;');
}

/* ------------------------------------------------------------------ */
/* HTML sanitizer                                                      */
/* ------------------------------------------------------------------ */

const VOID_TAGS = new Set(['br', 'img']);
const ALLOWED_TAGS = new Set(['p', 'br', 'b', 'strong', 'i', 'em', 'u', 's',
  'ul', 'ol', 'li', 'blockquote', 'code', 'pre', 'span', 'a', 'img']);
const FORBIDDEN_TAGS = new Set(['script', 'style', 'iframe', 'object', 'embed',
  'svg', 'math', 'template', 'noscript', 'video', 'audio']);
const MAX_DEPTH = 4096;

function tokenizeHtml(html) {
  const tokens = [];
  let index = 0;
  const length = html.length;
  while (index < length) {
    const open = html.indexOf('<', index);
    if (open === -1) {
      tokens.push({ type: 'text', value: html.slice(index) });
      break;
    }
    if (open > index) tokens.push({ type: 'text', value: html.slice(index, open) });
    const after = open + 1;
    if (after >= length) {
      tokens.push({ type: 'text', value: '<' });
      index = length;
      break;
    }
    const marker = html[after];
    if (marker === '!') {
      if (html.startsWith('!--', after)) {
        const end = html.indexOf('-->', after + 3);
        if (end === -1) { index = length; }
        else { tokens.push({ type: 'comment' }); index = end + 3; }
        continue;
      }
      if (html.startsWith('![CDATA[', after)) {
        const end = html.indexOf(']]>', after + 8);
        if (end === -1) { index = length; }
        else { tokens.push({ type: 'cdata' }); index = end + 4; }
        continue;
      }
      const end = html.indexOf('>', after);
      if (end === -1) {
        tokens.push({ type: 'text', value: '<' });
        index = after;
      } else {
        tokens.push({ type: 'declaration' });
        index = end + 1;
      }
      continue;
    }
    if (marker === '?') {
      const end = html.indexOf('>', after);
      if (end === -1) {
        tokens.push({ type: 'text', value: '<' });
        index = after;
      } else {
        tokens.push({ type: 'instruction' });
        index = end + 1;
      }
      continue;
    }
    if (!/[a-zA-Z/]/.test(marker)) {
      tokens.push({ type: 'text', value: '<' });
      index = after;
      continue;
    }
    const closing = marker === '/';
    const nameStart = closing ? after + 1 : after;
    let cursor = nameStart;
    while (cursor < length && /[a-zA-Z0-9-]/.test(html[cursor])) cursor++;
    if (cursor < length && html[cursor] !== '>' && html[cursor] !== '/' && !/\s/.test(html[cursor])) {
      tokens.push({ type: 'text', value: '<' });
      index = after;
      continue;
    }
    const tagName = html.slice(nameStart, cursor).toLowerCase();
    const attributes = [];
    let selfClosing = false;
    let validTag = tagName.length > 0;
    while (cursor < length) {
      while (cursor < length && /\s/.test(html[cursor])) cursor++;
      if (cursor >= length) { validTag = false; break; }
      if (html[cursor] === '>') { cursor++; break; }
      if (html[cursor] === '/' && cursor + 1 < length && html[cursor + 1] === '>') {
        selfClosing = true;
        cursor += 2;
        break;
      }
      const attrStart = cursor;
      while (cursor < length && /[-\w:.]/.test(html[cursor])) cursor++;
      const rawName = html.slice(attrStart, cursor);
      if (rawName === '' || !/^[a-zA-Z_:]/.test(rawName)) { validTag = false; break; }
      let attrValue = '';
      while (cursor < length && /\s/.test(html[cursor])) cursor++;
      if (html[cursor] === '=') {
        cursor++;
        while (cursor < length && /\s/.test(html[cursor])) cursor++;
        const quote = html[cursor];
        if (quote === '"' || quote === "'") {
          const valueStart = cursor + 1;
          const valueEnd = html.indexOf(quote, valueStart);
          if (valueEnd === -1) { validTag = false; break; }
          attrValue = html.slice(valueStart, valueEnd);
          cursor = valueEnd + 1;
        } else {
          const valueStart = cursor;
          while (cursor < length && !/[\s>]/.test(html[cursor])) cursor++;
          attrValue = html.slice(valueStart, cursor);
        }
      }
      attributes.push({ name: rawName.toLowerCase(), value: attrValue });
    }
    if (!validTag) {
      tokens.push({ type: 'text', value: '<' });
      index = after;
      continue;
    }
    tokens.push({ type: closing ? 'endTag' : 'startTag', name: tagName, attributes, selfClosing });
    index = cursor;
    if (!closing && (tagName === 'script' || tagName === 'style')) {
      const rest = html.slice(index);
      const needle = '</' + tagName;
      const haystack = rest.toLowerCase();
      let search = 0;
      let endIndex = -1;
      let endLength = 0;
      while (search <= haystack.length - needle.length) {
        const at = haystack.indexOf(needle.toLowerCase(), search);
        if (at === -1) break;
        let tail = at + needle.length;
        while (tail < rest.length && /\s/.test(rest[tail])) tail++;
        if (rest[tail] === '>') {
          endIndex = at;
          endLength = tail + 1 - at;
          break;
        }
        search = at + 1;
      }
      if (endIndex === -1) {
        tokens.push({ type: 'rawText', value: rest });
        index = length;
      } else {
        tokens.push({ type: 'rawText', value: rest.slice(0, endIndex) });
        tokens.push({ type: 'endTag', name: tagName, attributes: [], selfClosing: false });
        index += endIndex + endLength;
      }
    }
  }
  return tokens;
}

function serializeAttributes(name, attributes) {
  const kept = [];
  for (const attribute of attributes) {
    const attrName = attribute.name;
    let allow = false;
    if (name === 'a') allow = attrName === 'href' || attrName === 'title';
    else if (name === 'img') allow = attrName === 'src' || attrName === 'alt' || attrName === 'title';
    else allow = attrName === 'title';
    if (!allow) continue;
    const decoded = decodeEntitiesFully(attribute.value);
    if ((attrName === 'href' || attrName === 'src') && !isAllowedAddress(decoded)) continue;
    kept.push(attrName + '="' + escapeAttribute(decoded) + '"');
  }
  return kept.length ? ' ' + kept.join(' ') : '';
}

export function sanitizeRichText(html) {
  if (typeof html !== 'string') return { value: html, changed: false };
  const tokens = tokenizeHtml(html);
  const stack = [];
  let output = '';
  for (const token of tokens) {
    if (token.type === 'text') {
      if (stack.some(frame => frame.forbidden)) continue;
      output += escapeText(decodeEntities(token.value));
      continue;
    }
    if (token.type === 'rawText') continue;
    if (token.type !== 'startTag' && token.type !== 'endTag') continue;
    if (token.type === 'endTag') {
      if (!stack.some(frame => frame.forbidden)) {
        for (let depth = stack.length - 1; depth >= 0; depth--) {
          const frame = stack[depth];
          if (frame.forbidden) break;
          if (token.name === 'li' && frame.name === 'li') {
            let outerItem = false;
            for (let inner = depth - 1; inner >= 0; inner--) {
              if (stack[inner].forbidden) break;
              if (stack[inner].name === 'li') { outerItem = true; break; }
            }
            if (outerItem) continue;
          }
          if ((token.name === 'ul' || token.name === 'ol') && frame.name === 'li') {
            for (let unwind = stack.length - 1; unwind >= depth; unwind--) {
              if (stack[unwind].allowed && !VOID_TAGS.has(stack[unwind].name)) {
                output += '</' + stack[unwind].name + '>';
              }
            }
            stack.length = depth;
            break;
          }
          if (frame.name === token.name) {
            for (let unwind = stack.length - 1; unwind >= depth; unwind--) {
              if (stack[unwind].allowed && !VOID_TAGS.has(stack[unwind].name)) {
                output += '</' + stack[unwind].name + '>';
              }
            }
            stack.length = depth;
            break;
          }
        }
      } else {
        const depth = stack.findIndex(frame => frame.name === token.name && frame.forbidden);
        if (depth !== -1) stack.length = depth;
      }
      continue;
    }
    const name = token.name;
    if (FORBIDDEN_TAGS.has(name) && stack.length < MAX_DEPTH) {
      stack.push({ name, forbidden: true, allowed: false });
      continue;
    }
    if (stack.some(frame => frame.forbidden)) continue;
    if (!ALLOWED_TAGS.has(name)) {
      if (stack.length < MAX_DEPTH) stack.push({ name, forbidden: false, allowed: false, unknown: true });
      continue;
    }
    if ((name === 'ul' || name === 'ol')) {
      const openItem = stack.findIndex(frame => frame.name === 'li');
      if (openItem !== -1) {
        for (let unwind = stack.length - 1; unwind >= openItem; unwind--) {
          if (stack[unwind].allowed && !VOID_TAGS.has(stack[unwind].name)) {
            output += '</' + stack[unwind].name + '>';
          }
        }
        stack.length = openItem;
      }
    }
    if (name === 'li') {
      const openIndex = stack.findIndex(frame => frame.name === 'li');
      if (openIndex !== -1) {
        for (let unwind = stack.length - 1; unwind >= openIndex; unwind--) {
          if (stack[unwind].allowed && !VOID_TAGS.has(stack[unwind].name)) {
            output += '</' + stack[unwind].name + '>';
          }
        }
        stack.length = openIndex;
      }
    }
    const selfClosing = token.selfClosing || VOID_TAGS.has(name);
    output += '<' + name + serializeAttributes(name, token.attributes) + '>';
    if (!selfClosing && stack.length < MAX_DEPTH) stack.push({ name, forbidden: false, allowed: true });
  }
  for (let depth = stack.length - 1; depth >= 0; depth--) {
    const frame = stack[depth];
    if (frame.allowed && !VOID_TAGS.has(frame.name)) output += '</' + frame.name + '>';
  }
  return { value: output, changed: output !== html };
}

/* ------------------------------------------------------------------ */
/* clean                                                               */
/* ------------------------------------------------------------------ */

const ADDRESS_FIELDS = new Set(['href', 'url', 'src', 'icon', 'badgeIcon', 'image', 'deepLink']);
const RICH_FIELDS = new Set(['title', 'body', 'html']);
const FORBIDDEN_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

export function clean(config) {
  const blocked = { urls: 0, keys: 0, richText: 0 };
  const walk = node => {
    if (Array.isArray(node)) {
      for (const item of node) walk(item);
      return;
    }
    if (!isObj(node)) return;
    for (const key of Object.keys(node)) {
      if (FORBIDDEN_KEYS.has(key)) {
        delete node[key];
        blocked.keys++;
        continue;
      }
      const value = node[key];
      if (typeof value === 'string' && ADDRESS_FIELDS.has(key)) {
        if (!isAllowedAddress(value)) {
          node[key] = null;
          blocked.urls++;
        }
        continue;
      }
      if (typeof value === 'string' && RICH_FIELDS.has(key)) {
        const result = sanitizeRichText(value);
        if (result.changed) {
          node[key] = result.value;
          blocked.richText++;
        }
        continue;
      }
      walk(value);
    }
  };
  walk(config);
  return { config, blocked };
}

/* ------------------------------------------------------------------ */
/* Audit: manifest validation, integrity, orphans, cycles              */
/* ------------------------------------------------------------------ */

function safeAssetPath(relative) {
  if (typeof relative !== 'string' || relative === '') return null;
  if (relative.startsWith('/')) return null;
  const segments = relative.split('/');
  for (const segment of segments) {
    if (segment === '' || segment === '.' || segment === '..') return null;
  }
  return segments.join('/');
}

function isRegularFile(target) {
  try {
    const stat = fs.lstatSync(target);
    return stat.isFile();
  } catch {
    return false;
  }
}

const BASE64_RE = /^[A-Za-z0-9+/]+={0,2}$/;

function standardBase64(value) {
  if (typeof value !== 'string' || value.length === 0 || value.length % 4 !== 0) return false;
  if (!BASE64_RE.test(value)) return false;
  const padding = value.endsWith('==') ? 2 : value.endsWith('=') ? 1 : 0;
  if (padding && value.slice(value.length - padding) !== '='.repeat(padding)) return false;
  return true;
}

const HASH_ALGORITHMS = { 256: 'sha256', 384: 'sha384', 512: 'sha512' };

function digestOf(file, size) {
  const hash = crypto.createHash(HASH_ALGORITHMS[size]);
  hash.update(fs.readFileSync(file));
  return hash.digest('base64');
}

function evaluateIntegrity(integrityText, file, exists) {
  const tokens = typeof integrityText === 'string' ? integrityText.split(/\s+/).filter(Boolean) : [];
  let hadLegal = false;
  let hadStrongPrefix = false;
  let mismatch = false;
  for (const token of tokens) {
    const dash = token.indexOf('-');
    if (dash !== -1) {
      const prefix = token.slice(0, dash);
      const payload = token.slice(dash + 1);
      const size = Number(prefix.replace(/^sha/, ''));
      if (HASH_ALGORITHMS[size] && standardBase64(payload)) {
        hadStrongPrefix = true;
        if (exists && digestOf(file, size) !== payload) mismatch = true;
      } else if (HASH_ALGORITHMS[size]) {
        hadStrongPrefix = true;
        mismatch = true;
      }
      continue;
    }
    if (standardBase64(token)) {
      for (const size of [256, 384, 512]) {
        if (exists && digestOf(file, size) === token) {
          hadLegal = true;
          break;
        }
      }
    }
  }
  if (!exists) return 'missing';
  if (mismatch) return 'mismatch';
  if (hadLegal || hadStrongPrefix) return 'ok';
  return 'required';
}

function listFiles(rootDir) {
  const results = [];
  const visit = directory => {
    let entries;
    try {
      entries = fs.readdirSync(directory, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      if (entry.isSymbolicLink()) continue;
      const full = path.join(directory, entry.name);
      if (entry.isDirectory()) visit(full);
      else if (entry.isFile()) results.push(path.relative(rootDir, full).split(path.sep).join('/'));
    }
  };
  visit(rootDir);
  return results;
}

function findCycles(templates) {
  const names = Object.keys(templates).sort(compareCodeUnit);
  const known = new Set(names);
  const cycles = [];
  const seen = new Set();
  for (const start of names) {
    const pathStack = [start];
    const onStack = new Set([start]);
    const visit = node => {
      const uses = templates[node] && Array.isArray(templates[node].uses) ? templates[node].uses : [];
      for (const target of uses) {
        if (typeof target !== 'string' || !known.has(target)) continue;
        if (target === start) {
          const cycle = pathStack.concat(start);
          const key = cycle.join('\u0000');
          if (!seen.has(key)) {
            seen.add(key);
            cycles.push(cycle);
          }
        } else if (compareCodeUnit(target, start) > 0 && !onStack.has(target)) {
          onStack.add(target);
          pathStack.push(target);
          visit(target);
          pathStack.pop();
          onStack.delete(target);
        }
      }
    };
    visit(start);
  }
  return cycles.sort((a, b) => compareCodeUnit(a.join('\u0000'), b.join('\u0000')));
}

/* ------------------------------------------------------------------ */
/* Source maps (Source Map v3, regular and sectioned)                  */
/* ------------------------------------------------------------------ */

const B64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_LOOKUP = new Map(B64_CHARS.split('').map((char, index) => [char, index]));

function decodeVlq(mappings, position) {
  let result = 0;
  let shift = 0;
  let index = position;
  for (;;) {
    const digit = B64_LOOKUP.get(mappings[index]);
    if (digit === undefined) return null;
    index++;
    const continuation = digit & 32;
    result |= (digit & 31) << shift;
    if (!continuation) break;
    shift += 5;
  }
  const negative = result & 1;
  result >>= 1;
  return { value: negative ? -result : result, next: index };
}

function parseMappings(mappings) {
  const lines = [];
  let sourceIndex = 0;
  let sourceLine = 0;
  let sourceColumn = 0;
  const mappingLines = String(mappings).split(';');
  for (let lineIndex = 0; lineIndex < mappingLines.length; lineIndex++) {
    const segments = [];
    let generatedColumn = 0;
    const line = mappingLines[lineIndex];
    if (line) {
      for (const piece of line.split(',')) {
        if (!piece) continue;
        const values = [];
        let position = 0;
        let valid = true;
        while (position < piece.length) {
          const decoded = decodeVlq(piece, position);
          if (!decoded) { valid = false; break; }
          values.push(decoded.value);
          position = decoded.next;
        }
        if (!valid) break;
        generatedColumn += values[0];
        const segment = { generatedColumn };
        if (values.length >= 4) {
          sourceIndex += values[1];
          sourceLine += values[2];
          sourceColumn += values[3];
          segment.sourceIndex = sourceIndex;
          segment.sourceLine = sourceLine;
          segment.sourceColumn = sourceColumn;
          if (values.length >= 5) segment.nameIndex = values[4];
        }
        segments.push(segment);
      }
    }
    lines.push(segments);
  }
  return lines;
}

function extractSourceMapComment(content) {
  const lines = content.split(/\r?\n/);
  for (let index = lines.length - 1; index >= 0; index--) {
    const match = lines[index].match(/\/\/[#@]\s*sourceMappingURL=(.*?)\s*$/);
    if (match) return match[1].trim();
  }
  const blockMatch = content.match(/\/\*[#@]\s*sourceMappingURL=(.*?)\s*\*\//);
  return blockMatch ? blockMatch[1].trim() : null;
}

function parseDataUrl(url) {
  const comma = url.indexOf(',');
  if (comma === -1) return null;
  const header = url.slice(0, comma);
  if (!/^data:(application\/json)?(?:;[^,]*)?$/i.test(header)) return null;
  let payload = url.slice(comma + 1);
  if (/;base64/i.test(header)) {
    try {
      payload = Buffer.from(payload, 'base64').toString('utf8');
    } catch {
      return null;
    }
  } else {
    try {
      payload = decodeURIComponent(payload);
    } catch {
      return null;
    }
  }
  try {
    return JSON.parse(payload);
  } catch {
    return null;
  }
}

function loadSourceMap(rootDir, generatedFile, reference) {
  if (!reference || reference.startsWith('data:')) {
    return reference ? parseDataUrl(reference) : null;
  }
  const cleanRef = reference.split('?')[0].split('#')[0];
  if (!cleanRef) return null;
  if (/^[a-z][a-z0-9+.-]*:/i.test(cleanRef)) return null;
  const generatedDir = path.dirname(generatedFile);
  const resolved = path.normalize(path.join(rootDir, generatedDir, cleanRef));
  const rootPrefix = path.normalize(rootDir) + path.sep;
  if (resolved !== path.normalize(rootDir) && !resolved.startsWith(rootPrefix)) return null;
  if (!isRegularFile(resolved)) return null;
  try {
    return JSON.parse(fs.readFileSync(resolved, 'utf8'));
  } catch {
    return null;
  }
}

function resolveSource(mapObject, sourceIndex) {
  const sources = Array.isArray(mapObject.sources) ? mapObject.sources : [];
  const source = sources[sourceIndex];
  if (typeof source !== 'string') return null;
  const root = typeof mapObject.sourceRoot === 'string' ? mapObject.sourceRoot : '';
  if (/^[a-z][a-z0-9+.-]*:/i.test(root)) {
    try {
      return new URL(source, root).href;
    } catch {
      return root.replace(/\/$/, '') + '/' + source.replace(/^\//, '');
    }
  }
  const base = root.replace(/\/$/, '');
  if (!base) return source;
  if (source.startsWith('/')) return base + source;
  return base + '/' + source;
}

function locateMarkers(rootDir, generatedFile, content) {
  const mapReference = extractSourceMapComment(content);
  const mapObject = loadSourceMap(rootDir, generatedFile, mapReference);
  const sections = [];
  if (mapObject) {
    if (Array.isArray(mapObject.sections) && mapObject.sections.length) {
      for (const section of mapObject.sections) {
        if (!section || !section.offset) continue;
        const sectionMap = section.map || (typeof section.index === 'string'
          ? loadSourceMap(rootDir, generatedFile, section.index)
          : null);
        if (!sectionMap || typeof sectionMap.mappings !== 'string') continue;
        const lines = parseMappings(sectionMap.mappings);
        sections.push({
          offsetLine: section.offset.line || 0,
          offsetColumn: section.offset.column || 0,
          lines,
          map: sectionMap,
        });
      }
    } else if (typeof mapObject.mappings === 'string') {
      sections.push({ offsetLine: 0, offsetColumn: 0, lines: parseMappings(mapObject.mappings), map: mapObject });
    }
  }
  const locations = [];
  const marker = 'NOTIF_TRACE';
  const fileLines = content.split(/\r?\n/);
  fileLines.forEach((line, lineIndex) => {
    let searchFrom = 0;
    for (;;) {
      const found = line.indexOf(marker, searchFrom);
      if (found === -1) break;
      searchFrom = found + marker.length;
      const generatedLine = lineIndex;
      const generatedColumn = found;
      const entry = {
        file: generatedFile,
        line: lineIndex + 1,
        column: found + 1,
      };
      for (const section of sections) {
        const relativeLine = generatedLine - section.offsetLine;
        if (relativeLine < 0 || relativeLine >= section.lines.length) continue;
        const relativeColumn = generatedColumn - (relativeLine === 0 ? section.offsetColumn : 0);
        if (relativeColumn < 0) break;
        let chosen = null;
        for (const segment of section.lines[relativeLine]) {
          if (segment.generatedColumn <= relativeColumn) {
            if (!chosen || segment.generatedColumn >= chosen.generatedColumn) chosen = segment;
          }
        }
        if (chosen && chosen.sourceIndex !== undefined) {
          const source = resolveSource(section.map, chosen.sourceIndex);
          if (source !== null) {
            entry.source = source;
            entry.sourceLine = chosen.sourceLine + 1;
            entry.sourceColumn = chosen.sourceColumn + 1;
          }
        }
        break;
      }
      locations.push(entry);
    }
  });
  return locations;
}

/* ------------------------------------------------------------------ */
/* audit orchestration                                                 */
/* ------------------------------------------------------------------ */

export function audit(rootDir, manifest) {
  const root = path.resolve(rootDir);
  const entries = isObj(manifest) && isObj(manifest.entries) ? manifest.entries : {};
  const templates = isObj(manifest) && isObj(manifest.templates) ? manifest.templates : {};

  const missingMap = new Map();
  const integrityMap = new Map();
  const referenced = new Set();

  const addMissing = (owner, file) => {
    missingMap.set(owner + '\u0000' + file, { owner, file });
  };
  const addIntegrity = (owner, file, status) => {
    integrityMap.set(owner + '\u0000' + file, { owner, file, status });
  };

  const checkAsset = (owner, file, integrityText, needsDigest) => {
    const safe = safeAssetPath(file);
    if (safe === null) {
      addMissing(owner, file);
      return;
    }
    referenced.add(safe);
    const absolute = path.join(root, safe);
    const exists = isRegularFile(absolute);
    if (!exists) {
      addMissing(owner, safe);
      return;
    }
    const hasIntegrity = typeof integrityText === 'string' && integrityText.trim() !== '';
    const status = evaluateIntegrity(integrityText, absolute, true);
    if (status === 'mismatch') addIntegrity(owner, safe, 'mismatch');
    else if (needsDigest && status === 'required') addIntegrity(owner, safe, 'required');
    else if (!needsDigest && hasIntegrity && status === 'required') addIntegrity(owner, safe, 'required');
  };

  for (const [name, entry] of Object.entries(entries)) {
    const owner = 'entry:' + name;
    if (!isObj(entry) || typeof entry.file !== 'string') {
      addMissing(owner, isObj(entry) ? String(entry.file ?? '') : '');
      continue;
    }
    checkAsset(owner, entry.file, entry.integrity, true);
  }

  for (const [name, template] of Object.entries(templates)) {
    const owner = 'template:' + name;
    if (!isObj(template)) continue;
    const assets = Array.isArray(template.assets) ? template.assets : [];
    for (const asset of assets) {
      if (typeof asset === 'string') {
        checkAsset(owner, asset, undefined, false);
      } else if (isObj(asset) && typeof asset.file === 'string') {
        checkAsset(owner, asset.file, asset.integrity, false);
      }
    }
    const uses = Array.isArray(template.uses) ? template.uses : [];
    for (const target of uses) {
      if (typeof target === 'string' && !Object.prototype.hasOwnProperty.call(templates, target)) {
        addMissing(owner, 'template:' + target);
      }
    }
  }

  const missing = [...missingMap.values()].sort((a, b) =>
    compareCodeUnit(a.owner, b.owner) || compareCodeUnit(a.file, b.file));
  const integrity = [...integrityMap.values()].sort((a, b) =>
    compareCodeUnit(a.owner, b.owner) || compareCodeUnit(a.file, b.file));

  const allFiles = listFiles(root);
  const orphans = allFiles
    .filter(file => !file.endsWith('.map') && !referenced.has(file))
    .sort(compareCodeUnit);

  const cycles = findCycles(templates);

  const locations = [];
  for (const file of allFiles) {
    if (!file.endsWith('.js') && !file.endsWith('.mjs')) continue;
    const absolute = path.join(root, file);
    let content;
    try {
      content = fs.readFileSync(absolute, 'utf8');
    } catch {
      continue;
    }
    locations.push(...locateMarkers(root, file, content));
  }
  locations.sort((a, b) =>
    compareCodeUnit(a.file, b.file) || a.line - b.line || a.column - b.column);

  return { missing, integrity, orphans, cycles, locations };
}

/* ------------------------------------------------------------------ */
/* bench                                                               */
/* ------------------------------------------------------------------ */

function runBench() {
  const start = performance.now();
  const tempRoot = fs.mkdtempSync(path.join(process.env.TMPDIR || '/tmp', 'notifshield-'));
  try {
    const write = (relative, content) => {
      const target = path.join(tempRoot, relative);
      fs.mkdirSync(path.dirname(target), { recursive: true });
      fs.writeFileSync(target, content);
    };
    const goodBody = 'const mark = "NOTIF_TRACE";\n';
    const mapBody = JSON.stringify({
      version: 3,
      sourceRoot: 'drafts',
      sources: ['card.ts'],
      names: [],
      mappings: 'AAAA',
    });
    for (const name of ['a.js', 'b.js', 'c.js']) {
      write('dist/' + name, goodBody + '//# sourceMappingURL=' + name + '.map\n');
      write('dist/' + name + '.map', mapBody);
    }
    write('dist/loose.txt', 'retired');
    const integrity256 = crypto.createHash('sha256').update(goodBody).digest('base64');
    const manifest = {
      entries: {
        good: { file: 'dist/a.js', integrity: 'sha256-' + integrity256 },
        stale: { file: 'dist/b.js', integrity: 'sha256-' + integrity256 },
        gone: { file: 'dist/missing.js', integrity: 'sha256-' + integrity256 },
      },
      templates: {
        welcome: { assets: ['dist/c.js'], uses: ['notice'] },
        notice: { assets: [], uses: ['welcome'] },
      },
    };
    const cards = Array.from({ length: 7000 }, (_, index) => ({
      title: '通知 ' + index,
      body: index % 2 === 0
        ? '<p>你好<a href="/inbox">中心</a><iframe>x</iframe></p>'
        : '<p>普通文本 5 < 6 &amp; 7</p>',
      actions: [
        { url: index % 3 === 0 ? 'javascript:alert(1)' : '/inbox' },
        { deepLink: index % 2 === 0 ? 'https://127.0.0.1/x' : 'https://example.com/ok' },
      ],
      badge: { icon: '/icons/b.svg', badgeIcon: 'http://example.test/icon' },
      metadata: { constructor: 'reserved', state: 'published', nested: { __proto__: { x: 1 } } },
    }));
    const cleaned = clean({ channels: ['inbox', 'banner'], cards });
    const report = audit(tempRoot, manifest);
    return {
      cards: cards.length,
      removedKeys: cleaned.blocked.keys,
      removedUrls: cleaned.blocked.urls,
      orphans: report.orphans.length,
      mismatches: report.integrity.filter(item => item.status === 'mismatch').length,
      mapped: report.locations.length,
      elapsedSec: (performance.now() - start) / 1000,
    };
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
}

/* ------------------------------------------------------------------ */
/* CLI                                                                 */
/* ------------------------------------------------------------------ */

const readJson = file => JSON.parse(fs.readFileSync(file, 'utf8'));
const [command, first, second] = process.argv.slice(2);
try {
  let result;
  if (command === 'clean') {
    result = clean(readJson(first));
  } else if (command === 'audit') {
    result = audit(first, readJson(second));
  } else if (command === 'bench') {
    result = runBench();
  } else {
    throw new Error('expected clean, audit or bench');
  }
  console.log(JSON.stringify(result));
} catch (error) {
  console.log(JSON.stringify({ error: error.message }));
  process.exitCode = 1;
}
