import { isIP } from 'node:net';

export const list = value => Array.isArray(value) ? value : [];
export const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
export const reservedKey = name => ['__proto__', 'constructor', 'prototype'].includes(name.toLowerCase());

export function stripReserved(input) {
  let count = 0;
  const root = record(input) ? input : {};
  const queue = [root];
  for (const current of queue) {
    for (const key of Object.keys(current)) {
      if (reservedKey(key)) {
        delete current[key];
        count++;
      } else if (current[key] !== null && typeof current[key] === 'object') {
        queue.push(current[key]);
      }
    }
  }
  return { config: root, count };
}

const DOMAIN_LABEL = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const BLOCKED_DOMAIN_SUFFIX = /(?:^|\.)(?:localhost|local|internal|intranet|lan|home|onion|test-local|invalid)$/;

function ipv4Blocked(a, b, c, d) {
  return a === 0 || a === 10 || a === 127 || a >= 224
    || (a === 100 && b >= 64 && b <= 127)
    || (a === 169 && b === 254)
    || (a === 172 && b >= 16 && b <= 31)
    || (a === 192 && b === 168)
    || (a === 192 && b === 0 && (c === 0 || c === 2))
    || (a === 192 && b === 88 && c === 99)
    || (a === 198 && ([18, 19].includes(b) || (b === 51 && c === 100)))
    || (a === 203 && b === 0 && c === 113);
}

function parseIpv6Bytes(literal) {
  let value = literal.toLowerCase().replace(/^v6:/, '');
  const ipv4Tail = value.match(/(?:^|:)(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})$/);
  let v4 = null;
  if (ipv4Tail) {
    const parts = ipv4Tail[1].split('.').map(Number);
    if (parts.some(n => !Number.isInteger(n) || n < 0 || n > 255)) return null;
    v4 = parts;
    value = value.slice(0, value.length - ipv4Tail[1].length) + '0:0';
  }
  let groups;
  const compress = value.indexOf('::');
  if (compress !== -1) {
    const left = value.slice(0, compress).split(':').filter(Boolean);
    const right = value.slice(compress + 2).split(':').filter(Boolean);
    groups = [...left, ...right];
    const missing = 8 - groups.length;
    if (missing < 0) return null;
    groups = [...left, ...Array(missing).fill('0'), ...right];
  } else {
    groups = value.split(':');
  }
  if (groups.length !== 8 || groups.some(group => !/^[0-9a-f]{1,4}$/.test(group))) return null;
  const bytes = [];
  for (const group of groups.map(group => group.padStart(4, '0'))) {
    bytes.push(parseInt(group.slice(0, 2), 16), parseInt(group.slice(2, 4), 16));
  }
  if (v4) {
    bytes[12] = v4[0]; bytes[13] = v4[1]; bytes[14] = v4[2]; bytes[15] = v4[3];
  }
  return bytes;
}

function prefixMatches(bytes, prefix, bits) {
  const full = Math.floor(bits / 8);
  const rest = bits % 8;
  for (let i = 0; i < full; i++) if (bytes[i] !== prefix[i]) return false;
  if (rest && (bytes[full] >> (8 - rest)) !== (prefix[full] >> (8 - rest))) return false;
  return true;
}

function ipv6Blocked(bytes) {
  if (bytes.every((b, i) => b === (i === 15 ? 1 : 0))) return true; // ::1
  if (bytes.every(b => b === 0)) return true; // ::
  if (prefixMatches(bytes, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 255, 255], 96)) {
    return ipv4Blocked(bytes[12], bytes[13], bytes[14], bytes[15]); // ::ffff:a.b.c.d
  }
  if (prefixMatches(bytes, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0], 96)
    && (bytes[12] !== 0 || bytes[13] !== 0 || bytes[14] !== 0 || bytes[15] !== 0)) {
    return ipv4Blocked(bytes[12], bytes[13], bytes[14], bytes[15]); // ::a.b.c.d
  }
  if (prefixMatches(bytes, [0x01, 0, 0, 0, 0, 0, 0, 0], 64)) return true; // 100::/64
  if (prefixMatches(bytes, [0xfe, 0x80], 10)) return true; // fe80::/10 link-local
  if (prefixMatches(bytes, [0xfc, 0], 7)) return true; // fc00::/7 ULA
  if (bytes[0] === 0xff) return true; // ff00::/8 multicast
  if (bytes[0] === 0x20 && bytes[1] === 0x02) return true; // 2002::/16 6to4
  if (prefixMatches(bytes, [0x20, 0x01, 0x00, 0x00], 23)) return true; // 2001::/23
  if (prefixMatches(bytes, [0x20, 0x01, 0x0d, 0xb8], 32)) return true; // 2001:db8::/32
  if (prefixMatches(bytes, [0x3f, 0xff], 20)) return true; // 3fff::/20
  return !prefixMatches(bytes, [0x20, 0x00], 3); // only 2000::/3 global unicast
}

