import { readFileSync, readdirSync, lstatSync, statSync, existsSync } from 'node:fs';
import { resolve, relative, dirname, join, sep } from 'node:path';
import { createHash } from 'node:crypto';
import { pathToFileURL, fileURLToPath } from 'node:url';

const FORBIDDEN_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const GRADE_PATTERN = /^GRADE[1-5]$/;
const SENSOR_BANDS = new Set(['viirs-375m', 'modis-1km', 'himawari-ir']);
const FIRE_KEY_SOURCE = 'FIRE_KEY_[A-Z0-9]{16,}\\b';
const SRI_ALGORITHMS = {
  sha256: { bytes: 32, strength: 1 },
  sha384: { bytes: 48, strength: 2 },
  sha512: { bytes: 64, strength: 3 },
};
const BASE64_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function compareCode(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function compareStringArrays(a, b) {
  const count = Math.min(a.length, b.length);
  for (let i = 0; i < count; i += 1) {
    const result = compareCode(a[i], b[i]);
    if (result !== 0) return result;
  }
  return a.length - b.length;
}

function toPosixPath(value) {
  return value.split(sep).join('/');
}

function readJson(path) {
  return JSON.parse(readFileSync(path, 'utf8'));
}

function hasOwn(object, key) {
  return object !== null && typeof object === 'object' && Object.prototype.hasOwnProperty.call(object, key);
}

/* ------------------------------------------------------------------ */
/* Patrol configuration purification                                   */
/* ------------------------------------------------------------------ */

function stripForbiddenDeep(value, removed) {
  if (Array.isArray(value)) {
    for (const item of value) stripForbiddenDeep(item, removed);
    return;
  }
  if (!value || typeof value !== 'object') return;

  for (const key of Object.keys(value)) {
    if (FORBIDDEN_KEYS.has(key)) {
      removed.keys += 1;
      delete value[key];
    } else {
      stripForbiddenDeep(value[key], removed);
    }
  }
}

function normalizeTowerCode(code) {
  return code
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .toUpperCase();
}

function decodePercentDeep(value) {
  let current = String(value);
  for (let round = 0; round < 12; round += 1) {
    if (!/%[0-9A-Fa-f]{2}/.test(current)) break;
    let decoded;
    try {
      decoded = decodeURIComponent(current);
    } catch {
      return null;
    }
    if (decoded === current) break;
    current = decoded;
  }
  return current;
}

function pathContainsTraversal(pathLike) {
  const decoded = decodePercentDeep(pathLike);
  if (decoded === null) return true;
  if (/[\u0000-\u001f\u007f]/.test(decoded)) return true;
  return decoded.split(/[\\/]+/).some((segment) => segment === '..');
}

function isSafeStationPath(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (!raw.startsWith('/') || raw.startsWith('//')) return false;
  if (/[\u0000-\u001f\u007f]/.test(raw)) return false;
  const pathPart = raw.split(/[?#]/, 1)[0];
  return !pathContainsTraversal(pathPart);
}

function parseIPv4Literal(host) {
  let text = host;
  if (text.endsWith('.')) text = text.slice(0, -1);
  const parts = text.split('.');
  if (parts.length < 1 || parts.length > 4) return null;

  const numbers = [];
  for (const part of parts) {
    if (!part) return null;
    let value;
    if (/^0[xX][0-9a-fA-F]+$/.test(part)) {
      value = Number.parseInt(part, 16);
    } else if (part.length > 1 && /^0[0-7]+$/.test(part)) {
      value = Number.parseInt(part, 8);
    } else if (/^[0-9]+$/.test(part)) {
      value = Number.parseInt(part, 10);
    } else {
      return null;
    }
    if (!Number.isSafeInteger(value) || value < 0 || value > 0xffffffff) return null;
    numbers.push(value);
  }

  if (parts.length === 4) {
    if (!numbers.every((n) => n <= 255)) return null;
    return (numbers[0] * 0x1000000 + numbers[1] * 0x10000 + numbers[2] * 0x100 + numbers[3]) >>> 0;
  }
  if (parts.length === 3) {
    if (numbers[0] > 255 || numbers[1] > 255 || numbers[2] > 0xffff) return null;
    return (numbers[0] * 0x1000000 + numbers[1] * 0x10000 + numbers[2]) >>> 0;
  }
  if (parts.length === 2) {
    if (numbers[0] > 255 || numbers[1] > 0xffffff) return null;
    return (numbers[0] * 0x1000000 + numbers[1]) >>> 0;
  }
  return numbers[0] >>> 0;
}

function isPublicIPv4(value) {
  const n = Number(value) >>> 0;
  const mask = (bits) => (n & bits) >>> 0;
  if ((n >>> 24) === 0) return false; // 0.0.0.0/8
  if (mask(0xff000000) === 0x0a000000) return false; // 10/8
  if (mask(0xff000000) === 0x7f000000) return false; // 127/8
  if (mask(0xfff00000) === 0xac100000) return false; // 172.16/12
  if (mask(0xffff0000) === 0xc0a80000) return false; // 192.168/16
  if (mask(0xffff0000) === 0xa9fe0000) return false; // 169.254/16
  if (mask(0xffc00000) === 0x64400000) return false; // 100.64/10 CGNAT
  if (mask(0xf0000000) === 0xe0000000) return false; // multicast
  if (mask(0xf0000000) === 0xf0000000) return false; // reserved/broadcast
  if (mask(0xffffff00) === 0xc0000200) return false; // 192.0.2.0/24
  if (mask(0xffffff00) === 0xc6336400) return false; // 198.51.100.0/24
  if (mask(0xffffff00) === 0xcb007100) return false; // 203.0.113.0/24
  if (mask(0xfffe0000) === 0xc6120000) return false; // 198.18.0.0/15
  if (mask(0xffff0000) === 0xc0000000) return false; // 192.0.0.0/16
  return true;
}

function packIPv4(high, low) {
  return (high * 65536 + low) >>> 0;
}

function parseIPv6Literal(raw) {
  let address = raw;
  let zone = null;
  const zoneIndex = address.indexOf('%');
  if (zoneIndex >= 0) {
    zone = address.slice(zoneIndex + 1);
    address = address.slice(0, zoneIndex);
  }

  let embeddedV4 = null;
  const lastDot = address.lastIndexOf('.');
  if (lastDot >= 0) {
    const v4Start = address.lastIndexOf(':', lastDot) + 1;
    const v4Text = address.slice(v4Start);
    const v4 = parseIPv4Literal(v4Text);
    if (v4 === null) return null;
    embeddedV4 = v4;
    const high = (v4 >>> 16) & 0xffff;
    const low = v4 & 0xffff;
    address = `${address.slice(0, v4Start)}${high.toString(16)}:${low.toString(16)}`;
  }

  if ((address.match(/::/g) || []).length > 1) return null;

  let leftParts = [];
  let rightParts = [];
  const doubleColon = address.indexOf('::');
  if (doubleColon >= 0) {
    leftParts = address.slice(0, doubleColon).split(':').filter(Boolean);
    rightParts = address.slice(doubleColon + 2).split(':').filter(Boolean);
  } else {
    leftParts = address.split(':');
  }

  const explicit = leftParts.length + rightParts.length;
  if (explicit > 8) return null;

  const groups = [];
  for (const part of leftParts) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(part)) return null;
    groups.push(Number.parseInt(part, 16));
  }
  for (let i = 0; i < 8 - explicit; i += 1) groups.push(0);
  for (const part of rightParts) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(part)) return null;
    groups.push(Number.parseInt(part, 16));
  }
  if (groups.length !== 8) return null;
  return { groups, embeddedV4, zone };
}

