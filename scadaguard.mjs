import { readFileSync, readdirSync, lstatSync, statSync } from 'node:fs';
import { join, dirname, posix } from 'node:path';
import { createHash } from 'node:crypto';

const readJson = file => JSON.parse(readFileSync(file, 'utf8'));
const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

const DANGEROUS_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const HAS_CONTROL = /\p{Cc}|\p{Cf}/u;
const hasControl = value => HAS_CONTROL.test(value);

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  tab: '\t', newline: '\n', colon: ':', sol: '/', bsol: '\\', quest: '?',
  num: '#', lpar: '(', rpar: ')', semi: ';', equals: '=', comma: ',',
  period: '.', lowbar: '_', hyphen: '-', dash: '-', plus: '+', commat: '@',
};

function fromCodepoint(value) {
  if (!Number.isInteger(value) || value < 0 || value > 0x10ffff) return null;
  if (value >= 0xd800 && value <= 0xdfff) return null;
  if (value === 0) return null;
  return String.fromCodePoint(value);
}

function decodeEntitiesOnce(value) {
  return value.replace(/&(?:#(\d{1,7})|#x([0-9a-fA-F]{1,6})|([A-Za-z][A-Za-z0-9]{0,30}))(;?)/g,
    (match, dec, hex, name) => {
      let out = null;
      if (dec !== undefined) out = fromCodepoint(parseInt(dec, 10));
      else if (hex !== undefined) out = fromCodepoint(parseInt(hex, 16));
      else if (name !== undefined) out = NAMED_ENTITIES[name.toLowerCase()] ?? null;
      return out === null ? match : out;
    });
}

function decodeEntitiesDeep(value) {
  let current = String(value);
  for (let depth = 0; depth < 12; depth++) {
    const next = decodeEntitiesOnce(current);
    if (next === current) break;
    current = next;
  }
  return current;
}

function percentDecode(value) {
  return value.replace(/%([0-9a-fA-F]{2})/g, (match, hex) => {
    const code = parseInt(hex, 16);
    return code < 128 ? String.fromCharCode(code) : match;
  });
}

function parseIPv4Strict(text) {
  if (typeof text !== 'string') return null;
  const match = /^(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})$/.exec(text);
  if (!match) return null;
  const octets = match.slice(1).map(Number);
  return octets.some(octet => octet > 255) ? null : octets;
}

function isPublicIPv4(octets) {
  if (!Array.isArray(octets) || octets.length !== 4) return false;
  if (octets.some(octet => !Number.isInteger(octet) || octet < 0 || octet > 255)) return false;
  const [a, b, c] = octets;
  if (a === 0 || a === 10 || a === 127) return false;
  if (a === 169 && b === 254) return false;
  if (a === 172 && b >= 16 && b <= 31) return false;
  if (a === 100 && b >= 64 && b <= 127) return false;
  if (a === 192 && b === 168) return false;
  if (a === 198 && (b === 18 || b === 19)) return false;
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return false;
  if (a === 192 && b === 88 && c === 99) return false;
  if (a === 198 && b === 51 && c === 100) return false;
  if (a === 203 && b === 0 && c === 113) return false;
  if (a >= 224) return false;
  return true;
}

function ipv4FromHextets(high, low) {
  return [(high >> 8) & 0xff, high & 0xff, (low >> 8) & 0xff, low & 0xff];
}

function parseIPv6(text) {
  if (typeof text !== 'string' || !text) return null;
  const host = text.toLowerCase();
  if (!/^[0-9a-f:.]+$/.test(host)) return null;
  if (host.indexOf('::') !== host.lastIndexOf('::')) return null;
  const split = host.indexOf('::');
  const leftText = split === -1 ? host : host.slice(0, split);
  const rightText = split === -1 ? '' : host.slice(split + 2);
  const parseSide = side => {
    if (!side) return [];
    const parts = side.split(':');
    const out = [];
    for (let index = 0; index < parts.length; index++) {
      const part = parts[index];
      if (!part) return null;
      if (part.includes('.')) {
        if (index !== parts.length - 1) return null;
        const ipv4 = parseIPv4Strict(part);
        if (!ipv4) return null;
        out.push((ipv4[0] << 8) | ipv4[1], (ipv4[2] << 8) | ipv4[3]);
      } else if (/^[0-9a-f]{1,4}$/.test(part)) {
        out.push(parseInt(part, 16));
      } else return null;
    }
    return out;
  };
  const left = parseSide(leftText);
  const right = parseSide(rightText);
  if (!left || !right) return null;
  if (split === -1) return left.length === 8 ? left : null;
  const missing = 8 - left.length - right.length;
  if (missing < 1) return null;
  return [...left, ...Array(missing).fill(0), ...right];
}

function isPublicIPv6(text) {
  const parts = parseIPv6(text);
  if (!parts) return false;
  const [a, b, c, d] = parts;
  if (parts.every(part => part === 0)) return false;
  if (a === 0 && b === 0 && c === 0 && d === 0 && parts[4] === 0 && parts[5] === 0xffff) {
    return isPublicIPv4(ipv4FromHextets(parts[6], parts[7]));
  }
  if (a === 0x64 && b === 0xff9b && c === 0 && d === 0 && parts[4] === 0 && parts[5] === 0) {
    return isPublicIPv4(ipv4FromHextets(parts[6], parts[7]));
  }
  if (a === 0x2002) return isPublicIPv4(ipv4FromHextets(parts[1], parts[2]));
  if (a === 0x2001 && b === 0) {
    return isPublicIPv4(ipv4FromHextets(parts[4], parts[5])) && isPublicIPv4(ipv4FromHextets(parts[6], parts[7]));
  }
  if (a === 0 && b === 0 && c === 0 && d === 0 && parts[4] === 0 && parts[5] === 0 && parts[6] === 0) return false;
  if ((a & 0xfe00) === 0xfc00) return false;
  if ((a & 0xffc0) === 0xfe80 || (a & 0xffc0) === 0xfec0) return false;
  if (a >= 0xff00) return false;
  if (a === 0x2001 && b === 0x0db8) return false;
  if (a === 0x2001 && b <= 0x00ff) return false;
  return true;
}

const LOCAL_SUFFIXES = new Set(['localhost', 'local', 'localdomain', 'lan', 'home', 'internal', 'intranet', 'corp', 'invalid', 'example', 'onion']);