export function publicHost(hostname) {
  if (typeof hostname !== 'string' || hostname === '') return false;
  const host = hostname.toLowerCase().replace(/\.$/, '');
  if (host.startsWith('[')) {
    const literal = host.slice(1, host.endsWith(']') ? -1 : undefined);
    const bytes = parseIpv6Bytes(literal);
    return bytes ? !ipv6Blocked(bytes) : false;
  }
  if (isIP(host) === 4) {
    const [a, b, c, d] = host.split('.').map(Number);
    return !ipv4Blocked(a, b, c, d);
  }
  if (isIP(host) === 6) {
    const bytes = parseIpv6Bytes(host);
    return bytes ? !ipv6Blocked(bytes) : false;
  }
  // Non-canonical numeric IPv4 literals (octal/hex/single integer).
  if (/^[\d.]+$/.test(host) && /\d/.test(host)) {
    const labels = host.split('.');
    if (labels.length >= 1 && labels.length <= 4 && labels.every(label => /^[0-9a-fx]+$/i.test(label))) {
      const numbers = labels.map(label => {
        if (/^0x[0-9a-f]+$/i.test(label)) return parseInt(label, 16);
        if (/^0\d+$/.test(label)) return parseInt(label, 8);
        return Number(label);
      });
      if (numbers.length === 4 && numbers.every(n => Number.isInteger(n) && n >= 0 && n <= 255)) {
        return !ipv4Blocked(...numbers);
      }
      if (numbers.length === 1 && Number.isInteger(numbers[0]) && numbers[0] >= 0 && numbers[0] <= 0xffffffff) {
        return !ipv4Blocked((numbers[0] >>> 24) & 255, (numbers[0] >>> 16) & 255, (numbers[0] >>> 8) & 255, numbers[0] & 255);
      }
    }
  }
  const labels = host.split('.');
  if (host.length > 253 || labels.length < 2 || labels.some(label => !DOMAIN_LABEL.test(label))) return false;
  return !BLOCKED_DOMAIN_SUFFIX.test(host);
}

export function clearPath(raw) {
  let path = raw;
  for (let i = 0; i <= 6; i++) {
    if (path.includes('\\') || /[\u0000-\u0020\u007f]/.test(path)
      || path.startsWith('//') || path.split('/').includes('..')) return false;
    if (!/%[\da-f]{2}/i.test(path)) return true;
    try {
      path = decodeURIComponent(path);
    } catch {
      return false;
    }
  }
  return false;
}

function rawHostLiteral(hostPart) {
  if (typeof hostPart !== 'string') return '';
  if (hostPart.startsWith('[')) {
    const end = hostPart.indexOf(']');
    return end === -1 ? hostPart : hostPart.slice(0, end + 1);
  }
  return hostPart.split(':')[0];
}