function isPublicIPv6(raw) {
  const parsed = parseIPv6Literal(raw);
  if (!parsed) return false;
  const g = parsed.groups;

  if (g.every((group) => group === 0)) return false; // ::
  if (g.slice(0, 7).every((group) => group === 0) && g[7] === 1) return false; // ::1
  if ((g[0] & 0xffc0) === 0xfe80) return false; // fe80::/10 link-local
  if ((g[0] & 0xfe00) === 0xfc00) return false; // fc00::/7 unique local
  if ((g[0] & 0xff00) === 0xff00) return false; // ff00::/8 multicast
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false; // 2001:db8::/32 documentation

  // IPv4-mapped and IPv4-compatible addresses.
  if (g.slice(0, 5).every((group) => group === 0) && g[5] === 0xffff) {
    return isPublicIPv4(packIPv4(g[6], g[7]));
  }
  if (g.slice(0, 6).every((group) => group === 0)) {
    return isPublicIPv4(packIPv4(g[6], g[7]));
  }

  // The two NAT64 prefixes: 64:ff9b::/96 and 64:ff9b:1::/48.
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0000) {
    return isPublicIPv4(packIPv4(g[6], g[7]));
  }
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0001) {
    return isPublicIPv4(packIPv4(g[6], g[7]));
  }

  // 6to4 embeds the public/private IPv4 in the second and third hextets.
  if (g[0] === 0x2002) {
    return isPublicIPv4(packIPv4(g[1], g[2]));
  }

  // Teredo: server IPv4 in hextets 2-3 and obfuscated client IPv4 in 6-7.
  if (g[0] === 0x2001 && g[1] === 0x0000) {
    const server = packIPv4(g[2], g[3]);
    const client = (packIPv4(g[6], g[7]) ^ 0xffffffff) >>> 0;
    return isPublicIPv4(server) && isPublicIPv4(client);
  }

  return true;
}

function isPublicHostLiteral(host) {
  if (!host) return false;
  let value = host;
  if (value.includes('%')) {
    try {
      value = decodeURIComponent(value);
    } catch {
      return false;
    }
  }

  if (value.includes(':')) return isPublicIPv6(value);

  if (/^[0-9a-fA-FxX.]+$/.test(value) && /[0-9]/.test(value)) {
    const ipv4 = parseIPv4Literal(value);
    if (ipv4 !== null) return isPublicIPv4(ipv4);
  }

  const lower = value.toLowerCase().replace(/\.$/, '');
  if (lower === 'localhost' || lower.endsWith('.localhost')) return false;
  if (lower === 'ip6-localhost' || lower === 'ip6-loopback') return false;
  return true;
}