function rawAuthorityHost(raw) {
  let authority = raw.replace(/^[A-Za-z][A-Za-z0-9+.-]*:/, '').replace(/^\/+/, '');
  const end = authority.search(/[/?#]/);
  if (end !== -1) authority = authority.slice(0, end);
  const at = authority.lastIndexOf('@');
  if (at !== -1) authority = authority.slice(at + 1);
  if (authority.startsWith('[')) {
    const close = authority.indexOf(']');
    return close === -1 ? '' : authority.slice(1, close);
  }
  const colon = authority.lastIndexOf(':');
  return colon === -1 ? authority : authority.slice(0, colon);
}

function validPublicHost(canonicalHost, rawHost) {
  if (!canonicalHost) return false;
  const lower = canonicalHost.toLowerCase();
  const bare = lower.startsWith('[') && lower.endsWith(']') ? lower.slice(1, -1) : lower;
  const IPv4_LITERAL = /^[0-9a-fx.+-]+$/i;
  const rawLower = String(rawHost ?? '').toLowerCase();
  if (rawLower) {
    if (rawLower.startsWith('[') || parseIPv6(rawLower)) {
      const literal = rawLower.startsWith('[') ? rawLower.slice(1, rawLower.indexOf(']')) : rawLower;
      if (!isPublicIPv6(literal)) return false;
    } else if (IPv4_LITERAL.test(rawLower) && (rawLower.includes('.') || /^0x/.test(rawLower))) {
      const octets = parseIPv4Strict(rawLower);
      if (!octets || !isPublicIPv4(octets)) return false;
    } else if (parseIPv6(bare) || bare.includes(':')) {
      return false;
    }
  }
  if (parseIPv6(bare)) {
    if (!isPublicIPv6(bare)) return false;
    return true;
  }
  const labels = bare.replace(/\.$/, '').split('.');
  if (labels.length < 2) return false;
  for (const label of labels) {
    if (!label || !/^[a-z0-9-]+$/i.test(label)) return false;
  }
  const whole = labels.join('.');
  const last = labels[labels.length - 1];
  if (LOCAL_SUFFIXES.has(whole) || LOCAL_SUFFIXES.has(last)) return false;
  return true;
}

function rawPathOf(raw) {
  const authority = raw.replace(/^[A-Za-z][A-Za-z0-9+.-]*:/, '').replace(/^\/+/, '');
  const slash = authority.indexOf('/');
  if (slash === -1) return '';
  const rest = authority.slice(slash);
  const end = rest.search(/[?#]/);
  return end === -1 ? rest : rest.slice(0, end);
}

function unsafePath(path) {
  if (hasControl(path)) return true;
  if (path.includes('\\') || path.includes('//')) return true;
  for (const raw of path.split('/')) {
    const segment = raw.toLowerCase();
    if (segment === '.' || segment === '..') return true;
    if (segment.startsWith('../') || segment.startsWith('./')) return true;
    if (segment.startsWith('..;') || segment.startsWith('.;')) return true;
  }
  return false;
}

function safePath(path) {
  if (typeof path !== 'string' || !path.startsWith('/')) return false;
  let current = path;
  for (let depth = 0; depth < 9; depth++) {
    if (unsafePath(current)) return false;
    const next = percentDecode(current);
    if (next === current) return true;
    current = next;
  }
  return !unsafePath(current);
}

function validPublicHttps(value) {
  if (typeof value !== 'string' || !value || hasControl(value)) return false;
  let url;
  try { url = new URL(value); } catch { return false; }
  if (url.protocol !== 'https:' || url.username || url.password) return false;
  if (!validPublicHost(url.hostname, rawAuthorityHost(value))) return false;
  const rawPath = rawPathOf(value);
  if (rawPath && !safePath(rawPath)) return false;
  return safePath(url.pathname);
}

function validInternalPath(value) {
  if (typeof value !== 'string' || !value || hasControl(value)) return false;
  if (!value.startsWith('/') || value.startsWith('//')) return false;
  const path = value.replace(/[?#][\s\S]*$/, '');
  if (!path || path === '/') return true;
  return safePath(path);
}

function validEndpoint(value, allowInternal) {
  if (validPublicHttps(value)) return true;
  return Boolean(allowInternal) && validInternalPath(value);
}

function escUrl(value) {
  if (typeof value !== 'string' || !value) return null;
  if (hasControl(value)) return null;
  const decoded = decodeEntitiesDeep(value);
  if (hasControl(decoded)) return null;
  if (validEndpoint(decoded, true)) return decoded;
  const trimmed = decoded.trim();
  if (trimmed !== decoded && !hasControl(trimmed) && validEndpoint(trimmed, true)) return trimmed;
  return null;
}

const ALLOWED_ELEMENTS = new Set([
  'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'br', 'hr',
  'strong', 'b', 'em', 'i', 'u', 's', 'del', 'ins', 'mark', 'small',
  'span', 'div', 'section', 'article', 'header', 'footer', 'main',
  'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'table', 'thead', 'tbody', 'tfoot', 'caption', 'tr', 'th', 'td', 'colgroup', 'col',
  'img', 'a', 'code', 'blockquote', 'pre', 'abbr', 'sup', 'sub',
]);
const VOID_ELEMENTS = new Set(['br', 'hr', 'img', 'col']);
const RAW_ELEMENTS = new Set(['script', 'style', 'textarea']);
const ALWAYS_DROP = new Set([
  'script', 'style', 'iframe', 'frame', 'frameset', 'object', 'embed', 'applet',
  'link', 'base', 'meta', 'noscript', 'template', 'svg', 'math', 'title',
  'form', 'input', 'button', 'select', 'option', 'textarea', 'source',
  'audio', 'video', 'canvas', 'picture', 'map', 'area', 'dialog',
]);
const GLOBAL_ATTRS = new Set(['class', 'dir', 'lang', 'title']);
const ELEMENT_ATTRS = {
  a: new Set(['href']),
  img: new Set(['src', 'alt', 'width', 'height']),
  th: new Set(['colspan', 'rowspan', 'scope']),
  td: new Set(['colspan', 'rowspan']),
};
const URL_ATTRS = new Set(['href', 'src']);

const isElementAllowed = name => ALLOWED_ELEMENTS.has(name);
const isAlwaysDropped = name => ALWAYS_DROP.has(name);

function parseTagAttributes(text) {
  const attrs = [];
  const length = text.length;
  let index = 0;
  while (index < length) {
    while (index < length && /[\s/]/.test(text[index])) index++;
    if (index >= length) break;
    const nameStart = index;
    while (index < length && !/[\s=/>]/.test(text[index])) index++;
    const name = text.slice(nameStart, index).toLowerCase();
    if (!name) { index++; continue; }
    while (index < length && /\s/.test(text[index])) index++;
    let value = null;
    if (text[index] === '=') {
      index++;
      while (index < length && /\s/.test(text[index])) index++;
      if (text[index] === '"' || text[index] === "'") {
        const quote = text[index];
        index++;
        const end = text.indexOf(quote, index);
        if (end === -1) { value = text.slice(index); index = length; }
        else { value = text.slice(index, end); index = end + 1; }
      } else {
        const valStart = index;
        while (index < length && !/[\s>]/.test(text[index])) index++;
        value = text.slice(valStart, index);
      }
    }
    attrs.push(name, value);
  }
  return attrs;
}

function findTagEnd(html, index, tagName) {
  let cursor = index;
  while (cursor < html.length) {
    const ch = html[cursor];
    if (ch === '"' || ch === "'") {
      const end = html.indexOf(ch, cursor + 1);
      if (end === -1) return -1;
      cursor = end + 1;
      continue;
    }
    if (ch === '>') return cursor;
    cursor++;
  }
  return -1;
}

function safeAttributeValue(name, raw) {
  if (raw === null) return '';
  const decoded = decodeEntitiesDeep(raw);
  if (name === 'class') {
    if (hasControl(decoded) || /["'<>`]/.test(decoded)) return null;
    return decoded;
  }
  if (URL_ATTRS.has(name)) {
    if (hasControl(decoded)) return null;
    return escUrl(decoded.trim());
  }
  if (name === 'scope') {
    const value = decoded.trim().toLowerCase();
    return value === 'row' || value === 'col' ? value : null;
  }
  if (name === 'width' || name === 'height' || name === 'colspan' || name === 'rowspan') {
    const value = decoded.trim();
    return /^[0-9]{1,5}$/.test(value) ? value : null;
  }
  if (/[\u0000-\u001f\u007f]/.test(decoded)) return null;
  return decoded;
}

function escapeText(value) {
  let out = '';
  let index = 0;
  while (index < value.length) {
    const amp = value.indexOf('&', index);
    if (amp === -1) { out += escapeHtml(value.slice(index)); break; }
    out += escapeHtml(value.slice(index, amp));
    const reference = /^&(?:#(\d{1,7})|#x([0-9a-fA-F]{1,6})|([A-Za-z][A-Za-z0-9]{0,30}))(;?)/.exec(value.slice(amp));
    if (!reference) { out += '&amp;'; index = amp + 1; continue; }
    let decoded = null;
    if (reference[1] !== undefined) decoded = fromCodepoint(parseInt(reference[1], 10));
    else if (reference[2] !== undefined) decoded = fromCodepoint(parseInt(reference[2], 16));
    else decoded = NAMED_ENTITIES[reference[3].toLowerCase()] ?? null;
    if (decoded === null || HAS_CONTROL.test(decoded)) { out += '&amp;'; index = amp + 1; continue; }
    out += escapeHtml(decoded);
    index = amp + reference[0].length;
  }
  return out;
}

function sanitizeHtml(input) {
  if (typeof input !== 'string') return null;
  let html = input;
  let output = '';
  let index = 0;

  while (index < html.length) {
    const open = html.indexOf('<', index);
    if (open === -1) { output += escapeText(html.slice(index)); break; }
    output += escapeText(html.slice(index, open));

    if (html.startsWith('<!--', open)) {
      const end = html.indexOf('-->', open + 4);
      index = end === -1 ? html.length : end + 3;
      continue;
    }
    if (html.startsWith('<![CDATA[', open)) {
      const end = html.indexOf(']]>', open + 9);
      index = end === -1 ? html.length : end + 3;
      continue;
    }
    if (html.startsWith('<!', open)) {
      const end = html.indexOf('>', open + 2);
      index = end === -1 ? html.length : end + 1;
      continue;
    }
    if (html.startsWith('<?', open)) {
      const end = html.indexOf('>', open + 2);
      index = end === -1 ? html.length : end + 1;
      continue;
    }

    if (html[open + 1] === '/') {
      const match = /^<\/[A-Za-z][A-Za-z0-9-]*\s*>/ .exec(html.slice(open));
      if (match) {
        const name = match[0].slice(2, -1).trim().toLowerCase();
        if (isElementAllowed(name)) output += '</' + name + '>';
        index = open + match[0].length;
      } else {
        const end = findTagEnd(html, open + 1, null);
        if (end === -1) { index = html.length; } else index = end + 1;
      }
      continue;
    }

    const nameMatch = /^<([A-Za-z][A-Za-z0-9-]*)/.exec(html.slice(open));
    if (!nameMatch) {
      output += '&lt;';
      index = open + 1;
      continue;
    }
    const name = nameMatch[1].toLowerCase();
    const nameEnd = open + nameMatch[0].length;

    if (RAW_ELEMENTS.has(name)) {
      const close = html.toLowerCase().indexOf('</' + name, nameEnd);
      const end = close === -1 ? html.length : (html.indexOf('>', close) === -1 ? html.length : html.indexOf('>', close) + 1);
      index = end;
      continue;
    }

    const end = findTagEnd(html, nameEnd, name);
    if (end === -1) { index = html.length; break; }
    const rawAttrs = html.slice(nameEnd, end);
    index = end + 1;

    const attrs = parseTagAttributes(rawAttrs);
    const rendered = [];
    for (let i = 0; i < attrs.length; i += 2) {
      const attrName = attrs[i];
      const attrValue = attrs[i + 1];
      if (attrName.startsWith('on')) continue;
      if (attrName === 'style' || attrName === 'srcset' || attrName === 'formaction') continue;
      if (attrName === '__proto__' || attrName === 'constructor') continue;
      const allowed = GLOBAL_ATTRS.has(attrName)
        || Boolean(ELEMENT_ATTRS[name]) && ELEMENT_ATTRS[name].has(attrName);
      if (!allowed) continue;
      const value = safeAttributeValue(attrName, attrValue);
      if (value === null) continue;
      rendered.push(' ' + attrName + '="' + value.replace(/"/g, '&quot;') + '"');
    }

    if (isAlwaysDropped(name)) {
      if (!VOID_ELEMENTS.has(name) && !RAW_ELEMENTS.has(name)) {
        const close = html.toLowerCase().indexOf('</' + name, index);
        if (close !== -1) {
          const closeEnd = html.indexOf('>', close);
          index = closeEnd === -1 ? html.length : closeEnd + 1;
        } else index = html.length;
      }
      continue;
    }

    if (!isElementAllowed(name)) continue;
    output += '<' + name + rendered.join('') + '>';
    if (VOID_ELEMENTS.has(name)) continue;
  }
  return output;
}

function stripCssComments(value) {
  return value.replace(/\/\*[\s\S]*?\*\//g, ' ');
}

function decodeCssEscapes(value) {
  return value.replace(/\\([0-9a-fA-F]{1,6})[ \t\r\n\f]?/g, (match, hex) => {
    const code = parseInt(hex, 16);
    return code === 0 ? '' : fromCodepoint(code) ?? '';
  }).replace(/\\([^0-9a-fA-F\r\n\f])/g, '$1');
}

function cssBalanced(value) {
  let depth = 0;
  let quote = null;
  for (let index = 0; index < value.length; index++) {
    const ch = value[index];
    if (quote) {
      if (ch === '\\') { index++; continue; }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; continue; }
    if (ch === '(') depth++;
    else if (ch === ')') { depth--; if (depth < 0) return false; }
  }
  return depth === 0 && quote === null;
}

const cssColorsRaw = [
  'currentColor', 'transparent',
  'aliceblue', 'antiquewhite', 'aqua', 'aquamarine', 'azure', 'beige', 'bisque', 'black',
  'blanchedalmond', 'blue', 'blueviolet', 'brown', 'burlywood', 'cadetblue', 'chartreuse',
  'chocolate', 'coral', 'cornflowerblue', 'cornsilk', 'crimson', 'cyan', 'darkblue', 'darkcyan',
  'darkgoldenrod', 'darkgray', 'darkgreen', 'darkgrey', 'darkkhaki', 'darkmagenta',
  'darkolivegreen', 'darkorange', 'darkorchid', 'darkred', 'darksalmon', 'darkseagreen',
  'darkslateblue', 'darkslategray', 'darkslategrey', 'darkturquoise', 'darkviolet',
  'deeppink', 'deepskyblue', 'dimgray', 'dimgrey', 'dodgerblue', 'firebrick', 'floralwhite',
  'forestgreen', 'fuchsia', 'gainsboro', 'ghostwhite', 'gold', 'goldenrod', 'gray', 'green',
  'greenyellow', 'grey', 'honeydew', 'hotpink', 'indianred', 'indigo', 'ivory', 'khaki',
  'lavender', 'lavenderblush', 'lawngreen', 'lemonchiffon', 'lightblue', 'lightcoral',
  'lightcyan', 'lightgoldenrodyellow', 'lightgray', 'lightgreen', 'lightgrey', 'lightpink',
  'lightsalmon', 'lightseagreen', 'lightskyblue', 'lightslategray', 'lightslategrey',
  'lightsteelblue', 'lightyellow', 'lime', 'limegreen', 'linen', 'magenta', 'maroon',
  'mediumaquamarine', 'mediumblue', 'mediumorchid', 'mediumpurple', 'mediumseagreen',
  'mediumslateblue', 'mediumspringgreen', 'mediumturquoise', 'mediumvioletred',
  'midnightblue', 'mintcream', 'mistyrose', 'moccasin', 'navajowhite', 'navy', 'oldlace',
  'olive', 'olivedrab', 'orange', 'orangered', 'orchid', 'palegoldenrod', 'palegreen',
  'paleturquoise', 'palevioletred', 'papayawhip', 'peachpuff', 'peru', 'pink', 'plum',
  'powderblue', 'purple', 'rebeccapurple', 'red', 'rosybrown', 'royalblue', 'saddlebrown',
  'salmon', 'sandybrown', 'seagreen', 'seashell', 'sienna', 'silver', 'skyblue',
  'slateblue', 'slategray', 'slategrey', 'snow', 'springgreen', 'steelblue', 'tan', 'teal',
  'thistle', 'tomato', 'turquoise', 'violet', 'wheat', 'white', 'whitesmoke', 'yellow',
  'yellowgreen',
];
const CSS_COLORS = new Set(cssColorsRaw);

const cssNumber = '[+-]?(?:\\d+(?:\\.\\d+)?|\\.\\d+)(?:e[+-]?\\d+)?';
const cssNum = new RegExp('^' + cssNumber + '$', 'i');
const cssDimension = new RegExp('^' + cssNumber + '(?:px|pt|pc|em|rem|ex|ch|vw|vh|vmin|vmax|cm|mm|in|q|deg|grad|rad|turn|s|ms|%)$', 'i');
const cssPercentage = new RegExp('^' + cssNumber + '%$', 'i');

function isCssNumber(token) {
  return cssNum.test(token) || cssDimension.test(token) || cssPercentage.test(token);
}

function validCssFunction(name, argument) {
  const lower = name.toLowerCase();
  if (lower === 'rgb' || lower === 'rgba' || lower === 'hsl' || lower === 'hsla') {
    return /^[0-9a-z#.,%+\-/ \t]+$/.test(argument) && !/[()"'\\<>@!]/.test(argument);
  }
  if (lower === 'min' || lower === 'max' || lower === 'clamp') {
    return argument.split(',').every(part => isCssNumber(part.trim()));
  }
  if (lower === 'var') {
    return /^--[A-Za-z0-9_-]+(?:,\s*[0-9A-Za-z#.%+\-/ \t]+)?$/.test(argument.trim());
  }
  if (lower === 'calc') {
    return /^[0-9A-Za-z#.%+\-*/() \t]+$/.test(argument);
  }
  if (TRANSFORM_FUNCTIONS.has(lower)) {
    return argument.split(',').every(part => isCssMeasurement(part.trim()));
  }
  if (lower === 'cubic-bezier') {
    return argument.split(',').every(part => /^[0-9.+-]+$/.test(part.trim()));
  }
  if (lower === 'steps') {
    return /^(?:[0-9]+|[A-Za-z-]+)$/.test(argument.trim());
  }
  return false;
}

const TRANSFORM_FUNCTIONS = new Set([
  'rotate', 'rotatex', 'rotatey', 'rotatez', 'rotate3d',
  'scale', 'scalex', 'scaley', 'scalez', 'scale3d',
  'translate', 'translatex', 'translatey', 'translatez', 'translate3d',
  'skew', 'skewx', 'skewy', 'matrix', 'matrix3d', 'perspective',
]);

function isCssMeasurement(text) {
  if (!text) return false;
  const tokens = text.split(/\s+/);
  return tokens.every(token => isCssNumber(token));
}

const FUNCTION_TOKEN = /([A-Za-z_-][A-Za-z0-9_-]*)\s*\(/y;

function decodeCssDeep(value) {
  let current = decodeCssEscapes(value);
  for (let depth = 0; depth < 6; depth++) {
    const next = decodeCssEscapes(current);
    if (next === current) break;
    current = next;
  }
  return current;
}

function readFunction(value, start) {
  FUNCTION_TOKEN.lastIndex = start;
  const match = FUNCTION_TOKEN.exec(value);
  if (!match || match.index !== start) return null;
  const name = match[1];
  let cursor = start + match[0].length;
  let depth = 1;
  let argument = '';
  while (cursor < value.length) {
    const ch = value[cursor];
    if (ch === '(') depth++;
    else if (ch === ')') {
      depth--;
      if (depth === 0) return { name, argument, end: cursor + 1 };
    }
    argument += ch;
    cursor++;
  }
  return null;
}

function validCssValue(value) {
  const decoded = decodeCssDeep(value).replace(/\s+/g, ' ').trim();
  if (!decoded || !cssBalanced(decoded)) return null;
  if (/[\\<>{};"'`]/.test(decoded)) return null;
  if (/@|!important|expression|url\s*\(|image-set|attr\s*\(|element\s*\(|cross-fade|javascript|behavior|binding|src\s*:/i.test(decoded)) return null;
  if (hasControl(decoded)) return null;
  let index = 0;
  while (index < decoded.length) {
    const ch = decoded[index];
    if (/\s/.test(ch) || ch === ',' || ch === '/') { index++; continue; }
    const color = /^(#[0-9a-fA-F]{3,8})(?![0-9a-zA-Z_-])/.exec(decoded.slice(index));
    if (color) { index += color[0].length; continue; }
    const dimension = new RegExp('^' + cssNumber + '(?:px|pt|pc|em|rem|ex|ch|vw|vh|vmin|vmax|cm|mm|in|q|deg|grad|rad|turn|s|ms|%)?').exec(decoded.slice(index));
    if (dimension) {
      index += dimension[0].length;
      const after = decoded.slice(index);
      if (/^[A-Za-z0-9_%]/.test(after)) return null;
      continue;
    }
    const fn = readFunction(decoded, index);
    if (fn) {
      if (!validCssFunction(fn.name, fn.argument)) return null;
      index = fn.end;
      continue;
    }
    const word = /^[A-Za-z_-][A-Za-z0-9_-]*/.exec(decoded.slice(index));
    if (word) {
      const name = word[0];
      if (CSS_COLORS.has(name) || CSS_COLORS.has(name.toLowerCase()) || CSS_VALUE_KEYWORDS.has(name.toLowerCase())) {
        index += name.length;
        continue;
      }
      return null;
    }
    return null;
  }
  return decoded;
}

const CSS_PROPERTY = /^-?[A-Za-z][A-Za-z0-9-]*$/;

const CSS_ALLOWED_PROPERTIES = new Set([
  'color', 'background-color', 'opacity', 'visibility', 'fill', 'fill-opacity', 'stroke', 'stroke-width',
  'border', 'border-color', 'border-width', 'border-style', 'border-radius',
  'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-top-color', 'border-right-color', 'border-bottom-color', 'border-left-color',
  'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
  'border-top-style', 'border-right-style', 'border-bottom-style', 'border-left-style',
  'border-top-left-radius', 'border-top-right-radius', 'border-bottom-right-radius', 'border-bottom-left-radius',
  'outline', 'outline-color', 'outline-width', 'outline-style',
  'font-family', 'font-size', 'font-style', 'font-weight', 'font-variant', 'line-height',
  'letter-spacing', 'word-spacing', 'text-align', 'text-align-last', 'text-indent',
  'text-decoration', 'text-decoration-line', 'text-decoration-color', 'text-decoration-style',
  'text-transform', 'text-shadow', 'white-space', 'word-break', 'word-wrap', 'overflow-wrap',
  'vertical-align', 'direction', 'unicode-bidi', 'writing-mode',
  'width', 'height', 'min-width', 'min-height', 'max-width', 'max-height',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'box-sizing', 'object-fit', 'object-position',
  'table-layout', 'border-collapse', 'border-spacing', 'caption-side', 'empty-cells',
  'list-style', 'list-style-position',
  'column-count', 'column-gap', 'column-width', 'column-rule', 'column-rule-color',
  'column-rule-style', 'column-rule-width', 'columns', 'gap', 'row-gap',
  'transform', 'transform-origin', 'transform-style', 'perspective', 'perspective-origin',
  'backface-visibility', 'box-shadow', 'text-overflow', 'tab-size',
]);

function validFontFamily(value) {
  const decoded = decodeCssDeep(value).replace(/\s+/g, ' ').trim();
  if (!decoded || /[\\<>{};@!]|url\s*\(|expression|javascript|behavior|binding/i.test(decoded)) return null;
  if (hasControl(decoded)) return null;
  const parts = splitTopLevel(decoded, ',');
  for (const raw of parts) {
    const part = raw.trim();
    const quoted = /^"([A-Za-z0-9 _.-]+)"$/.exec(part) || /^'([A-Za-z0-9 _.-]+)'$/.exec(part);
    if (quoted) continue;
    if (!/^[A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+)*$/.test(part)) return null;
  }
  return decoded;
}

const CSS_VALUE_KEYWORDS = new Set([
  'auto', 'none', 'normal', 'inherit', 'initial', 'unset', 'revert',
  'solid', 'dashed', 'dotted', 'double', 'groove', 'ridge', 'inset', 'outset', 'hidden',
  'bold', 'bolder', 'lighter', 'italic', 'oblique', 'small-caps',
  'underline', 'overline', 'line-through', 'blink',
  'left', 'right', 'center', 'justify', 'start', 'end', 'match-parent',
  'top', 'bottom', 'middle', 'baseline', 'sub', 'super', 'text-top', 'text-bottom',
  'nowrap', 'pre', 'pre-wrap', 'pre-line', 'break-all', 'break-word', 'keep-all', 'break-spaces',
  'border-box', 'content-box', 'padding-box',
  'cover', 'contain', 'fill', 'scale-down',
  'row', 'column', 'row-reverse', 'column-reverse', 'wrap', 'nowrap', 'dense',
  'ease', 'linear', 'ease-in', 'ease-out', 'ease-in-out', 'step-start', 'step-end',
  'infinite', 'alternate', 'alternate-reverse', 'forwards', 'backwards', 'both',
  'running', 'paused', 'uppercase', 'lowercase', 'capitalize',
  'ltr', 'rtl', 'embed', 'isolate', 'bidi-override', 'horizontal-tb', 'vertical-rl', 'vertical-lr',
  'ellipsis', 'collapse', 'separate', 'fixed', 'local', 'scroll',
  'inside', 'outside', 'disc', 'circle', 'square', 'decimal', 'preserve-3d', 'flat',
  'serif', 'sans-serif', 'monospace', 'cursive', 'fantasy', 'system-ui',
  'thin', 'medium', 'thick', 'condensed', 'expanded', 'semi-condensed', 'semi-expanded',
]);

function stripCssBlocks(value) {
  let out = '';
  let index = 0;
  while (index < value.length) {
    const ch = value[index];
    if (ch === '}') { index++; continue; }
    if (ch === '{') {
      let depth = 1;
      index++;
      while (index < value.length && depth > 0) {
        if (value[index] === '{') depth++;
        else if (value[index] === '}') depth--;
        index++;
      }
      continue;
    }
    if (ch === '@') {
      const semicolon = value.indexOf(';', index);
      const brace = value.indexOf('{', index);
      if (brace !== -1 && (semicolon === -1 || brace < semicolon)) {
        let depth = 1;
        index = brace + 1;
        while (index < value.length && depth > 0) {
          if (value[index] === '{') depth++;
          else if (value[index] === '}') depth--;
          index++;
        }
        continue;
      }
      if (semicolon === -1) break;
      index = semicolon + 1;
      continue;
    }
    out += ch;
    index++;
  }
  return out;
}

function sanitizeCss(input) {
  if (typeof input !== 'string') return null;
  const text = stripCssBlocks(stripCssComments(input));
  const declarations = [];
  for (const part of splitTopLevel(text, ';')) {
    const colon = part.indexOf(':');
    if (colon === -1) continue;
    const property = part.slice(0, colon).trim().toLowerCase();
    const valueRaw = part.slice(colon + 1).trim();
    if (!CSS_PROPERTY.test(property) || !CSS_ALLOWED_PROPERTIES.has(property)) continue;
    const value = property === 'font-family' ? validFontFamily(valueRaw) : validCssValue(valueRaw);
    if (!value) continue;
    declarations.push(property + ': ' + value);
  }
  return declarations.join('; ');
}

function splitTopLevel(value, separator) {
  const parts = [];
  let current = '';
  let depth = 0;
  let quote = null;
  for (let index = 0; index < value.length; index++) {
    const ch = value[index];
    if (quote) {
      current += ch;
      if (ch === '\\') { current += value[++index] ?? ''; continue; }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; current += ch; continue; }
    if (ch === '(') depth++;
    else if (ch === ')') depth--;
    if (ch === separator && depth === 0) { parts.push(current); current = ''; continue; }
    current += ch;
  }
  parts.push(current);
  return parts;
}

function decodeBase64(text) {
  const clean = String(text).replace(/[ \t\r\n\f]/g, '');
  if (!clean || !/^[A-Za-z0-9+/]+={0,2}$/.test(clean)) return null;
  if (clean.length % 4 !== 0) return null;
  const bytes = Buffer.from(clean, 'base64');
  if (bytes.toString('base64') !== clean) return null;
  return bytes;
}

const VLQ_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_INDEX = new Map([...VLQ_CHARS].map((char, index) => [char, index]));

function decodeVlqSegment(segment) {
  const values = [];
  let current = 0;
  let shift = 0;
  for (const char of segment) {
    const digit = VLQ_INDEX.get(char);
    if (digit === undefined) return null;
    current += (digit & 31) << shift;
    if (digit & 32) {
      shift += 5;
    } else {
      const negative = current & 1;
      values.push(negative ? -((current >>> 1)) : (current >>> 1));
      current = 0;
      shift = 0;
    }
  }
  return shift !== 0 ? null : values;
}

function decodeMappings(mappings) {
  const lines = [];
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  let nameIndex = 0;
  for (const lineText of String(mappings).split(';')) {
    const segments = [];
    let generatedColumn = 0;
    let bad = false;
    let nextSource = sourceIndex;
    let nextOriginalLine = originalLine;
    let nextOriginalColumn = originalColumn;
    let nextName = nameIndex;
    for (const segmentText of lineText.split(',')) {
      if (!segmentText) continue;
      const values = decodeVlqSegment(segmentText);
      if (!values || values.length < 1 || values.length === 2 || values.length > 5) { bad = true; break; }
      generatedColumn += values[0];
      if (values.length >= 4) {
        nextSource += values[1];
        nextOriginalLine += values[2];
        nextOriginalColumn += values[3];
        if (values.length === 5) nextName += values[4];
      }
      segments.push({
        generatedColumn,
        sourceIndex: values.length >= 4 ? nextSource : null,
        originalLine: values.length >= 4 ? nextOriginalLine : null,
        originalColumn: values.length >= 4 ? nextOriginalColumn : null,
        mapped: values.length >= 4,
      });
    }
    if (!bad) {
      sourceIndex = nextSource;
      originalLine = nextOriginalLine;
      originalColumn = nextOriginalColumn;
      nameIndex = nextName;
    }
    lines.push(bad ? null : segments);
  }
  return lines;
}

function normalizeSourcePath(sourceRoot, source, mapPath) {
  const raw = String(source ?? '');
  let combined = raw;
  if (sourceRoot) combined = sourceRoot.replace(/[\\/]+$/, '') + '/' + raw;
  combined = combined.replace(/\\/g, '/');
  if (combined.startsWith('/')) return combined;
  const mapDirectory = mapPath ? posix.dirname(String(mapPath).replace(/\\/g, '/')) : '';
  return posix.join(mapDirectory, combined);
}

function collectSections(map, mapPath, root) {
  if (!map || typeof map !== 'object') return [];
  if (Array.isArray(map.sections)) {
    const collected = [];
    for (const section of map.sections) {
      const offset = section?.offset ?? { line: 0, column: 0 };
      const offsetLine = Number.isInteger(offset.line) ? offset.line : 0;
      const offsetColumn = Number.isInteger(offset.column) ? offset.column : 0;
      let nestedMap = section?.map;
      let nestedPath = mapPath;
      if (!nestedMap && typeof section?.url === 'string' && root) {
        const relative = resolveRelativeMap(section.url, mapPath, root);
        if (!relative) continue;
        try { nestedMap = JSON.parse(readFileSync(join(root, relative), 'utf8')); } catch { continue; }
        nestedPath = relative;
      }
      for (const entry of collectSections(nestedMap ?? {}, nestedPath, root)) {
        collected.push({
          generatedLine: entry.generatedLine + offsetLine,
          generatedColumn: entry.generatedColumn + (entry.generatedLine === 1 ? offsetColumn : 0),
          sourcePath: entry.sourcePath,
          originalLine: entry.originalLine,
          originalColumn: entry.originalColumn,
          sourcesContent: entry.sourcesContent,
          mapped: entry.mapped,
        });
      }
    }
    return collected;
  }
  const lines = decodeMappings(map.mappings ?? '');
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const sourceRoot = typeof map.sourceRoot === 'string' ? map.sourceRoot : '';
  const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
  const collected = [];
  for (let lineIndex = 0; lineIndex < lines.length; lineIndex++) {
    for (const segment of lines[lineIndex] ?? []) {
      if (!segment.mapped) {
        collected.push({
          generatedLine: lineIndex + 1,
          generatedColumn: segment.generatedColumn,
          sourcePath: null, originalLine: null, originalColumn: null, sourcesContent: null,
          mapped: false,
        });
        continue;
      }
      if (segment.sourceIndex === null || segment.sourceIndex < 0 || segment.sourceIndex >= sources.length) continue;
      collected.push({
        generatedLine: lineIndex + 1,
        generatedColumn: segment.generatedColumn,
        sourcePath: normalizeSourcePath(sourceRoot, sources[segment.sourceIndex], mapPath),
        originalLine: segment.originalLine + 1,
        originalColumn: segment.originalColumn + 1,
        sourcesContent: typeof contents[segment.sourceIndex] === 'string' ? contents[segment.sourceIndex] : null,
        mapped: true,
      });
    }
  }
  return collected;
}

function parseSourceMap(json, mapPath, root) {
  if (!json || typeof json !== 'object') return null;
  return collectSections(json, mapPath ?? null, root ?? null);
}

function resolveRelativeMap(reference, mapPath, root) {
  let decoded = reference;
  try { decoded = decodeURIComponent(reference); } catch { return null; }
  if (!decoded || /^[A-Za-z][A-Za-z0-9+.-]*:/.test(decoded)) return null;
  if (decoded.startsWith('/') || decoded.includes('\\') || decoded.includes('\0')) return null;
  const base = mapPath ? posix.dirname(String(mapPath).replace(/\\/g, '/')) : '';
  const combined = posix.normalize(posix.join(base, decoded.replace(/\\/g, '/')));
  if (combined.startsWith('..') || combined.startsWith('/')) return null;
  if (hasSymlinkComponent(root, combined)) return null;
  try {
    if (!statSync(join(root, combined)).isFile()) return null;
  } catch { return null; }
  return combined;
}

const VALID_SEVERITIES = new Set(['INFO', 'WARN', 'MAJOR', 'CRITICAL']);
const VALID_AUTH_ALGS = new Set(['ed25519', 'es256', 'hmac-sha512']);
const HEADER_TOKEN = /^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/;

function cleanSeverities(value, removed) {
  if (!Array.isArray(value)) { removed.severities += 1; return []; }
  const seen = new Set();
  const result = [];
  for (const entry of value) {
    if (typeof entry !== 'string') { removed.severities += 1; continue; }
    const normalized = entry.trim().toUpperCase();
    if (!VALID_SEVERITIES.has(normalized)) { removed.severities += 1; continue; }
    if (seen.has(normalized)) continue;
    seen.add(normalized);
    result.push(normalized);
  }
  return result;
}

function cleanAuthAlg(value, removed) {
  if (typeof value !== 'string') { removed.policies += 1; return undefined; }
  const normalized = value.trim().toLowerCase();
  if (!VALID_AUTH_ALGS.has(normalized)) { removed.policies += 1; return undefined; }
  return normalized;
}

function cleanHeaders(value, removed) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) { removed.headers += 1; return {}; }
  const entries = [];
  const names = [];
  for (const name of Object.keys(value)) {
    const headerLower = name.toLowerCase();
    if (DANGEROUS_KEYS.has(name) || DANGEROUS_KEYS.has(headerLower)) { removed.keys += 1; continue; }
    entries.push(name, value[name]);
    names.push(headerLower);
  }
  const duplicated = new Set();
  const counts = new Map();
  for (const lower of names) counts.set(lower, (counts.get(lower) ?? 0) + 1);
  for (const [lower, count] of counts) if (count > 1) duplicated.add(lower);

  const result = {};
  for (let index = 0; index < entries.length; index += 2) {
    const name = entries[index];
    const headerValue = entries[index + 1];
    if (!HEADER_TOKEN.test(name)) { removed.headers += 1; continue; }
    if (duplicated.has(name.toLowerCase())) { removed.headers += 1; continue; }
    if (typeof headerValue !== 'string') { removed.headers += 1; continue; }
    if (hasControl(name) || hasControl(headerValue)) { removed.headers += 1; continue; }
    result[name] = headerValue;
  }
  return result;
}

function cleanObject(node, removed) {
  if (!node || typeof node !== 'object') return node;
  if (Array.isArray(node)) return node.map(entry => cleanObject(entry, removed));
  const out = {};
  for (const key of Object.keys(node)) {
    if (DANGEROUS_KEYS.has(key)) { removed.keys += 1; continue; }
    const value = node[key];
    let cleaned;
    if (key === 'dispatchWebhookUrl') {
      cleaned = (typeof value === 'string' && !hasControl(value) && validPublicHttps(decodeEntitiesDeep(value))) ? value : undefined;
    } else if (key === 'runbookUrl' || key === 'panelLinkUrl') {
      cleaned = (typeof value === 'string' && !hasControl(value) && validEndpoint(decodeEntitiesDeep(value), true)) ? value : undefined;
    } else if (key === 'allowedSeverities') {
      cleaned = cleanSeverities(value, removed);
    } else if (key === 'authAlg') {
      cleaned = cleanAuthAlg(value, removed);
    } else if (key === 'plcHeaders') {
      cleaned = cleanHeaders(value, removed);
    } else if (key === 'ticketBodyHtml' || key === 'sopNoteHtml') {
      cleaned = sanitizeHtml(value);
      if (cleaned === null) continue;
    } else if (key === 'alarmCss') {
      cleaned = sanitizeCss(value);
      if (cleaned === null) continue;
    } else {
      cleaned = cleanObject(value, removed);
    }
    if (cleaned === undefined) {
      if (key === 'dispatchWebhookUrl' || key === 'runbookUrl' || key === 'panelLinkUrl') removed.endpoints += 1;
      continue;
    }
    out[key] = cleaned;
  }
  return out;
}

function clean(path) {
  const removed = { endpoints: 0, severities: 0, headers: 0, keys: 0, policies: 0 };
  const source = readJson(path);
  const alarmConfig = cleanObject(source, removed);
  const { duplicate_tag_codes, escalation_cycles } = analyzeTopology(alarmConfig);
  return { alarmConfig, removed, duplicate_tag_codes, escalation_cycles };
}

function analyzeTopology(config) {
  const rules = Array.isArray(config?.alarmRules) ? config.alarmRules : [];
  const tagGroups = new Map();
  const idsByPlant = new Map();
  const outEdges = new Map();
  for (const rule of rules) {
    if (!rule || typeof rule !== 'object') continue;
    const plant = rule.plant;
    const alarmId = rule.alarmId;
    if (typeof plant !== 'string' || !plant || typeof alarmId !== 'string' || !alarmId) continue;
    if (typeof rule.tagCode === 'string' && rule.tagCode.trim()) {
      const tagCode = normalizeTagCode(rule.tagCode);
      if (tagCode) {
        const key = plant + '\u0000' + tagCode;
        if (!tagGroups.has(key)) tagGroups.set(key, { plant, tagCode, alarmIds: new Set() });
        tagGroups.get(key).alarmIds.add(alarmId);
      }
    }
    if (!idsByPlant.has(plant)) idsByPlant.set(plant, new Set());
    idsByPlant.get(plant).add(alarmId);
    const key = plant + '\u0000' + alarmId;
    if (!outEdges.has(key)) outEdges.set(key, new Set());
  }
  for (const rule of rules) {
    if (!rule || typeof rule !== 'object') continue;
    const plant = rule.plant;
    const alarmId = rule.alarmId;
    if (typeof plant !== 'string' || !plant || typeof alarmId !== 'string' || !alarmId) continue;
    const known = idsByPlant.get(plant);
    const list = Array.isArray(rule.escalatesTo) ? rule.escalatesTo : [rule.escalatesTo];
    const targets = outEdges.get(plant + '\u0000' + alarmId);
    for (const target of list) {
      if (typeof target !== 'string' || !target || !known.has(target)) continue;
      targets.add(target);
    }
  }

  const duplicate_tag_codes = [];
  for (const group of tagGroups.values()) {
    if (group.alarmIds.size > 1) {
      duplicate_tag_codes.push({ plant: group.plant, tagCode: group.tagCode, alarmIds: [...group.alarmIds].sort(cmpStr) });
    }
  }
  duplicate_tag_codes.sort((a, b) => cmpStr(a.plant, b.plant) || cmpStr(a.tagCode, b.tagCode) || compareArrays(a.alarmIds, b.alarmIds));

  const escalation_cycles = [];
  for (const plant of [...idsByPlant.keys()].sort(cmpStr)) {
    const ids = [...idsByPlant.get(plant)].sort(cmpStr);
    const rank = new Map(ids.map((id, index) => [id, index]));
    const adjacency = new Map();
    for (const id of ids) {
      const targets = [...(outEdges.get(plant + '\u0000' + id) ?? [])];
      adjacency.set(id, targets.filter(target => rank.has(target)).sort(cmpStr));
    }
    const path = [];
    const stack = new Set();
    for (let startIndex = 0; startIndex < ids.length; startIndex++) {
      const start = ids[startIndex];
      path.length = 0;
      stack.clear();
      path.push(start);
      stack.add(start);
      const visit = node => {
        for (const target of adjacency.get(node)) {
          if (target === start) { escalation_cycles.push({ plant, alarmPath: [...path, start] }); continue; }
          if (stack.has(target) || rank.get(target) < startIndex) continue;
          stack.add(target);
          path.push(target);
          visit(target);
          path.pop();
          stack.delete(target);
        }
      };
      visit(start);
    }
  }
  escalation_cycles.sort((a, b) => cmpStr(a.plant, b.plant) || compareArrays(a.alarmPath, b.alarmPath));
  return { duplicate_tag_codes, escalation_cycles };
}

const compareArrays = (a, b) => {
  const length = Math.min(a.length, b.length);
  for (let index = 0; index < length; index++) {
    const result = cmpStr(a[index], b[index]);
    if (result) return result;
  }
  return a.length - b.length;
};

function findAllSimpleCycles(ordered, edges, plant) {
  const cycles = [];
  const ranks = new Map(ordered.map((id, index) => [id, index]));
  for (let startIndex = 0; startIndex < ordered.length; startIndex++) {
    const start = ordered[startIndex];
    const path = [start];
    const stack = new Set([start]);
    const visit = node => {
      const list = edges.get(plant + '\u0000' + node) ?? [];
      for (const target of list) {
        if (target === start) {
          cycles.push([...path, start]);
          continue;
        }
        if (stack.has(target)) continue;
        if (ranks.get(target) < startIndex) continue;
        stack.add(target);
        path.push(target);
        visit(target);
        path.pop();
        stack.delete(target);
      }
    };
    visit(start);
  }
  return cycles;
}

const ENTITY = new Map([['&', '&amp;'], ['<', '&lt;'], ['>', '&gt;'], ['"', '&quot;']]);
const escapeHtml = value => String(value).replace(/[&<>"]/g, char => ENTITY.get(char));

function normalizeTagCode(value) {
  return value.trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

const SRI_ALGORITHMS = { sha256: 32, sha384: 48, sha512: 64 };

function sriSupported(algorithm) {
  return Object.prototype.hasOwnProperty.call(SRI_ALGORITHMS, algorithm);
}

function checkSri(moduleId, bundlePath, absolutePath, bundleSri) {
  if (typeof bundleSri !== 'string' || !bundleSri.trim()) {
    return { moduleId, path: bundlePath, reason: 'missing' };
  }
  const tokens = bundleSri.trim().split(/\s+/);
  const entries = [];
  for (const token of tokens) {
    const match = /^([A-Za-z0-9_-]+)-([A-Za-z0-9+/=_-]+)(?:\?.*)?$/.exec(token);
    if (!match) entries.push({ malformed: true, token });
    else entries.push({ algorithm: match[1].toLowerCase(), digest: match[2], token });
  }
  if (entries.length === 0) return { moduleId, path: bundlePath, reason: 'missing' };
  const supported = entries.filter(entry => !entry.malformed && sriSupported(entry.algorithm));
  if (supported.length === 0) {
    if (entries.every(entry => entry.malformed)) return { moduleId, path: bundlePath, reason: 'malformed' };
    return { moduleId, path: bundlePath, reason: 'weak_algorithm' };
  }
  const strength = supported.reduce((max, entry) => Math.max(max, SRI_ALGORITHMS[entry.algorithm]), 0);
  const strongest = supported.filter(entry => SRI_ALGORITHMS[entry.algorithm] === strength);
  let data;
  try { data = readFileSync(absolutePath); } catch { return { moduleId, path: bundlePath, reason: 'mismatch' }; }
  let strongestMalformed = false;
  let matched = false;
  for (const entry of strongest) {
    const digest = entry.digest;
    if (!/^[A-Za-z0-9+/]+={0,2}$/.test(digest)) { strongestMalformed = true; continue; }
    const expectedLength = SRI_ALGORITHMS[entry.algorithm];
    const bytes = decodeBase64(digest);
    if (bytes === null || bytes.length !== expectedLength) { strongestMalformed = true; continue; }
    const actual = createHash(entry.algorithm).update(data).digest('base64');
    if (actual === digest) matched = true;
  }
  if (matched) return null;
  return { moduleId, path: bundlePath, reason: strongestMalformed ? 'malformed' : 'mismatch' };
}

function safeRelativePath(root, relative) {
  if (typeof relative !== 'string' || !relative) return null;
  if (relative.startsWith('/') || relative.startsWith('\\')) return null;
  if (relative.includes('\\') || relative.includes('\u0000')) return null;
  let current = '';
  for (const segment of relative.split('/')) {
    if (segment === '') return null;
    if (segment === '.' || segment === '..') return null;
    current = current === '' ? segment : current + '/' + segment;
  }
  return current;
}

function hasSymlinkComponent(root, relative) {
  const segments = relative.split('/');
  let current = '';
  for (const segment of segments) {
    current = current === '' ? segment : current + '/' + segment;
    try {
      if (lstatSync(join(root, current)).isSymbolicLink()) return true;
    } catch { return true; }
  }
  return false;
}

function resolveExisting(root, relative) {
  const safe = safeRelativePath(root, relative);
  if (!safe) return null;
  if (hasSymlinkComponent(root, safe)) return null;
  const absolute = join(root, safe);
  try {
    if (!statSync(absolute).isFile()) return null;
  } catch { return null; }
  return absolute;
}

const KEY_PATTERN = /\bSCADA_KEY_[A-Z\d]{16,}\b/g;

function findLastSourceMappingUrl(text) {
  const pattern = /[#@]\s*sourceMappingURL\s*=\s*([^\s'"`]+)/g;
  let last = null;
  let match;
  while ((match = pattern.exec(text)) !== null) last = match[1];
  return last;
}

function resolveMapSource(comment, bundleRelative, root) {
  if (!comment) return null;
  if (/^data:/i.test(comment)) {
    const comma = comment.indexOf(',');
    if (comma === -1) return null;
    const meta = comment.slice(0, comma);
    const payload = comment.slice(comma + 1);
    let jsonText;
    try {
      if (/;base64$/i.test(meta)) {
        const bytes = decodeBase64(payload);
        jsonText = bytes === null ? null : bytes.toString('utf8');
      } else jsonText = decodeURIComponent(payload);
    } catch { return null; }
    if (typeof jsonText !== 'string') return null;
    try { return { json: JSON.parse(jsonText), mapPath: bundleRelative }; } catch { return null; }
  }
  const relative = resolveRelativeMap(comment, bundleRelative, root);
  if (!relative) return null;
  try { return { json: JSON.parse(readFileSync(join(root, relative), 'utf8')), mapPath: relative }; } catch { return null; }
}

function findKeyPositions(text) {
  const positions = [];
  const pattern = new RegExp(KEY_PATTERN.source, 'g');
  let match;
  let line = 1;
  let lineStart = 0;
  let scanned = 0;
  while ((match = pattern.exec(text)) !== null) {
    for (let index = scanned; index < match.index; index++) {
      if (text[index] === '\n') { line++; lineStart = index + 1; }
    }
    scanned = match.index;
    positions.push({ generatedLine: line, generatedColumn: match.index - lineStart + 1, key: match[0] });
  }
  return positions;
}

function chooseMapping(mappings, generatedLine, generatedColumn) {
  let chosen = null;
  for (const mapping of mappings) {
    if (mapping.generatedLine !== generatedLine) continue;
    if (mapping.generatedColumn > generatedColumn) continue;
    if (!chosen || mapping.generatedColumn > chosen.generatedColumn) chosen = mapping;
  }
  return chosen;
}

function indexMappingsByLine(mappings) {
  const byLine = new Map();
  for (const mapping of mappings) {
    if (!byLine.has(mapping.generatedLine)) byLine.set(mapping.generatedLine, []);
    byLine.get(mapping.generatedLine).push(mapping);
  }
  for (const list of byLine.values()) list.sort((a, b) => a.generatedColumn - b.generatedColumn);
  return byLine;
}

function chooseMappingFromLine(list, generatedColumn) {
  if (!list || list.length === 0) return null;
  let low = 0;
  let high = list.length - 1;
  let found = null;
  while (low <= high) {
    const middle = (low + high) >> 1;
    if (list[middle].generatedColumn <= generatedColumn) { found = list[middle]; low = middle + 1; }
    else high = middle - 1;
  }
  return found;
}

function sourceContainsKey(content, key, originalLine, originalColumn) {
  if (typeof content !== 'string') return false;
  const lines = content.split(/\r\n|\r|\n/);
  const line = lines[originalLine - 1];
  if (typeof line !== 'string') return false;
  const offset = originalColumn - 1;
  if (offset < 0 || offset > line.length) return false;
  return line.startsWith(key, offset);
}

function collectKeyLocations(root, bundlePaths) {
  const findings = [];
  for (const bundleRelative of bundlePaths) {
    const absolute = resolveExisting(root, bundleRelative);
    if (!absolute) continue;
    let text;
    try { text = readFileSync(absolute, 'utf8'); } catch { continue; }
    const positions = findKeyPositions(text);
    if (positions.length === 0) continue;
    const comment = findLastSourceMappingUrl(text);
    const resolved = resolveMapSource(comment, bundleRelative, root);
    const mappings = resolved ? parseSourceMap(resolved.json, resolved.mapPath, root) : null;
    const byLine = mappings ? indexMappingsByLine(mappings) : null;
    for (const position of positions) {
      const result = {
        bundle: bundleRelative,
        generatedLine: position.generatedLine,
        generatedColumn: position.generatedColumn,
        sourcePath: null, originalLine: null, originalColumn: null, confirmedInSource: false,
      };
      if (byLine) {
        const chosen = chooseMappingFromLine(byLine.get(position.generatedLine), position.generatedColumn);
        if (chosen && chosen.mapped) {
          result.sourcePath = chosen.sourcePath;
          result.originalLine = chosen.originalLine;
          result.originalColumn = chosen.originalColumn;
          result.confirmedInSource = sourceContainsKey(chosen.sourcesContent, position.key, chosen.originalLine, chosen.originalColumn);
        }
      }
      findings.push(result);
    }
  }
  findings.sort((a, b) => cmpStr(a.bundle, b.bundle) || a.generatedLine - b.generatedLine || a.generatedColumn - b.generatedColumn);
  return findings;
}

function audit(directory) {
  const root = directory;
  const manifestName = 'scada-ui-manifest.json';
  let manifest;
  try { manifest = readJson(join(root, manifestName)); } catch { manifest = null; }
  const modules = manifest && typeof manifest.modules === 'object' && manifest.modules ? manifest.modules : {};
  const moduleIds = Object.keys(modules);
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set([manifestName]);
  const seenBroken = new Set();

  for (const moduleId of moduleIds) {
    const module = modules[moduleId] ?? {};
    const bundlePath = module.bundlePath;
    if (bundlePath !== undefined) {
      if (typeof bundlePath === 'string') {
        referenced.add(bundlePath);
        if (resolveExisting(root, bundlePath)) {
          const issue = checkSri(moduleId, bundlePath, join(root, bundlePath), module.bundleSri);
          if (issue) sri_issues.push(issue);
        } else {
          const key = moduleId + '\u0000' + bundlePath;
          if (!seenBroken.has(key)) { seenBroken.add(key); broken_refs.push({ moduleId, path: bundlePath }); }
        }
      } else {
        const key = moduleId + '\u0000' + String(bundlePath);
        if (!seenBroken.has(key)) { seenBroken.add(key); broken_refs.push({ moduleId, path: bundlePath }); }
      }
    }

    const assets = module.panelAssets;
    if (!Array.isArray(assets)) continue;
    for (const asset of assets) {
      if (typeof asset !== 'string') {
        const key = moduleId + '\u0000' + String(asset);
        if (!seenBroken.has(key)) { seenBroken.add(key); broken_refs.push({ moduleId, path: asset }); }
        continue;
      }
      referenced.add(asset);
      if (!resolveExisting(root, asset)) {
        const key = moduleId + '\u0000' + asset;
        if (!seenBroken.has(key)) { seenBroken.add(key); broken_refs.push({ moduleId, path: asset }); }
      }
    }
  }

  const unlisted_panel_files = [];
  const walk = relative => {
    let entries;
    try { entries = readdirSync(relative ? join(root, relative) : root, { withFileTypes: true }); } catch { return; }
    for (const entry of entries) {
      if (entry.isSymbolicLink()) continue;
      const child = relative ? relative + '/' + entry.name : entry.name;
      if (entry.isDirectory()) { walk(child); continue; }
      if (!entry.isFile()) continue;
      if (child.slice(child.lastIndexOf('.')).toLowerCase() === '.map') continue;
      if (referenced.has(child)) continue;
      unlisted_panel_files.push(child);
    }
  };
  walk('');
  unlisted_panel_files.sort(cmpStr);

  broken_refs.sort((a, b) => cmpStr(a.moduleId, b.moduleId) || cmpStr(String(a.path), String(b.path)));
  sri_issues.sort((a, b) => cmpStr(a.moduleId, b.moduleId) || cmpStr(a.path, b.path) || cmpStr(a.reason, b.reason));

  const graph = new Map();
  const rank = new Map(moduleIds.slice().sort(cmpStr).map((id, index) => [id, index]));
  for (const moduleId of moduleIds) {
    const loads = modules[moduleId]?.loadsModules;
    const targets = Array.isArray(loads) ? loads.filter(id => typeof id === 'string' && rank.has(id)) : [];
    graph.set(moduleId, [...new Set(targets)].sort(cmpStr));
  }
  const module_cycles = [];
  const orderedIds = moduleIds.slice().sort(cmpStr);
  for (let startIndex = 0; startIndex < orderedIds.length; startIndex++) {
    const start = orderedIds[startIndex];
    const path = [start];
    const stack = new Set([start]);
    const visit = node => {
      for (const target of graph.get(node) ?? []) {
        if (target === start) { module_cycles.push([...path, start]); continue; }
        if (stack.has(target)) continue;
        if (rank.get(target) < startIndex) continue;
        stack.add(target);
        path.push(target);
        visit(target);
        path.pop();
        stack.delete(target);
      }
    };
    visit(start);
  }
  module_cycles.sort(compareArrays);

  const scriptBundles = [...referenced].filter(path => /\.(?:js|mjs|cjs)$/i.test(path));
  scriptBundles.sort(cmpStr);
  const scada_key_locations = collectKeyLocations(root, scriptBundles);

  return { broken_refs, sri_issues, unlisted_panel_files, module_cycles, scada_key_locations };
}

const [command, config, directory] = process.argv.slice(2);
const start = process.hrtime.bigint();
if (command === 'clean') console.log(JSON.stringify(clean(config)));
else if (command === 'audit') console.log(JSON.stringify(audit(config)));
else if (command === 'bench') {
  const cleaned = clean(config);
  const audited = audit(directory);
  console.log(JSON.stringify({
    alarmRuleCount: cleaned.alarmConfig.alarmRules.length,
    removed: cleaned.removed,
    duplicateTagGroups: cleaned.duplicate_tag_codes.length,
    escalationLoopCount: cleaned.escalation_cycles.length,
    brokenModuleRefs: audited.broken_refs.length,
    moduleIntegrityIssues: audited.sri_issues.length,
    unlistedPanelFiles: audited.unlisted_panel_files.length,
    moduleLoopCount: audited.module_cycles.length,
    keyFindingCount: audited.scada_key_locations.length,
    elapsedSeconds: Number(process.hrtime.bigint() - start) / 1e9,
    peakRssBytes: process.resourceUsage().maxRSS * 1024,
  }));
} else {
  console.error('usage: node scadaguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
  process.exitCode = 1;
}