export function publicUrl(raw, originOnly = false) {
  if (typeof raw !== 'string' || /[\u0000-\u0020\u007f\\]/.test(raw)) return null;
  const parts = /^https:\/\/([^/?#]+)([^?#]*)([?#].*)?$/i.exec(raw);
  if (!parts || /[@*%]/.test(parts[1]) || !clearPath(parts[2])) return null;
  if (originOnly && (parts[3] || !['', '/'].includes(parts[2]))) return null;
  try {
    const url = new URL(raw);
    if (url.protocol !== 'https:' || url.username || url.password) return null;
    if (!publicHost(rawHostLiteral(parts[1])) || !publicHost(url.hostname)) return null;
    return originOnly ? url.origin : raw;
  } catch {
    return null;
  }
}

/* ---------------- markup sanitizing ---------------- */

const TEXT_ESCAPE = text => text.replaceAll('<', '&lt;').replaceAll('>', '&gt;');
const ATTR_ESCAPE = value => String(value)
  .replaceAll('&', '&amp;').replaceAll('"', '&quot;')
  .replaceAll('<', '&lt;').replaceAll('>', '&gt;');

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©',
  reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”',
};

// Resolve character references before making safety decisions about URLs.
export function decodeEntities(value) {
  if (typeof value !== 'string') return '';
  return value.replace(/&(#x[0-9a-f]+|#\d+|[a-z][a-z0-9]+);?/gi, (whole, body) => {
    if (body[0] === '#') {
      const code = body[1].toLowerCase() === 'x' ? parseInt(body.slice(2), 16) : parseInt(body.slice(1), 10);
      if (Number.isFinite(code) && code >= 0 && code <= 0x10ffff) return String.fromCodePoint(code);
      return whole;
    }
    const named = NAMED_ENTITIES[body.toLowerCase()];
    return named === undefined ? whole : named;
  });
}

const ALLOWED_TAGS = new Set(['p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li',
  'blockquote', 'em', 'strong', 'i', 'b', 'a', 'img', 'br']);
const VOID_TAGS = new Set(['br', 'img']);
const DANGEROUS_TAGS = new Set(['script', 'style', 'iframe', 'object', 'template']);

function findCommentEnd(source, start) {
  const rest = source.slice(start + 4);
  const terminator = /-->|--!>|->/.exec(rest);
  return terminator ? start + 4 + terminator.index + terminator[0].length : source.length;
}

function parseTag(source, start) {
  let j = start + 1;
  let closing = false;
  if (source[j] === '/') { closing = true; j++; }
  const nameStart = j;
  while (j < source.length && /[a-z0-9]/i.test(source[j])) j++;
  const name = source.slice(nameStart, j).toLowerCase();
  if (!name) return null;
  const attributes = [];
  let closed = false;
  while (j < source.length) {
    const ch = source[j];
    if (ch === '>') { closed = true; j++; break; }
    if (/\s/.test(ch)) { j++; continue; }
    if (ch === '/') { j++; continue; }
    const attrStart = j;
    while (j < source.length && !/[\s=/>]/.test(source[j])) j++;
    const attrName = source.slice(attrStart, j).toLowerCase();
    let attrValue = '';
    while (j < source.length && /\s/.test(source[j])) j++;
    if (source[j] === '=') {
      j++;
      while (j < source.length && /\s/.test(source[j])) j++;
      if (source[j] === '"' || source[j] === "'") {
        const quote = source[j++];
        const valueStart = j;
        while (j < source.length && source[j] !== quote) j++;
        attrValue = source.slice(valueStart, j);
        if (source[j] === quote) j++;
      } else {
        const valueStart = j;
        while (j < source.length && !/[\s>]/.test(source[j])) j++;
        attrValue = source.slice(valueStart, j);
      }
    }
    if (attrName) attributes.push({ name: attrName, value: attrValue });
  }
  if (!closed) return null;
  return { name, closing, attributes, end: j };
}

function attribute(attributes, name) {
  for (const attr of attributes) if (attr.name === name) return attr.value;
  return null;
}

function safeHref(raw, allowAnchor) {
  if (typeof raw !== 'string') return null;
  const decoded = decodeEntities(raw).trim();
  if (!decoded || /[\u0000-\u001f\u007f\\]/.test(decoded)) return null;
  if (decoded[0] === '#') return allowAnchor ? decoded : null;
  if (/^https:\/\//i.test(decoded)) return publicUrl(decoded);
  if (decoded.startsWith('/') && !decoded.startsWith('//')) {
    const cut = decoded.search(/[?#]/);
    const path = cut === -1 ? decoded : decoded.slice(0, cut);
    const tail = cut === -1 ? '' : decoded.slice(cut);
    if (!clearPath(path)) return null;
    if (!/^\/[A-Za-z0-9._~!$&'()*+,;=:@%/-]*$/.test(path)) return null;
    if (/[\u0000-\u001f\u007f]/.test(tail)) return null;
    return decoded;
  }
  return null;
}

export function cleanMarkup(input) {
  if (typeof input !== 'string') return '';
  const source = input;
  let output = '';
  let i = 0;
  const stack = [];
  while (i < source.length) {
    const nextLt = source.indexOf('<', i);
    if (nextLt === -1) {
      output += TEXT_ESCAPE(source.slice(i));
      break;
    }
    if (nextLt > i) output += TEXT_ESCAPE(source.slice(i, nextLt));
    if (source.startsWith('<!--', nextLt)) {
      i = findCommentEnd(source, nextLt);
      continue;
    }
    const tag = parseTag(source, nextLt);
    if (!tag) {
      output += '&lt;';
      i = nextLt + 1;
      continue;
    }
    i = tag.end;
    const { name, closing, attributes } = tag;
    if (DANGEROUS_TAGS.has(name)) {
      const closer = new RegExp(`</${name}\\b[^>]*>`, 'ig');
      closer.lastIndex = i;
      const endMatch = closer.exec(source);
      i = endMatch ? endMatch.index + endMatch[0].length : source.length;
      continue;
    }
    if (closing) {
      if (ALLOWED_TAGS.has(name) && stack[stack.length - 1] === name) {
        stack.pop();
        output += `</${name}>`;
      } else if (ALLOWED_TAGS.has(name)) {
        const depth = stack.lastIndexOf(name);
        if (depth !== -1) {
          while (stack.length > depth) output += `</${stack.pop()}>`;
        }
      }
      continue;
    }
    if (!ALLOWED_TAGS.has(name)) {
      // Unknown container: drop the tag but keep its text and allowed children.
      continue;
    }
    if (name === 'img') {
      const src = safeHref(attribute(attributes, 'src'), false);
      if (!src) continue; // No legal address: remove the whole tag.
      let rendered = `<img src="${ATTR_ESCAPE(src)}"`;
      const alt = attribute(attributes, 'alt');
      if (alt != null) rendered += ` alt="${ATTR_ESCAPE(alt)}"`;
      const title = attribute(attributes, 'title');
      if (title != null) rendered += ` title="${ATTR_ESCAPE(title)}"`;
      output += `${rendered}>`;
      continue;
    }
    if (name === 'a') {
      const href = safeHref(attribute(attributes, 'href'), true);
      if (!href) continue; // Unsafe link: keep inner text as ordinary text.
      let rendered = `<a href="${ATTR_ESCAPE(href)}"`;
      const title = attribute(attributes, 'title');
      if (title != null) rendered += ` title="${ATTR_ESCAPE(title)}"`;
      output += `${rendered}>`;
      stack.push('a');
      continue;
    }
    let rendered = `<${name}`;
    const title = attribute(attributes, 'title');
    if (title != null) rendered += ` title="${ATTR_ESCAPE(title)}"`;
    output += `${rendered}>`;
    if (!VOID_TAGS.has(name)) stack.push(name);
  }
  return output;
}

/* ---------------- style cleaning ---------------- */

const COLOR_NAMES = new Set([
  'aliceblue', 'antiquewhite', 'aqua', 'aquamarine', 'azure', 'beige', 'bisque', 'black',
  'blanchedalmond', 'blue', 'blueviolet', 'brown', 'burlywood', 'cadetblue', 'chartreuse',
  'chocolate', 'coral', 'cornflowerblue', 'cornsilk', 'crimson', 'cyan', 'darkblue',
  'darkcyan', 'darkgoldenrod', 'darkgray', 'darkgreen', 'darkgrey', 'darkkhaki',
  'darkmagenta', 'darkolivegreen', 'darkorange', 'darkorchid', 'darkred', 'darksalmon',
  'darkseagreen', 'darkslateblue', 'darkslategray', 'darkslategrey', 'darkturquoise',
  'darkviolet', 'deeppink', 'deepskyblue', 'dimgray', 'dimgrey', 'dodgerblue', 'firebrick',
  'floralwhite', 'forestgreen', 'fuchsia', 'gainsboro', 'ghostwhite', 'gold', 'goldenrod',
  'gray', 'green', 'greenyellow', 'grey', 'honeydew', 'hotpink', 'indianred', 'indigo',
  'ivory', 'khaki', 'lavender', 'lavenderblush', 'lawngreen', 'lemonchiffon', 'lightblue',
  'lightcoral', 'lightcyan', 'lightgoldenrodyellow', 'lightgray', 'lightgreen', 'lightgrey',
  'lightpink', 'lightsalmon', 'lightseagreen', 'lightskyblue', 'lightslategray',
  'lightslategrey', 'lightsteelblue', 'lightyellow', 'lime', 'limegreen', 'linen',
  'magenta', 'maroon', 'mediumaquamarine', 'mediumblue', 'mediumorchid', 'mediumpurple',
  'mediumseagreen', 'mediumslateblue', 'mediumspringgreen', 'mediumturquoise',
  'mediumvioletred', 'midnightblue', 'mintcream', 'mistyrose', 'moccasin', 'navajowhite',
  'navy', 'oldlace', 'olive', 'olivedrab', 'orange', 'orangered', 'orchid', 'palegoldenrod',
  'palegreen', 'paleturquoise', 'palevioletred', 'papayawhip', 'peachpuff', 'peru', 'pink',
  'plum', 'powderblue', 'purple', 'rebeccapurple', 'red', 'rosybrown', 'royalblue',
  'saddlebrown', 'salmon', 'sandybrown', 'seagreen', 'seashell', 'sienna', 'silver',
  'skyblue', 'slateblue', 'slategray', 'slategrey', 'snow', 'springgreen', 'steelblue',
  'tan', 'teal', 'thistle', 'tomato', 'turquoise', 'violet', 'wheat', 'white', 'whitesmoke',
  'yellow', 'yellowgreen', 'transparent',
]);

const HEX_COLOR = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i;
const FONT_WEIGHT = /^(?:normal|bold|lighter|bolder|[1-9]\d{0,2}|1000)$/i;
const FONT_STYLE = /^(?:normal|italic|oblique)$/i;
const TEXT_ALIGN = new Set(['left', 'center', 'right', 'justify']);
const FONT_FAMILY = /^(?:"[^"]{1,64}"|'[^']{1,64}'|[A-Za-z][A-Za-z0-9_-]*(?:\s+[A-Za-z][A-Za-z0-9_-]*)*)(?:\s*,\s*(?:"[^"]{1,64}"|'[^']{1,64}'|[A-Za-z][A-Za-z0-9_-]*(?:\s+[A-Za-z][A-Za-z0-9_-]*)*))*$/;

function validateStyleValue(property, value) {
  const normalized = value.trim().replace(/\s+/g, ' ');
  if (property === 'color' || property === 'background-color') {
    if (HEX_COLOR.test(normalized)) return normalized.toLowerCase();
    const name = normalized.toLowerCase();
    return COLOR_NAMES.has(name) ? name : null;
  }
  if (property === 'font-weight') {
    return FONT_WEIGHT.test(normalized) ? normalized.toLowerCase() : null;
  }
  if (property === 'font-style') {
    return FONT_STYLE.test(normalized) ? normalized.toLowerCase() : null;
  }
  if (property === 'font-family') {
    if (!FONT_FAMILY.test(normalized)) return null;
    return normalized.replace(/\s*,\s*/g, ', ');
  }
  if (property === 'text-align') {
    const aligned = normalized.toLowerCase();
    return TEXT_ALIGN.has(aligned) ? aligned : null;
  }
  return null;
}

export function cleanStyle(input) {
  if (typeof input !== 'string') return '';
  const declarations = new Map();
  for (const chunk of input.split(';')) {
    const match = /^\s*([a-z][a-z-]*)\s*:\s*(.+?)\s*$/is.exec(chunk);
    if (!match) continue;
    const property = match[1].toLowerCase();
    const canonical = validateStyleValue(property, match[2]);
    if (canonical == null) continue;
    declarations.set(property, canonical); // Last legal value wins; first-seen order stays.
  }
  return [...declarations].map(([property, value]) => `${property}: ${value}`).join('; ');
}