function isPublicHttpsEndpoint(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (/[\u0000- \u007f]/.test(raw)) return false;

  const schemeMatch = /^([A-Za-z][A-Za-z0-9+.-]*):/.exec(raw);
  if (!schemeMatch || schemeMatch[1].toLowerCase() !== 'https') return false;

  const rest = raw.slice(schemeMatch[0].length);
  if (!rest.startsWith('//')) return false;
  const authoritySource = rest.slice(2);
  const authorityEnd = authoritySource.search(/[/?#]/);
  const authority = authorityEnd < 0 ? authoritySource : authoritySource.slice(0, authorityEnd);
  const tail = authorityEnd < 0 ? '' : authoritySource.slice(authorityEnd);

  if (!authority || authority.includes('@')) return false;

  let host;
  if (authority.startsWith('[')) {
    const closing = authority.indexOf(']');
    if (closing < 0) return false;
    host = authority.slice(1, closing);
    const afterBracket = authority.slice(closing + 1);
    if (afterBracket && !/^:\d+$/.test(afterBracket)) return false;
  } else {
    const colon = authority.lastIndexOf(':');
    if (colon >= 0) {
      const port = authority.slice(colon + 1);
      if (!/^\d*$/.test(port)) return false;
      host = authority.slice(0, colon);
    } else {
      host = authority;
    }
  }

  if (!host) return false;
  const pathPart = tail.split(/[?#]/, 1)[0];
  if (pathPart && pathContainsTraversal(pathPart)) return false;
  return isPublicHostLiteral(host);
}

function isAllowedEndpoint(raw, allowStationPath) {
  if (isPublicHttpsEndpoint(raw)) return true;
  return Boolean(allowStationPath && isSafeStationPath(raw));
}

function cleanEndpointField(policy, field, allowStationPath, removed) {
  if (!hasOwn(policy, field)) return;
  if (isAllowedEndpoint(policy[field], allowStationPath)) return;
  delete policy[field];
  removed.endpoints += 1;
}

function sanitizeUplinkHeaders(policy, removed) {
  if (!hasOwn(policy, 'uplinkHeaders')) return;
  const headers = policy.uplinkHeaders;
  if (!headers || typeof headers !== 'object' || Array.isArray(headers)) {
    removed.headers += 1;
    delete policy.uplinkHeaders;
    return;
  }

  const groups = new Map();
  for (const [key, value] of Object.entries(headers)) {
    const lowerKey = key.toLowerCase();
    if (!groups.has(lowerKey)) groups.set(lowerKey, []);
    groups.get(lowerKey).push([key, value]);
  }

  const safeHeaders = {};
  for (const group of groups.values()) {
    if (group.length > 1) {
      removed.headers += group.length;
      continue;
    }
    const [key, value] = group[0];
    if (typeof value !== 'string' || /[\r\n\0]/.test(key) || /[\r\n\0]/.test(value)) {
      removed.headers += 1;
      continue;
    }
    safeHeaders[key] = value;
  }
  policy.uplinkHeaders = safeHeaders;
}

export function enumerateDirectedCycles(graph) {
  const ids = [...graph.keys()].sort(compareCode);
  const rank = new Map(ids.map((id, index) => [id, index]));
  const cycles = [];

  for (let startIndex = 0; startIndex < ids.length; startIndex += 1) {
    const start = ids[startIndex];
    const path = [start];
    const onPath = new Set([start]);

    const visit = (current) => {
      const neighbors = graph.get(current);
      if (!neighbors) return;

      for (const next of neighbors) {
        const nextRank = rank.get(next);
        if (nextRank === undefined || nextRank < startIndex) continue;

        if (next === start) {
          cycles.push(path.concat(start));
          continue;
        }
        if (onPath.has(next)) continue;

        path.push(next);
        onPath.add(next);
        visit(next);
        path.pop();
        onPath.delete(next);
      }
    };

    visit(start);
  }

  cycles.sort(compareStringArrays);
  return cycles;
}

/* ------------------------------------------------------------------ */
/* HTML and CSS purification                                           */
/* ------------------------------------------------------------------ */

const NAMED_ENTITIES = new Map([
  ['amp', '&'], ['lt', '<'], ['gt', '>'], ['quot', '"'], ['apos', "'"],
  ['nbsp', ' '], ['copy', '©'], ['reg', '®'], ['trade', '™'],
  ['hellip', '…'], ['mdash', '—'], ['ndash', '–'], ['lsquo', '‘'],
  ['rsquo', '’'], ['ldquo', '“'], ['rdquo', '”'], ['laquo', '«'],
  ['raquo', '»'], ['times', '×'], ['divide', '÷'], ['colon', ':'],
  ['sol', '/'], ['bsol', '\\'], ['tab', '\t'], ['newline', '\n'],
  ['cr', '\r'], ['zwj', '‍'], ['zwnj', '‌'], ['feff', '﻿'],
]);

function decodeHtmlEntitiesOnce(input) {
  return input.replace(/&(#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]+);?/g, (whole, body) => {
    if (body[0] === '#') {
      const codePoint = body[1].toLowerCase() === 'x'
        ? Number.parseInt(body.slice(2), 16)
        : Number.parseInt(body.slice(1), 10);
      if (Number.isFinite(codePoint) && codePoint >= 0 && codePoint <= 0x10ffff &&
          !(codePoint >= 0xd800 && codePoint <= 0xdfff)) {
        return String.fromCodePoint(codePoint);
      }
      return '�';
    }
    return NAMED_ENTITIES.get(body.toLowerCase()) ?? whole;
  });
}

function decodeHtmlEntitiesDeep(input) {
  let current = String(input);
  for (let round = 0; round < 10; round += 1) {
    const decoded = decodeHtmlEntitiesOnce(current);
    if (decoded === current) break;
    current = decoded;
  }
  return current;
}

function parseHtmlFragment(source) {
  const root = { type: 'root', children: [] };
  const stack = [root];
  let index = 0;
  const length = source.length;

  const appendText = (text) => {
    if (text) stack[stack.length - 1].children.push({ type: 'text', value: decodeHtmlEntitiesOnce(text) });
  };

  while (index < length) {
    if (source[index] !== '<') {
      const nextTag = source.indexOf('<', index);
      const end = nextTag < 0 ? length : nextTag;
      appendText(source.slice(index, end));
      index = end;
      continue;
    }

    if (source.startsWith('<!--', index)) {
      const end = source.indexOf('-->', index + 4);
      index = end < 0 ? length : end + 3;
      continue;
    }

    if (source.startsWith('<!', index) || source.startsWith('<?', index)) {
      const end = source.indexOf('>', index);
      index = end < 0 ? length : end + 1;
      continue;
    }

    if (source[index + 1] === '/') {
      const closing = /^<\/\s*([A-Za-z][A-Za-z0-9-]*)/.exec(source.slice(index));
      if (!closing) {
        appendText('<');
        index += 1;
        continue;
      }
      const tagName = closing[1].toLowerCase();
      let end = index + closing[0].length;
      while (end < length && source[end] !== '>') end += 1;
      if (end < length) end += 1;
      let stackIndex = stack.length - 1;
      while (stackIndex > 0 && stack[stackIndex].tag !== tagName) stackIndex -= 1;
      if (stackIndex > 0) stack.length = stackIndex;
      index = end;
      continue;
    }

    const opening = /^<\s*([A-Za-z][A-Za-z0-9-]*)/.exec(source.slice(index));
    if (!opening) {
      appendText('<');
      index += 1;
      continue;
    }

    const tag = opening[1].toLowerCase();
    let cursor = index + opening[0].length;
    const attributes = [];
    let selfClosing = false;
    let closed = false;

    while (cursor < length) {
      while (cursor < length && /\s/.test(source[cursor])) cursor += 1;
      if (cursor >= length) break;
      if (source[cursor] === '>') {
        closed = true;
        cursor += 1;
        break;
      }
      if (source[cursor] === '/') {
        if (source[cursor + 1] === '>') {
          selfClosing = true;
          closed = true;
          cursor += 2;
          break;
        }
        cursor += 1;
        continue;
      }

      const nameStart = cursor;
      while (cursor < length && !/[\s=>/]/.test(source[cursor])) cursor += 1;
      const name = source.slice(nameStart, cursor);
      while (cursor < length && /\s/.test(source[cursor])) cursor += 1;

      let value = '';
      if (source[cursor] === '=') {
        cursor += 1;
        while (cursor < length && /\s/.test(source[cursor])) cursor += 1;
        if (source[cursor] === '"' || source[cursor] === "'") {
          const quote = source[cursor];
          const valueStart = cursor + 1;
          cursor += 1;
          while (cursor < length && source[cursor] !== quote) cursor += 1;
          value = decodeHtmlEntitiesOnce(source.slice(valueStart, cursor));
          if (cursor < length) cursor += 1;
        } else {
          const valueStart = cursor;
          while (cursor < length && !/[\s>]/.test(source[cursor])) cursor += 1;
          value = decodeHtmlEntitiesOnce(source.slice(valueStart, cursor));
        }
      }
      attributes.push({ name, value });
    }

    const node = { type: 'element', tag, attributes, children: [] };
    stack[stack.length - 1].children.push(node);
    const voidTags = new Set([
      'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
      'link', 'meta', 'param', 'source', 'track', 'wbr',
    ]);
    if (!closed && cursor >= length) {
      // An unterminated tag is still represented and closed by serialization.
    }
    if (!selfClosing && !voidTags.has(tag)) stack.push(node);
    index = cursor;
  }

  return root;
}

function escapeHtmlText(value) {
  return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttribute(value) {
  return escapeHtmlText(value).replace(/"/g, '&quot;');
}

const HTML_DROP_TAGS = new Set([
  'script', 'style', 'iframe', 'frame', 'frameset', 'object', 'embed', 'applet',
  'link', 'meta', 'base', 'title', 'svg', 'math',
  'template', 'noscript', 'noembed', 'noframes', 'portal', 'webview', 'import',
]);

const HTML_UNWRAP_TAGS = new Set(['html', 'head', 'body']);

const HTML_VOID_TAGS = new Set([
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
  'link', 'meta', 'param', 'source', 'track', 'wbr',
]);

const HTML_URL_ATTRIBUTES = new Set([
  'href', 'src', 'poster', 'data', 'action', 'formaction', 'background',
  'cite', 'xlink:href',
]);

function isSafeHtmlResourceUrl(raw) {
  if (typeof raw !== 'string') return false;
  const value = raw.trim();
  if (value.length === 0) return true;
  if (value.includes('\0')) return false;
  if (value.startsWith('#') || value.startsWith('?')) return true;
  if (value.startsWith('//')) return false;
  if (value.startsWith('/')) return isSafeStationPath(value);

  const schemeMatch = /^([A-Za-z][A-Za-z0-9+.-]*):/.exec(value);
  if (schemeMatch) {
    return schemeMatch[1].toLowerCase() === 'https' && isPublicHttpsEndpoint(value);
  }
  return !pathContainsTraversal(value);
}

function sanitizeHtmlAttributes(attributes) {
  const output = [];
  for (const attribute of attributes) {
    const name = String(attribute.name ?? '').toLowerCase();
    const value = typeof attribute.value === 'string' ? attribute.value : '';
    if (!name || /[\0<>]/.test(name)) continue;
    if (name.startsWith('on')) continue;

    if (name === 'style') {
      const css = sanitizeCss(decodeHtmlEntitiesDeep(value));
      if (css) output.push(`style="${escapeHtmlAttribute(css)}"`);
      continue;
    }

    if (name === 'srcset') {
      const candidates = value.split(',');
      const safeCandidates = [];
      let safe = true;
      for (const candidate of candidates) {
        const tokens = candidate.trim().split(/\s+/);
        const url = decodeHtmlEntitiesDeep(tokens[0] ?? '');
        if (!isSafeHtmlResourceUrl(url)) {
          safe = false;
          break;
        }
        safeCandidates.push(candidate.trim());
      }
      if (safe && safeCandidates.length > 0) {
        output.push(`srcset="${escapeHtmlAttribute(safeCandidates.join(', '))}"`);
      }
      continue;
    }

    if (HTML_URL_ATTRIBUTES.has(name)) {
      const decoded = decodeHtmlEntitiesDeep(value);
      if (!isSafeHtmlResourceUrl(decoded)) continue;
      output.push(`${name}="${escapeHtmlAttribute(decoded.trim())}"`);
      continue;
    }

    output.push(`${name}="${escapeHtmlAttribute(value)}"`);
  }
  return output;
}

function renderHtmlNode(node) {
  if (node.type === 'root') return node.children.map(renderHtmlNode).join('');
  if (node.type === 'text') return escapeHtmlText(node.value);

  if (HTML_DROP_TAGS.has(node.tag)) return '';
  const attributes = sanitizeHtmlAttributes(node.attributes);
  const open = `<${node.tag}${attributes.length > 0 ? ` ${attributes.join(' ')}` : ''}>`;
  const voidTags = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr']);
  if (voidTags.has(node.tag)) return open;
  return `${open}${node.children.map(renderHtmlNode).join('')}</${node.tag}>`;
}

export function sanitizeHtml(html) {
  if (typeof html !== 'string') return '';

  const source = html;
  const length = source.length;
  const output = [];
  const openStack = [];
  let index = 0;
  let dropDepth = 0;

  const appendText = (text) => {
    if (text && dropDepth === 0) output.push(escapeHtmlText(decodeHtmlEntitiesOnce(text)));
  };

  const closeThrough = (tagName) => {
    let matchIndex = -1;
    for (let i = openStack.length - 1; i >= 0; i -= 1) {
      if (openStack[i].tag === tagName) {
        matchIndex = i;
        break;
      }
    }
    if (matchIndex < 0) return;

    while (openStack.length > matchIndex) {
      const entry = openStack.pop();
      if (entry.drop) dropDepth = Math.max(0, dropDepth - 1);
      if (entry.emitted) output.push(`</${entry.tag}>`);
    }
  };

  while (index < length) {
    if (source[index] !== '<') {
      const nextTag = source.indexOf('<', index);
      const end = nextTag < 0 ? length : nextTag;
      appendText(source.slice(index, end));
      index = end;
      continue;
    }

    if (source.startsWith('<!--', index)) {
      const end = source.indexOf('-->', index + 4);
      index = end < 0 ? length : end + 3;
      continue;
    }

    if (source.startsWith('<!', index) || source.startsWith('<?', index)) {
      const end = source.indexOf('>', index);
      index = end < 0 ? length : end + 1;
      continue;
    }

    if (source[index + 1] === '/') {
      const closing = /^<\/\s*([A-Za-z][A-Za-z0-9-]*)/.exec(source.slice(index));
      if (!closing) {
        appendText('<');
        index += 1;
        continue;
      }
      const tagName = closing[1].toLowerCase();
      let end = index + closing[0].length;
      while (end < length && source[end] !== '>') end += 1;
      if (end < length) end += 1;
      closeThrough(tagName);
      index = end;
      continue;
    }

    const opening = /^<\s*([A-Za-z][A-Za-z0-9-]*)/.exec(source.slice(index));
    if (!opening) {
      appendText('<');
      index += 1;
      continue;
    }

    const tag = opening[1].toLowerCase();
    let cursor = index + opening[0].length;
    const attributes = [];
    let selfClosing = false;
    let closed = false;

    while (cursor < length) {
      while (cursor < length && /\s/.test(source[cursor])) cursor += 1;
      if (cursor >= length) break;
      if (source[cursor] === '>') {
        closed = true;
        cursor += 1;
        break;
      }
      if (source[cursor] === '/') {
        if (source[cursor + 1] === '>') {
          selfClosing = true;
          closed = true;
          cursor += 2;
          break;
        }
        cursor += 1;
        continue;
      }

      const nameStart = cursor;
      while (cursor < length && !/[\s=>/]/.test(source[cursor])) cursor += 1;
      const name = source.slice(nameStart, cursor);
      while (cursor < length && /\s/.test(source[cursor])) cursor += 1;

      let value = '';
      if (source[cursor] === '=') {
        cursor += 1;
        while (cursor < length && /\s/.test(source[cursor])) cursor += 1;
        if (source[cursor] === '"' || source[cursor] === "'") {
          const quote = source[cursor];
          const valueStart = cursor + 1;
          cursor += 1;
          while (cursor < length && source[cursor] !== quote) cursor += 1;
          value = decodeHtmlEntitiesOnce(source.slice(valueStart, cursor));
          if (cursor < length) cursor += 1;
        } else {
          const valueStart = cursor;
          while (cursor < length && !/[\s>]/.test(source[cursor])) cursor += 1;
          value = decodeHtmlEntitiesOnce(source.slice(valueStart, cursor));
        }
      }
      attributes.push({ name, value });
    }

    const isDroppedTag = HTML_DROP_TAGS.has(tag);
    const isVoid = HTML_VOID_TAGS.has(tag);

    if (isDroppedTag) {
      if (!isVoid) {
        openStack.push({ tag, drop: true, emitted: false });
        dropDepth += 1;
      }
    } else if (HTML_UNWRAP_TAGS.has(tag)) {
      if (!isVoid) openStack.push({ tag, drop: false, emitted: false });
    } else if (dropDepth > 0) {
      if (!isVoid) openStack.push({ tag, drop: false, emitted: false });
    } else {
      const safeAttributes = sanitizeHtmlAttributes(attributes);
      output.push(`<${tag}${safeAttributes.length > 0 ? ` ${safeAttributes.join(' ')}` : ''}>`);
      if (!isVoid && !selfClosing) openStack.push({ tag, drop: false, emitted: true });
    }

    index = cursor;
    if (!closed && cursor >= length) break;
  }

  while (openStack.length > 0) {
    const entry = openStack.pop();
    if (entry.emitted) output.push(`</${entry.tag}>`);
  }

  return output.join('');
}

const SAFE_CSS_PROPERTIES = new Set([
  'color', 'background-color', 'background', 'background-image', 'background-position',
  'background-size', 'background-repeat', 'background-attachment', 'background-origin',
  'background-clip', 'opacity', 'visibility', 'display', 'position', 'top', 'right',
  'bottom', 'left', 'z-index', 'width', 'min-width', 'max-width', 'height', 'min-height',
  'max-height', 'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left', 'border',
  'border-top', 'border-right', 'border-bottom', 'border-left', 'border-width',
  'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
  'border-style', 'border-top-style', 'border-right-style', 'border-bottom-style',
  'border-left-style', 'border-color', 'border-top-color', 'border-right-color',
  'border-bottom-color', 'border-left-color', 'border-radius', 'border-top-left-radius',
  'border-top-right-radius', 'border-bottom-right-radius', 'border-bottom-left-radius',
  'outline', 'outline-color', 'outline-style', 'outline-width', 'box-shadow', 'text-shadow',
  'font', 'font-family', 'font-size', 'font-weight', 'font-style', 'font-variant',
  'line-height', 'letter-spacing', 'word-spacing', 'text-align', 'text-decoration',
  'text-decoration-color', 'text-decoration-style', 'text-decoration-line', 'text-transform',
  'text-indent', 'white-space', 'word-break', 'overflow-wrap', 'vertical-align', 'direction',
  'unicode-bidi', 'list-style', 'list-style-type', 'list-style-position', 'list-style-image',
  'overflow', 'overflow-x', 'overflow-y', 'flex', 'flex-grow', 'flex-shrink', 'flex-basis',
  'flex-direction', 'flex-wrap', 'justify-content', 'align-items', 'align-self',
  'align-content', 'order', 'gap', 'row-gap', 'column-gap', 'grid-template-columns',
  'grid-template-rows', 'grid-column', 'grid-row', 'transform', 'transform-origin',
  'transition', 'transition-property', 'transition-duration', 'transition-timing-function',
  'transition-delay', 'animation', 'animation-name', 'animation-duration',
  'animation-timing-function', 'animation-delay', 'animation-iteration-count',
  'animation-direction', 'animation-fill-mode', 'cursor', 'pointer-events', 'user-select',
  'object-fit', 'object-position', 'border-collapse', 'border-spacing', 'table-layout',
  'caption-side', 'empty-cells', 'clear', 'float', 'content', 'quotes', 'resize',
]);

function removeCssComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\/|\/\*[\s\S]*$/g, '');
}

function decodeCssEscapesOnce(value) {
  let output = '';
  for (let i = 0; i < value.length; i += 1) {
    if (value[i] !== '\\' || i + 1 >= value.length) {
      output += value[i];
      continue;
    }
    let cursor = i + 1;
    let hex = '';
    while (cursor < value.length && hex.length < 6 && /[0-9a-fA-F]/.test(value[cursor])) {
      hex += value[cursor];
      cursor += 1;
    }
    if (hex.length > 0) {
      output += String.fromCodePoint(Number.parseInt(hex, 16));
      if (/[\t\n\r\f ]/.test(value[cursor] ?? '')) cursor += 1;
      i = cursor - 1;
    } else {
      output += value[cursor];
      i = cursor;
    }
  }
  return output;
}

function decodeCssEscapesDeep(value) {
  let current = String(value);
  for (let round = 0; round < 6; round += 1) {
    const decoded = decodeCssEscapesOnce(current);
    if (decoded === current) break;
    current = decoded;
  }
  return current;
}

function splitCssDeclarations(css) {
  const declarations = [];
  let start = 0;
  let depth = 0;
  let quote = null;
  for (let i = 0; i < css.length; i += 1) {
    const ch = css[i];
    if (quote) {
      if (ch === quote && css[i - 1] !== '\\') quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === '(') {
      depth += 1;
    } else if (ch === ')') {
      depth = Math.max(0, depth - 1);
    } else if (ch === ';' && depth === 0) {
      declarations.push(css.slice(start, i));
      start = i + 1;
    }
  }
  declarations.push(css.slice(start));
  return declarations;
}

function findCssColon(declaration) {
  let depth = 0;
  let quote = null;
  for (let i = 0; i < declaration.length; i += 1) {
    const ch = declaration[i];
    if (quote) {
      if (ch === quote && declaration[i - 1] !== '\\') quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === '(') depth += 1;
    else if (ch === ')') depth = Math.max(0, depth - 1);
    else if (ch === ':' && depth === 0) return i;
  }
  return -1;
}

function cssValueIsDangerous(normalizedValue) {
  const compact = normalizedValue.toLowerCase().replace(/\s+/g, '');
  return /url\(/.test(compact)
    || /expression\(/.test(compact)
    || /javascript:/.test(compact)
    || /vbscript:/.test(compact)
    || /data:/.test(compact)
    || /@(?:import|namespace)/.test(compact)
    || /-moz-binding/.test(compact)
    || /(?:^|[^a-z-])behavior(?:\(|$)/.test(compact)
    || /(?:^|[^a-z-])binding:/.test(compact);
}

export function sanitizeCss(css) {
  if (typeof css !== 'string') return '';
  const withoutComments = removeCssComments(css);
  const safeDeclarations = [];

  for (const declaration of splitCssDeclarations(withoutComments)) {
    const colon = findCssColon(declaration);
    if (colon < 0) continue;

    const rawProperty = declaration.slice(0, colon).trim();
    const rawValue = declaration.slice(colon + 1).trim();
    if (!rawProperty || !rawValue) continue;

    const property = decodeCssEscapesDeep(rawProperty).toLowerCase().replace(/\s+/g, '');
    const normalizedValue = decodeCssEscapesDeep(rawValue);

    const isCustomProperty = /^--[A-Za-z0-9_-]+$/.test(property);
    if (!isCustomProperty && !SAFE_CSS_PROPERTIES.has(property)) continue;
    if (/[<>{}]\0?/.test(normalizedValue) || normalizedValue.includes('\0')) continue;
    if (cssValueIsDangerous(normalizedValue)) continue;

    safeDeclarations.push(`${property}: ${rawValue}`);
  }

  return safeDeclarations.join('; ');
}

/* ------------------------------------------------------------------ */
/* Cycle enumeration shared by patrol handoff and module dependencies  */
/* ------------------------------------------------------------------ */

/* ------------------------------------------------------------------ */
/* Patrol clean entry point                                            */
/* ------------------------------------------------------------------ */

export function cleanPatrolConfig(config) {
  const removed = { endpoints: 0, grades: 0, policies: 0, keys: 0, headers: 0 };
  if (!config || typeof config !== 'object') {
    return { ok: false, config, removed, duplicate_towers: [], patrol_cycles: [] };
  }

  stripForbiddenDeep(config, removed);
  const policies = Array.isArray(config.patrolPolicies) ? config.patrolPolicies : [];

  const towerGroups = new Map();
  const zoneGraphs = new Map();

  for (const policy of policies) {
    if (!policy || typeof policy !== 'object') continue;

    if (typeof policy.towerCode === 'string') {
      const towerCode = normalizeTowerCode(policy.towerCode);
      policy.towerCode = towerCode;
      if (towerCode && typeof policy.forestZone === 'string' && typeof policy.sectorId === 'string') {
        if (!towerGroups.has(policy.forestZone)) towerGroups.set(policy.forestZone, new Map());
        const codes = towerGroups.get(policy.forestZone);
        if (!codes.has(towerCode)) codes.set(towerCode, new Set());
        codes.get(towerCode).add(policy.sectorId);
      }
    }

    if (hasOwn(policy, 'dangerGrades')) {
      if (!Array.isArray(policy.dangerGrades)) {
        removed.grades += 1;
        policy.dangerGrades = [];
      } else {
        const keptGrades = [];
        const seen = new Set();
        for (const grade of policy.dangerGrades) {
          if (typeof grade !== 'string') {
            removed.grades += 1;
            continue;
          }
          const normalized = grade.trim().toUpperCase();
          if (GRADE_PATTERN.test(normalized)) {
            if (!seen.has(normalized)) {
              seen.add(normalized);
              keptGrades.push(normalized);
            }
          } else {
            removed.grades += 1;
          }
        }
        policy.dangerGrades = keptGrades;
      }
    }

    if (hasOwn(policy, 'sensorBand')) {
      const normalized = typeof policy.sensorBand === 'string'
        ? policy.sensorBand.trim().toLowerCase()
        : '';
      if (SENSOR_BANDS.has(normalized)) {
        policy.sensorBand = normalized;
      } else {
        delete policy.sensorBand;
        removed.policies += 1;
      }
    }

    cleanEndpointField(policy, 'hotspotPushUrl', false, removed);
    cleanEndpointField(policy, 'patrolTrackUrl', true, removed);
    cleanEndpointField(policy, 'firebreakMapUrl', true, removed);
    sanitizeUplinkHeaders(policy, removed);

    if (typeof policy.fireNoticeHtml === 'string') {
      policy.fireNoticeHtml = sanitizeHtml(policy.fireNoticeHtml);
    }
    if (typeof policy.evacRouteHtml === 'string') {
      policy.evacRouteHtml = sanitizeHtml(policy.evacRouteHtml);
    }
    if (typeof policy.patrolOverlayCss === 'string') {
      policy.patrolOverlayCss = sanitizeCss(policy.patrolOverlayCss);
    }

    const zone = typeof policy.forestZone === 'string' ? policy.forestZone : '';
    const sectorId = typeof policy.sectorId === 'string' ? policy.sectorId : null;
    if (sectorId) {
      if (!zoneGraphs.has(zone)) zoneGraphs.set(zone, new Map());
      const graph = zoneGraphs.get(zone);
      if (!graph.has(sectorId)) graph.set(sectorId, new Set());
      if (Array.isArray(policy.handoffSectors)) {
        for (const target of policy.handoffSectors) {
          if (typeof target === 'string' && target.length > 0) graph.get(sectorId).add(target);
        }
      }
    }
  }

  const duplicateTowers = [];
  for (const [forestZone, codes] of towerGroups) {
    const reports = [];
    for (const [towerCode, sectorIds] of codes) {
      if (sectorIds.size >= 2) {
        reports.push({
          forestZone,
          towerCode,
          sectorIds: [...sectorIds].sort(compareCode),
        });
      }
    }
    reports.sort((a, b) => compareCode(a.forestZone, b.forestZone) || compareCode(a.towerCode, b.towerCode));
    duplicateTowers.push(...reports);
  }
  duplicateTowers.sort((a, b) => compareCode(a.forestZone, b.forestZone) || compareCode(a.towerCode, b.towerCode));

  const patrolCycles = [];
  for (const [forestZone, rawGraph] of zoneGraphs) {
    const graph = new Map();
    for (const [sectorId, targets] of rawGraph) {
      const safeTargets = new Set();
      for (const target of targets) {
        if (rawGraph.has(target)) safeTargets.add(target);
      }
      graph.set(sectorId, safeTargets);
    }
    for (const sectors of enumerateDirectedCycles(graph)) {
      patrolCycles.push({ forestZone, sectors });
    }
  }
  patrolCycles.sort((a, b) => compareCode(a.forestZone, b.forestZone) || compareStringArrays(a.sectors, b.sectors));

  return { ok: true, config, removed, duplicate_towers: duplicateTowers, patrol_cycles: patrolCycles };
}

/* ------------------------------------------------------------------ */
/* Forestry release audit                                              */
/* ------------------------------------------------------------------ */

function resolveReference(root, rawReference) {
  if (typeof rawReference !== 'string' || rawReference.length === 0 || rawReference.includes('\0')) {
    return null;
  }
  let target;
  try {
    target = resolve(root, rawReference);
  } catch {
    return null;
  }
  const rootPath = resolve(root);
  if (target !== rootPath && !target.startsWith(`${rootPath}${sep}`)) return null;
  return target;
}

function isOrdinaryReference(root, target) {
  const rootPath = resolve(root);
  const relativePath = relative(rootPath, target);
  if (relativePath.startsWith('..') || relativePath === '..') return false;

  let cursor = rootPath;
  for (const part of relativePath.split(sep)) {
    if (!part || part === '.') continue;
    cursor = join(cursor, part);
    try {
      if (lstatSync(cursor).isSymbolicLink()) return false;
    } catch {
      return false;
    }
  }

  try {
    return statSync(target).isFile();
  } catch {
    return false;
  }
}

function walkRegularFiles(root) {
  const files = [];
  const stack = [root];
  while (stack.length > 0) {
    const directory = stack.pop();
    let entries;
    try {
      entries = readdirSync(directory, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const fullPath = join(directory, entry.name);
      if (entry.isSymbolicLink()) continue;
      if (entry.isDirectory()) {
        stack.push(fullPath);
      } else if (entry.isFile()) {
        files.push(toPosixPath(relative(root, fullPath)));
      }
    }
  }
  return files;
}

function isScriptPath(path) {
  return /\.(?:mjs|cjs|js|jsx|ts|tsx)$/i.test(path);
}

function decodeCanonicalBase64(encoded, expectedBytes) {
  const expectedLength = 4 * Math.ceil(expectedBytes / 3);
  if (encoded.length !== expectedLength) return null;
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(encoded)) return null;

  const padding = expectedBytes % 3 === 0 ? 0 : 3 - (expectedBytes % 3);
  if (padding === 0 && encoded.includes('=')) return null;
  if (padding === 1 && !/[^=]=/.test(encoded)) return null;
  if (padding === 2 && !/[^=]==$/.test(encoded)) return null;

  let decoded;
  try {
    decoded = Buffer.from(encoded, 'base64');
  } catch {
    return null;
  }
  if (decoded.length !== expectedBytes) return null;
  if (decoded.toString('base64') !== encoded) return null;
  return decoded;
}

function checkSri(seal, content) {
  if (typeof seal !== 'string' || seal.trim().length === 0) return 'absent';

  const tokens = seal.trim().split(/\s+/);
  const parsedTokens = [];

  for (const token of tokens) {
    const match = /^([A-Za-z0-9]+)-([\s\S]+)$/.exec(token);
    if (!match) {
      parsedTokens.push({ supported: false, malformed: true });
      continue;
    }
    const algorithm = match[1].toLowerCase();
    const encoded = match[2];
    const specification = SRI_ALGORITHMS[algorithm];
    if (!specification) {
      parsedTokens.push({ supported: false, malformed: false });
      continue;
    }
    const digest = decodeCanonicalBase64(encoded, specification.bytes);
    parsedTokens.push({
      supported: true,
      algorithm,
      strength: specification.strength,
      malformed: digest === null,
      digest,
    });
  }

  const supported = parsedTokens.filter((token) => token.supported);
  if (supported.length === 0) {
    return parsedTokens.some((token) => token.malformed) ? 'invalid' : 'weak';
  }

  const strongest = Math.max(...supported.map((token) => token.strength));
  const strongestTokens = supported.filter((token) => token.strength === strongest);
  const algorithm = Object.keys(SRI_ALGORITHMS).find((name) => SRI_ALGORITHMS[name].strength === strongest);
  const actual = createHash(algorithm).update(content).digest();
  const validStrongest = strongestTokens.filter((token) => !token.malformed);
  if (validStrongest.some((token) => token.digest.equals(actual))) return null;
  if (strongestTokens.some((token) => token.malformed)) return 'invalid';
  return 'different';
}

/* ---------------- SourceMap v3 tracing ---------------- */

function decodeVlqSegment(segment) {
  const values = [];
  let shift = 0;
  let accumulated = 0;

  for (const character of segment) {
    const digit = BASE64_ALPHABET.indexOf(character);
    if (digit < 0) throw new Error('invalid VLQ character');
    const continuation = digit & 32;
    accumulated += (digit & 31) * (2 ** shift);
    if (continuation === 0) {
      const signed = accumulated & 1 ? -(accumulated >> 1) : accumulated >> 1;
      values.push(signed);
      accumulated = 0;
      shift = 0;
    } else {
      shift += 5;
    }
  }
  if (shift !== 0) throw new Error('unterminated VLQ');
  return values;
}

function parseSourceMapMappings(mappings) {
  if (typeof mappings !== 'string' || mappings.length === 0) return [];
  const lines = mappings.split(';');
  const parsedLines = [];
  const state = { sourceIndex: 0, originalLine: 0, originalColumn: 0, nameIndex: 0 };

  for (const line of lines) {
    const snapshot = { ...state };
    const segments = [];
    let generatedColumn = 0;

    try {
      if (line.length > 0) {
        for (const rawSegment of line.split(',')) {
          if (rawSegment.length === 0) continue;
          const values = decodeVlqSegment(rawSegment);
          if (values.length !== 1 && values.length !== 4 && values.length !== 5) {
            throw new Error('invalid segment field count');
          }
          generatedColumn += values[0];
          const segment = { generatedColumn, hasSource: false };

          if (values.length >= 4) {
            state.sourceIndex += values[1];
            state.originalLine += values[2];
            state.originalColumn += values[3];
            segment.hasSource = true;
            segment.sourceIndex = state.sourceIndex;
            segment.originalLine = state.originalLine;
            segment.originalColumn = state.originalColumn;
            if (values.length === 5) {
              state.nameIndex += values[4];
              segment.nameIndex = state.nameIndex;
            }
          }
          segments.push(segment);
        }
      }
      parsedLines.push(segments);
    } catch {
      Object.assign(state, snapshot);
      parsedLines.push([]);
    }
  }

  return parsedLines;
}

function parseDataUrlMap(url) {
  const comma = url.indexOf(',');
  if (comma < 0) return null;
  const metadata = url.slice(5, comma);
  const payload = url.slice(comma + 1);
  let text;
  if (/(?:^|;)\s*base64(?:;|$)/i.test(metadata)) {
    text = Buffer.from(payload, 'base64').toString('utf8');
  } else {
    try {
      text = decodeURIComponent(payload);
    } catch {
      text = payload;
    }
  }
  return JSON.parse(text);
}

function loadMapDocument(reference, baseDirectory, cache) {
  if (/^data:/i.test(reference)) {
    const document = parseDataUrlMap(reference);
    return document ? { document, baseDirectory } : null;
  }

  let pathReference = reference.split(/[?#]/, 1)[0];
  let mapPath;
  if (/^file:\/\//i.test(pathReference)) {
    try {
      mapPath = fileURLToPath(pathReference);
    } catch {
      return null;
    }
  } else if (/^[a-z][a-z0-9+.-]*:/i.test(pathReference)) {
    return null; // Static audit does not perform network retrieval.
  } else {
    mapPath = resolve(baseDirectory, pathReference);
  }

  const cached = cache.get(mapPath);
  if (cached === undefined) {
    try {
      const document = JSON.parse(readFileSync(mapPath, 'utf8'));
      cache.set(mapPath, document);
      return { document, baseDirectory: dirname(mapPath) };
    } catch {
      cache.set(mapPath, null);
      return null;
    }
  }
  return cached ? { document: cached, baseDirectory: dirname(mapPath) } : null;
}

function resolveOriginalPath(sourceRoot, source, mapBaseDirectory, rootDirectory) {
  if (typeof source !== 'string' || source.length === 0) return null;
  if (/^[a-z][a-z0-9+.-]*:/i.test(source) || source.startsWith('/')) return source;

  let absoluteSource;
  if (typeof sourceRoot === 'string' && sourceRoot.length > 0) {
    if (/^[a-z][a-z0-9+.-]*:/i.test(sourceRoot)) {
      try {
        return new URL(source, sourceRoot).href;
      } catch {
        return `${sourceRoot}/${source}`;
      }
    }
    if (sourceRoot.startsWith('/')) {
      absoluteSource = resolve(sourceRoot, source);
    } else {
      absoluteSource = resolve(join(mapBaseDirectory, sourceRoot), source);
    }
  } else {
    absoluteSource = resolve(mapBaseDirectory, source);
  }

  const rootPath = resolve(rootDirectory);
  return toPosixPath(relative(rootPath, absoluteSource));
}

function buildMapTrace(mapDocument, baseDirectory, rootDirectory, cache) {
  const records = [];

  const walk = (document, base, lineShift, columnShift) => {
    if (!document || typeof document !== 'object') return;

    if (Array.isArray(document.sections) && document.sections.length > 0) {
      for (const section of document.sections) {
        if (!section || typeof section !== 'object') continue;
        const offset = section.offset && typeof section.offset === 'object' ? section.offset : {};
        let child = section.map;
        let childBase = base;

        if (typeof child === 'string' || (!child && typeof section.url === 'string')) {
          const reference = typeof child === 'string' ? child : section.url;
          const loaded = loadMapDocument(reference, base, cache);
          if (!loaded) continue;
          child = loaded.document;
          childBase = loaded.baseDirectory;
        }

        if (child) {
          walk(
            child,
            childBase,
            lineShift + (Number.isInteger(offset.line) ? offset.line : Number(offset.line) || 0),
            columnShift + (Number.isInteger(offset.column) ? offset.column : Number(offset.column) || 0),
          );
        }
      }
      return;
    }

    const lines = parseSourceMapMappings(document.mappings);
    const sourceRoot = typeof document.sourceRoot === 'string' ? document.sourceRoot : '';
    const sources = Array.isArray(document.sources) ? document.sources : [];
    const sourcesContent = Array.isArray(document.sourcesContent) ? document.sourcesContent : null;

    lines.forEach((segments, localLine) => {
      for (const segment of segments) {
        const generatedLine = lineShift + localLine;
        const generatedColumn = segment.generatedColumn + (localLine === 0 ? columnShift : 0);
        let originalPath = null;
        let content = null;

        if (segment.hasSource) {
          const source = sources[segment.sourceIndex];
          content = sourcesContent ? sourcesContent[segment.sourceIndex] : null;
          originalPath = resolveOriginalPath(sourceRoot, source, base, rootDirectory);
        }

        records.push({
          generatedLine,
          generatedColumn,
          hasSource: segment.hasSource,
          originalLine: segment.originalLine ?? null,
          originalColumn: segment.originalColumn ?? null,
          originalPath,
          content,
        });
      }
    });
  };

  walk(mapDocument, baseDirectory, 0, 0);
  records.sort((a, b) => a.generatedLine - b.generatedLine || a.generatedColumn - b.generatedColumn);

  const byLine = new Map();
  for (const record of records) {
    if (!byLine.has(record.generatedLine)) byLine.set(record.generatedLine, []);
    byLine.get(record.generatedLine).push(record);
  }
  return { byLine };
}

function findLastSourceMappingDeclaration(text) {
  const declarations = [];
  const linePattern = /\/\/\s*[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\s'"]+)/gi;
  let match;
  while ((match = linePattern.exec(text)) !== null) {
    declarations.push({ index: match.index, url: match[1] });
  }

  const blockPattern = /\/\*[^*]*?[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^*]+?)\s*\*\//gi;
  while ((match = blockPattern.exec(text)) !== null) {
    declarations.push({ index: match.index, url: match[1].trim() });
  }

  if (declarations.length === 0) return null;
  declarations.sort((a, b) => a.index - b.index);
  return declarations[declarations.length - 1];
}

function findSegmentAtOrBefore(trace, generatedLine, generatedColumn) {
  const segments = trace.byLine.get(generatedLine);
  if (!segments || segments.length === 0) return null;

  let low = 0;
  let high = segments.length - 1;
  let selected = null;
  while (low <= high) {
    const middle = (low + high) >> 1;
    if (segments[middle].generatedColumn <= generatedColumn) {
      selected = segments[middle];
      low = middle + 1;
    } else {
      high = middle - 1;
    }
  }
  return selected;
}

function lineColumnFromIndex(text, index) {
  let row = 1;
  let lineStart = 0;
  for (let i = 0; i < index; i += 1) {
    if (text[i] === '\n') {
      row += 1;
      lineStart = i + 1;
    } else if (text[i] === '\r') {
      if (text[i + 1] !== '\n') {
        row += 1;
        lineStart = i + 1;
      }
    }
  }
  return { row, column: index - lineStart + 1 };
}

function sourceContentConfirms(content, originalLine, originalColumn, credential) {
  if (typeof content !== 'string' || !Number.isInteger(originalLine) || !Number.isInteger(originalColumn)) {
    return false;
  }
  const lines = content.split('\n');
  if (originalLine < 0 || originalLine >= lines.length) return false;
  const line = lines[originalLine];
  if (originalColumn < 0 || originalColumn + credential.length > line.length) return false;
  return line.slice(originalColumn, originalColumn + credential.length) === credential;
}

function scanScriptForFireKeys(job, text, rootDirectory, mapCache, output) {
  const credentialPattern = new RegExp(FIRE_KEY_SOURCE, 'g');
  const declaration = findLastSourceMappingDeclaration(text);
  let trace = { byLine: new Map() };

  if (declaration) {
    try {
      const loaded = loadMapDocument(declaration.url, dirname(job.absolutePath), mapCache);
      if (loaded) {
        trace = buildMapTrace(loaded.document, loaded.baseDirectory, rootDirectory, mapCache);
      }
    } catch {
      trace = { byLine: new Map() };
    }
  }

  let match;
  while ((match = credentialPattern.exec(text)) !== null) {
    const position = lineColumnFromIndex(text, match.index);
    const item = {
      bundle: job.relativePath,
      generated_row: position.row,
      generated_col: position.column,
      original_path: null,
      original_row: null,
      original_col: null,
      confirmed: false,
    };

    const segment = findSegmentAtOrBefore(trace, position.row - 1, position.column - 1);
    if (segment && segment.hasSource && segment.originalPath &&
        Number.isInteger(segment.originalLine) && Number.isInteger(segment.originalColumn)) {
      item.original_path = segment.originalPath;
      item.original_row = segment.originalLine + 1;
      item.original_col = segment.originalColumn + 1;
      item.confirmed = sourceContentConfirms(
        segment.content,
        segment.originalLine,
        segment.originalColumn,
        match[0],
      );
    }

    output.push(item);
  }
}

/* ------------------------------------------------------------------ */
/* Audit entry point                                                   */
/* ------------------------------------------------------------------ */

export function auditForestryRelease(directory) {
  const root = resolve(directory);
  const manifestPath = join(root, 'forestry-ui-manifest.json');
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  const modules = manifest && typeof manifest.canopyModules === 'object' &&
    manifest.canopyModules !== null && !Array.isArray(manifest.canopyModules)
    ? manifest.canopyModules
    : {};

  const brokenRefSet = new Set();
  const brokenRefs = [];
  const referencedPaths = new Set();
  const scriptJobs = [];
  const dependencyGraph = new Map();

  for (const [moduleId, module] of Object.entries(modules)) {
    if (!module || typeof module !== 'object') {
      dependencyGraph.set(moduleId, new Set());
      continue;
    }
    dependencyGraph.set(moduleId, new Set());

    const references = [];
    if (typeof module.bundle === 'string' && module.bundle.trim().length > 0) {
      references.push({ raw: module.bundle, kind: 'bundle', seal: module.seal });
    }
    if (Array.isArray(module.resources)) {
      for (const resource of module.resources) {
        if (typeof resource === 'string' && resource.trim().length > 0) {
          references.push({ raw: resource, kind: 'resource', seal: null });
        }
      }
    }

    for (const reference of references) {
      const absolutePath = resolveReference(root, reference.raw);
      if (!absolutePath || !isOrdinaryReference(root, absolutePath)) {
        const key = `${moduleId}\u0000${reference.raw}`;
        if (!brokenRefSet.has(key)) {
          brokenRefSet.add(key);
          brokenRefs.push({ module: moduleId, resource: reference.raw });
        }
        continue;
      }

      const relativePath = toPosixPath(relative(root, absolutePath));
      referencedPaths.add(relativePath);
      if (reference.kind === 'bundle' || isScriptPath(relativePath)) {
        scriptJobs.push({
          module: moduleId,
          rawReference: reference.raw,
          relativePath,
          absolutePath,
          isBundle: reference.kind === 'bundle',
          seal: reference.seal,
        });
      }
    }

    if (Array.isArray(module.requires)) {
      for (const requiredId of module.requires) {
        if (typeof requiredId === 'string' && hasOwn(modules, requiredId)) {
          dependencyGraph.get(moduleId).add(requiredId);
        }
      }
    }
  }

  brokenRefs.sort((a, b) => compareCode(a.module, b.module) || compareCode(a.resource, b.resource));

  const sriIssues = [];
  const fireKeyOrigins = [];
  const mapCache = new Map();

  for (const job of scriptJobs) {
    let content;
    try {
      content = readFileSync(job.absolutePath);
    } catch {
      continue;
    }

    if (job.isBundle) {
      const problem = checkSri(job.seal, content);
      if (problem) {
        sriIssues.push({ module: job.module, resource: job.rawReference, problem });
      }
    }

    scanScriptForFireKeys(job, content.toString('utf8'), root, mapCache, fireKeyOrigins);
  }

  sriIssues.sort((a, b) =>
    compareCode(a.module, b.module) || compareCode(a.resource, b.resource) || compareCode(a.problem, b.problem));

  const looseAssets = [];
  for (const relativePath of walkRegularFiles(root)) {
    if (relativePath === 'forestry-ui-manifest.json') continue;
    if (/\.map$/i.test(relativePath)) continue;
    if (!referencedPaths.has(relativePath)) looseAssets.push(relativePath);
  }
  looseAssets.sort(compareCode);

  const moduleCycles = enumerateDirectedCycles(dependencyGraph);
  fireKeyOrigins.sort((a, b) =>
    compareCode(a.bundle, b.bundle)
    || a.generated_row - b.generated_row
    || a.generated_col - b.generated_col);

  return {
    ok: true,
    broken_refs: brokenRefs,
    sri_issues: sriIssues,
    loose_assets: looseAssets,
    module_cycles: moduleCycles,
    fire_key_origins: fireKeyOrigins,
  };
}

function auditBenchTarget(directory) {
  const root = resolve(directory);
  if (existsSync(join(root, 'forestry-ui-manifest.json'))) {
    return auditForestryRelease(root);
  }

  let shardDirectories = [];
  try {
    shardDirectories = readdirSync(root, { withFileTypes: true })
      .filter((entry) => entry.isDirectory() && existsSync(join(root, entry.name, 'forestry-ui-manifest.json')))
      .map((entry) => join(root, entry.name))
      .sort(compareCode);
  } catch {
    shardDirectories = [];
  }

  if (shardDirectories.length === 0) return auditForestryRelease(root);

  const results = shardDirectories.map((shard) => auditForestryRelease(shard));
  return {
    ok: true,
    broken_refs: results.flatMap((result) => result.broken_refs),
    sri_issues: results.flatMap((result) => result.sri_issues),
    loose_assets: results.flatMap((result) => result.loose_assets),
    module_cycles: results.flatMap((result) => result.module_cycles),
    fire_key_origins: results.flatMap((result) => result.fire_key_origins),
  };
}

/* ------------------------------------------------------------------ */
/* Benchmark and CLI                                                   */
/* ------------------------------------------------------------------ */

export function benchFireguard(configPath, releaseDirectory) {
  const started = process.hrtime.bigint();
  const cleaned = cleanPatrolConfig(readJson(configPath));
  const audited = auditBenchTarget(releaseDirectory);
  const seconds = Number(process.hrtime.bigint() - started) / 1e9;
  const rssBytes = process.resourceUsage().maxRSS * 1024;

  return {
    ok: true,
    policy_count: Array.isArray(cleaned.config?.patrolPolicies) ? cleaned.config.patrolPolicies.length : 0,
    removed: cleaned.removed,
    duplicate_towers: cleaned.duplicate_towers.length,
    patrol_cycles: cleaned.patrol_cycles.length,
    broken_refs: audited.broken_refs.length,
    sri_issues: audited.sri_issues.length,
    loose_assets: audited.loose_assets.length,
    module_cycles: audited.module_cycles.length,
    fire_key_origins: audited.fire_key_origins.length,
    seconds,
    rss_bytes: rssBytes,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const [action, firstArgument, secondArgument] = process.argv.slice(2);

  if (action === 'clean' && firstArgument && !secondArgument) {
    process.stdout.write(`${JSON.stringify(cleanPatrolConfig(readJson(firstArgument)))}\n`);
  } else if (action === 'audit' && firstArgument && !secondArgument) {
    process.stdout.write(`${JSON.stringify(auditForestryRelease(firstArgument))}\n`);
  } else if (action === 'bench' && firstArgument && secondArgument) {
    process.stdout.write(`${JSON.stringify(benchFireguard(firstArgument, secondArgument))}\n`);
  } else {
    process.stderr.write('Usage: fireguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY\n');
    process.exitCode = 1;
  }
}
