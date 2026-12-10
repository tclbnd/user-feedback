#!/usr/bin/env node
import { readFileSync, readdirSync, existsSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep, posix } from 'node:path';
import { createHash } from 'node:crypto';
import { performance } from 'node:perf_hooks';

const ALLOWED_MODES = new Set(['SEEDING', 'SPRAYING', 'MAPPING', 'SCOUTING', 'RETURN']);
const ALLOWED_DATUMS = new Set(['wgs84', 'cgcs2000', 'rtk-local']);
const PROTO_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const RESERVED_HEADERS = new Set([
  'authorization', 'connection', 'content-length', 'cookie', 'expect', 'host',
  'keep-alive', 'origin', 'referer', 'set-cookie', 'te', 'trailer',
  'transfer-encoding', 'upgrade', 'via',
]);
const SUPPORTED_SRI = Object.freeze({ sha256: 32, sha384: 48, sha512: 64 });
const SRI_RANK = Object.freeze({ sha256: 1, sha384: 2, sha512: 3 });

const isObject = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const compareCodeUnit = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const sortStrings = (values) => [...values].sort(compareCodeUnit);

function normalizeMissionCode(value) {
  return String(value ?? '')
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .toUpperCase();
}

function decodePercentLayers(input, maxRounds = 12) {
  let current = String(input);
  for (let round = 0; round < maxRounds; round += 1) {
    if (!current.includes('%')) break;
    let output = '';
    let changed = false;
    for (let i = 0; i < current.length; i += 1) {
      if (current[i] === '%' && /^[0-9a-fA-F]{2}$/.test(current.slice(i + 1, i + 3))) {
        output += String.fromCharCode(parseInt(current.slice(i + 1, i + 3), 16));
        i += 2;
        changed = true;
      } else {
        output += current[i];
      }
    }
    if (!changed || output === current) break;
    current = output;
  }
  return current;
}

function isSafeSitePath(pathPart) {
  if (typeof pathPart !== 'string' || !pathPart.startsWith('/') || pathPart.startsWith('//')) return false;
  if (/[\0\r\n]/.test(pathPart)) return false;
  const decoded = decodePercentLayers(pathPart);
  if (/[\0-\u001f\u007f]/.test(decoded)) return false;
  return decoded.split(/[/\\]/).every((segment) => segment !== '..');
}

function parseIpv4Literal(input) {
  if (typeof input !== 'string' || !input.length) return null;
  const source = input.trim();
  if (!/^[0-9a-fA-FxX.]+$/.test(source)) return null;
  const parts = source.split('.');
  if (parts.length < 1 || parts.length > 4 || parts.some((part) => part.length === 0)) return null;
  const widths = parts.length === 1 ? [32]
    : parts.length === 2 ? [8, 24]
      : parts.length === 3 ? [8, 8, 16]
        : [8, 8, 8, 8];
  const numbers = [];
  for (let i = 0; i < parts.length; i += 1) {
    const part = parts[i];
    let value;
    if (/^0x[0-9a-f]+$/i.test(part)) {
      value = Number.parseInt(part, 16);
    } else if (/^0[0-9]+$/.test(part)) {
      if (!/^0[0-7]+$/.test(part)) return null;
      value = Number.parseInt(part, 8);
    } else if (/^[0-9]+$/.test(part)) {
      value = Number.parseInt(part, 10);
    } else {
      return null;
    }
    const width = widths[i];
    if (!Number.isSafeInteger(value) || value < 0 || value > 2 ** width - 1) return null;
    numbers.push(value);
  }
  let value = 0;
  for (let i = 0; i < numbers.length; i += 1) value = (value << widths[i]) | numbers[i];
  const bytes = [(value >>> 24) & 255, (value >>> 16) & 255, (value >>> 8) & 255, value & 255];
  const canonical = parts.length === 4
    && parts.every((part) => /^(0|[1-9][0-9]*)$/.test(part))
    && bytes.join('.') === source;
  return { bytes, canonical };
}

function ipv4SafetyReason(bytes) {
  const [a, b, c] = bytes;
  if (a === 0) return 'reserved-ipv4';
  if (a === 10) return 'private-ipv4';
  if (a === 127) return 'loopback-ipv4';
  if (a === 100 && b >= 64 && b <= 127) return 'cg-nat-ipv4';
  if (a === 169 && b === 254) return 'link-local-ipv4';
  if (a === 172 && (b & 0xf0) === 16) return 'private-ipv4';
  if (a === 192 && b === 168) return 'private-ipv4';
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return 'reserved-ipv4';
  if (a === 192 && b === 88 && c === 99) return 'reserved-ipv4';
  if (a === 198 && (b === 18 || b === 19)) return 'benchmark-ipv4';
  if (a === 198 && b === 51 && c === 100) return 'documentation-ipv4';
  if (a === 203 && b === 0 && c === 113) return 'documentation-ipv4';
  if (a >= 224) return 'reserved-ipv4';
  return null;
}

function parseIpv6Literal(input) {
  if (typeof input !== 'string' || !input.length) return null;
  let text = input.trim().replace(/^\[|\]$/g, '');
  const zoneIndex = text.indexOf('%');
  if (zoneIndex >= 0) text = text.slice(0, zoneIndex);
  let embedded4 = null;
  if (text.includes('.')) {
    const lastDot = text.lastIndexOf('.');
    const colonBeforeV4 = text.lastIndexOf(':', lastDot);
    if (colonBeforeV4 < 0) return null;
    const v4 = parseIpv4Literal(text.slice(colonBeforeV4 + 1));
    if (!v4) return null;
    embedded4 = v4;
    const high = (v4.bytes[0] << 8) | v4.bytes[1];
    const low = (v4.bytes[2] << 8) | v4.bytes[3];
    text = `${text.slice(0, colonBeforeV4 + 1)}${high.toString(16)}:${low.toString(16)}`;
  }
  let groups;
  if (text.includes('::')) {
    const marker = text.indexOf('::');
    const leftText = text.slice(0, marker);
    const rightText = text.slice(marker + 2);
    const left = leftText ? leftText.split(':') : [];
    const right = rightText ? rightText.split(':') : [];
    if (left.length + right.length > 8) return null;
    groups = [...left, ...Array(8 - left.length - right.length).fill(0), ...right];
  } else {
    groups = text.split(':');
  }
  if (groups.length !== 8) return null;
  const parsed = [];
  for (const group of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(group)) return null;
    parsed.push(Number.parseInt(group, 16));
  }
  return { groups: parsed, embedded4 };
}

function ipv4GroupsReason(high, low, label) {
  const reason = ipv4SafetyReason([(high >> 8) & 255, high & 255, (low >> 8) & 255, low & 255]);
  return reason ? `${label}-${reason}` : null;
}

function classifyIpv6(parsed) {
  const g = parsed.groups;
  if (parsed.embedded4 && !parsed.embedded4.canonical) return { ok: false, reason: 'noncanonical-ipv4-in-ipv6' };
  const zeroRange = (start, end) => g.slice(start, end).every((value) => value === 0);
  const checkPair = (highIndex, lowIndex, label) => {
    const reason = ipv4GroupsReason(g[highIndex], g[lowIndex], label);
    return reason ? { ok: false, reason } : { ok: true, kind: 'public-ipv6' };
  };

  if (zeroRange(0, 5) && g[5] === 0xffff) return checkPair(6, 7, 'ipv6-mapped');
  if (zeroRange(0, 4) && g[4] === 0xffff && g[5] === 0) return checkPair(6, 7, 'ipv6-translated');
  if (zeroRange(0, 6)) return checkPair(6, 7, 'ipv4-compatible');
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0001) {
    return { ok: false, reason: 'nat64-local-use' };
  }
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return checkPair(6, 7, 'nat64');
  }
  if (g[0] === 0x2002) return checkPair(1, 2, '6to4');
  if (g[0] === 0x2001 && g[1] === 0x0000) {
    const serverReason = ipv4GroupsReason(g[2], g[3], 'teredo-server');
    if (serverReason) return { ok: false, reason: serverReason };
    const clientReason = ipv4GroupsReason(g[6], g[7], 'teredo-client');
    if (clientReason) return { ok: false, reason: clientReason };
  }
  if ((g[0] & 0xffc0) === 0xfe80) return { ok: false, reason: 'link-local-ipv6' };
  if ((g[0] & 0xfe00) === 0xfc00) return { ok: false, reason: 'unique-local-ipv6' };
  if ((g[0] & 0xff00) === 0xff00) return { ok: false, reason: 'multicast-ipv6' };
  if (g[0] === 0x2001 && g[1] === 0x0db8) return { ok: false, reason: 'documentation-ipv6' };
  if (g[0] === 0x2001 && g[1] === 0x0002) return { ok: false, reason: 'benchmark-ipv6' };
  if (g[0] === 0x0100 && zeroRange(1, 8)) return { ok: false, reason: 'discard-ipv6' };
  if ((g[0] & 0xe000) !== 0x2000) return { ok: false, reason: 'reserved-ipv6' };
  return { ok: true, kind: 'public-ipv6' };
}

function classifyHost(host) {
  if (typeof host !== 'string' || !host) return { ok: false, reason: 'empty-host' };
  const text = host.trim().replace(/^\[|\]$/g, '');
  const ipv4 = parseIpv4Literal(text);
  if (ipv4) {
    if (!ipv4.canonical) return { ok: false, reason: 'noncanonical-ipv4' };
    const reason = ipv4SafetyReason(ipv4.bytes);
    return reason ? { ok: false, reason } : { ok: true, kind: 'public-ipv4' };
  }
  if (text.includes(':')) {
    const ipv6 = parseIpv6Literal(text);
    if (!ipv6) return { ok: false, reason: 'invalid-ipv6' };
    return classifyIpv6(ipv6);
  }
  const domain = text.toLowerCase().replace(/\.$/, '');
  if (domain === 'localhost' || domain === 'ip6-localhost' || domain === 'ip6-loopback'
    || domain.endsWith('.localhost')) {
    return { ok: false, reason: 'local-hostname' };
  }
  const localSuffixes = ['.local', '.internal', '.lan', '.home', '.home.arpa', '.localdomain', '.corp', '.test', '.invalid'];
  if (localSuffixes.some((suffix) => domain.endsWith(suffix))) return { ok: false, reason: 'local-hostname' };
  if (!domain.includes('.') || domain.includes('..')) return { ok: false, reason: 'single-label-hostname' };
  return { ok: true, kind: 'domain' };
}

function extractRawAuthority(raw) {
  const match = /^[a-z][a-z0-9+.-]*:\/\/([^/?#]*)/i.exec(raw);
  if (!match) return null;
  const authority = match[1];
  const at = authority.lastIndexOf('@');
  const hostPort = at >= 0 ? authority.slice(at + 1) : authority;
  if (hostPort.startsWith('[')) {
    const end = hostPort.indexOf(']');
    if (end < 0) return { authority, host: hostPort, rawPathStart: match[0].length };
    return { authority, host: hostPort.slice(0, end + 1), rawPathStart: match[0].length };
  }
  const colon = hostPort.lastIndexOf(':');
  const host = colon >= 0 && /^\d+$/.test(hostPort.slice(colon + 1)) ? hostPort.slice(0, colon) : hostPort;
  return { authority, host, rawPathStart: match[0].length };
}

function endpointKindForKey(key) {
  const normalized = String(key).toLowerCase().replace(/[_-]/g, '');
  if (/telemetry|sink|uplink|report|beacon|ingest/.test(normalized)) return 'telemetry';
  if (/weather|tile|wind|meteor|spray|guide|asset|image|icon|map/.test(normalized)) return 'asset';
  return 'generic';
}

function validateEndpoint(raw, key) {
  const kind = endpointKindForKey(key);
  if (typeof raw !== 'string' || !raw.trim()) return { ok: false, reason: 'empty-endpoint' };
  if (/[\0\r\n]/.test(raw)) return { ok: false, reason: 'control-character-endpoint' };
  let cut = raw.length;
  for (const marker of ['?', '#']) {
    const index = raw.indexOf(marker);
    if (index >= 0) cut = Math.min(cut, index);
  }
  const pathPart = raw.slice(0, cut);
  if (pathPart.startsWith('/')) {
    if (!isSafeSitePath(pathPart)) return { ok: false, reason: 'unsafe-site-path' };
    if (kind === 'telemetry') return { ok: false, reason: 'telemetry-requires-public-https' };
    return { ok: true, value: raw };
  }
  let url;
  try {
    url = new URL(raw);
  } catch {
    return { ok: false, reason: 'invalid-url' };
  }
  if (url.protocol.toLowerCase() !== 'https:') return { ok: false, reason: 'https-required' };
  const authorityInfo = extractRawAuthority(raw);
  if (!authorityInfo) return { ok: false, reason: 'invalid-authority' };
  if (authorityInfo.authority.includes('@') || url.username !== '' || url.password !== '') {
    return { ok: false, reason: 'url-credentials' };
  }
  const hostResult = classifyHost(authorityInfo.host);
  if (!hostResult.ok) return hostResult;
  const rawPath = raw.slice(authorityInfo.rawPathStart) || '/';
  const pathCut = Math.min(...['?', '#'].map((marker) => {
    const index = rawPath.indexOf(marker);
    return index < 0 ? rawPath.length : index;
  }));
  if (!isSafeSitePath(rawPath.slice(0, pathCut) || '/')) return { ok: false, reason: 'unsafe-url-path' };
  return { ok: true, value: raw };
}

const HTML_NAMED_ENTITIES = new Map(Object.entries({
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©', reg: '®',
  trade: '™', hellip: '…', mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’', ldquo: '“',
  rdquo: '”', times: '×', divide: '÷', deg: '°', plusmn: '±', ne: '≠', le: '≤', ge: '≥',
  frac12: '½', frac14: '¼', frac34: '¾', para: '¶', sect: '§', micro: 'µ',
}));

function decodeHtmlEntitiesOnce(input) {
  return String(input).replace(/&(#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]+);?/g, (match, body) => {
    if (body[0] === '#') {
      const hex = body[1] === 'x' || body[1] === 'X';
      const code = Number.parseInt(hex ? body.slice(2) : body.slice(1), hex ? 16 : 10);
      try {
        return Number.isInteger(code) && code >= 0 ? String.fromCodePoint(code) : match;
      } catch {
        return match;
      }
    }
    return HTML_NAMED_ENTITIES.get(body.toLowerCase()) ?? match;
  });
}

function decodeHtmlEntitiesRepeated(input) {
  let current = String(input ?? '');
  for (let round = 0; round < 8; round += 1) {
    const next = decodeHtmlEntitiesOnce(current);
    if (next === current) break;
    current = next;
  }
  return current;
}

const CSS_SAFE_PROPERTIES = new Set([
  'display', 'position', 'top', 'right', 'bottom', 'left', 'inset', 'z-index', 'float', 'clear',
  'overflow', 'overflow-x', 'overflow-y', 'visibility', 'opacity', 'width', 'min-width', 'max-width',
  'height', 'min-height', 'max-height', 'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left', 'box-sizing',
  'border', 'border-top', 'border-right', 'border-bottom', 'border-left', 'border-width',
  'border-style', 'border-color', 'border-radius', 'border-top-left-radius', 'border-top-right-radius',
  'border-bottom-left-radius', 'border-bottom-right-radius', 'background', 'background-color',
  'background-position', 'background-repeat', 'background-size', 'color', 'font', 'font-family',
  'font-size', 'font-weight', 'font-style', 'font-variant', 'line-height', 'letter-spacing', 'word-spacing',
  'text-align', 'text-decoration', 'text-decoration-line', 'text-decoration-color', 'text-decoration-style',
  'text-transform', 'text-indent', 'text-shadow', 'white-space', 'word-break', 'overflow-wrap', 'word-wrap',
  'hyphens', 'vertical-align', 'list-style', 'list-style-type', 'list-style-position', 'flex', 'flex-basis',
  'flex-direction', 'flex-flow', 'flex-grow', 'flex-shrink', 'flex-wrap', 'justify-content', 'align-items',
  'align-self', 'align-content', 'grid', 'grid-template', 'grid-template-columns', 'grid-template-rows',
  'grid-column', 'grid-column-start', 'grid-column-end', 'grid-row', 'grid-row-start', 'grid-row-end',
  'grid-area', 'gap', 'row-gap', 'column-gap', 'order', 'transform', 'transform-origin', 'transition',
  'transition-property', 'transition-duration', 'transition-timing-function', 'transition-delay', 'animation',
  'animation-name', 'animation-duration', 'animation-timing-function', 'animation-delay', 'animation-iteration-count',
  'animation-direction', 'animation-fill-mode', 'cursor', 'pointer-events', 'user-select', '-webkit-user-select',
  'outline', 'outline-color', 'outline-style', 'outline-width', 'outline-offset', 'box-shadow', 'filter',
  'clip', 'clip-path', 'object-fit', 'object-position', 'aspect-ratio', 'resize', 'appearance',
  'scroll-behavior', 'scroll-padding', 'scroll-padding-top', 'scroll-padding-right', 'scroll-padding-bottom',
  'scroll-padding-left', 'scroll-margin', 'scroll-margin-top', 'scroll-margin-right', 'scroll-margin-bottom',
  'scroll-margin-left', 'place-items', 'place-content', 'place-self', 'content', 'quotes', 'counter-reset',
  'counter-increment', 'fill', 'stroke', 'stroke-width', 'stroke-linecap', 'stroke-linejoin',
]);

function decodeCssEscapes(input) {
  return String(input ?? '')
    .replace(/\\([0-9a-fA-F]{1,6})(?:[ \t\r\n\f]?)/g, (_, hex) => {
      try {
        return String.fromCodePoint(Number.parseInt(hex, 16));
      } catch {
        return `\\${hex}`;
      }
    })
    .replace(/\\([\s\S])/g, '$1');
}

function cssContainsUnsafe(decoded) {
  const text = decoded.toLowerCase();
  return /expression\s*\(/.test(text)
    || /javascript\s*:/.test(text)
    || /vbscript\s*:/.test(text)
    || /\burl\s*\(/.test(text)
    || /(?:^|[\s;{])behavior\s*:/.test(text)
    || /-moz-binding\s*:/.test(text)
    || /@import/.test(text)
    || /progid\s*:/.test(text)
    || /<\/?script/.test(text);
}

function splitCssDeclarations(body) {
  const parts = [];
  let start = 0;
  let depth = 0;
  let quote = null;
  for (let i = 0; i < body.length; i += 1) {
    const char = body[i];
    if (quote) {
      if (char === quote && body[i - 1] !== '\\') quote = null;
      continue;
    }
    if (char === '"' || char === "'") {
      quote = char;
    } else if (char === '(') {
      depth += 1;
    } else if (char === ')') {
      depth = Math.max(0, depth - 1);
    } else if (char === ';' && depth === 0) {
      parts.push(body.slice(start, i));
      start = i + 1;
    }
  }
  parts.push(body.slice(start));
  return parts;
}

function sanitizeCssDeclarations(body) {
  const kept = [];
  for (const part of splitCssDeclarations(body)) {
    const declaration = part.trim();
    if (!declaration) continue;
    const colon = declaration.indexOf(':');
    if (colon < 0) {
      if (cssContainsUnsafe(decodeCssEscapes(declaration))) continue;
      continue;
    }
    const rawProperty = declaration.slice(0, colon);
    const rawValue = declaration.slice(colon + 1);
    const property = decodeCssEscapes(rawProperty).trim().toLowerCase();
    const decodedValue = decodeCssEscapes(rawValue);
    if (!CSS_SAFE_PROPERTIES.has(property) && !property.startsWith('--')) continue;
    if (cssContainsUnsafe(property) || cssContainsUnsafe(decodedValue)) continue;
    if (/[\0\r\n]/.test(decodedValue)) continue;
    kept.push(`${property}: ${rawValue.trim()}`);
  }
  return kept;
}

function matchCssBrace(text, openIndex) {
  let depth = 0;
  let quote = null;
  for (let i = openIndex; i < text.length; i += 1) {
    const char = text[i];
    if (quote) {
      if (char === quote && text[i - 1] !== '\\') quote = null;
      continue;
    }
    if (char === '"' || char === "'") quote = char;
    else if (char === '{') depth += 1;
    else if (char === '}') {
      depth -= 1;
      if (depth === 0) return i + 1;
    }
  }
  return text.length;
}

function sanitizeCssStylesheet(css) {
  const rules = [];
  let i = 0;
  while (i < css.length) {
    while (i < css.length && /\s/.test(css[i])) i += 1;
    if (i >= css.length) break;
    const brace = css.indexOf('{', i);
    const semicolon = css.indexOf(';', i);
    if (css[i] === '@' && semicolon >= 0 && (brace < 0 || semicolon < brace)) {
      i = semicolon + 1;
      continue;
    }
    if (brace < 0) break;
    const prelude = css.slice(i, brace).trim();
    const end = matchCssBrace(css, brace);
    const body = css.slice(brace + 1, end - 1);
    const decodedPrelude = decodeCssEscapes(prelude);
    if (!cssContainsUnsafe(decodedPrelude) && !/[<>]/.test(decodedPrelude)) {
      const inner = prelude.startsWith('@')
        ? sanitizeCssStylesheet(body)
        : sanitizeCssDeclarations(body);
      const safeBody = Array.isArray(inner) ? inner.join('; ') : inner;
      if (safeBody) rules.push(`${prelude} { ${safeBody} }`);
    }
    i = end;
  }
  return rules;
}

function sanitizeCss(raw) {
  if (raw === null || raw === undefined) return '';
  const withoutComments = String(raw).replace(/\/\*[\s\S]*?\*\//g, '');
  if (!withoutComments.includes('{')) return sanitizeCssDeclarations(withoutComments).join('; ');
  return sanitizeCssStylesheet(withoutComments).join('\n');
}

const HTML_ALLOWED_TAGS = new Set([
  'a', 'p', 'div', 'span', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'strong', 'b', 'em', 'i',
  'u', 's', 'del', 'ins', 'mark', 'small', 'sub', 'sup', 'blockquote', 'pre', 'code', 'ul', 'ol', 'li',
  'dl', 'dt', 'dd', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption', 'colgroup', 'col',
  'section', 'article', 'header', 'footer', 'main', 'nav', 'aside', 'figure', 'figcaption', 'details',
  'summary', 'time', 'abbr', 'cite', 'q', 'kbd', 'samp', 'var', 'wbr', 'img', 'style',
]);
const HTML_VOID_TAGS = new Set(['br', 'hr', 'img', 'col', 'wbr']);
const HTML_DANGEROUS_ELEMENTS = new Set([
  'script', 'iframe', 'object', 'embed', 'link', 'meta', 'base', 'form', 'input', 'button', 'textarea',
  'select', 'option', 'optgroup', 'svg', 'math', 'template', 'noscript', 'portal', 'area', 'source',
  'track', 'video', 'audio', 'canvas', 'dialog',
]);
const HTML_GLOBAL_ATTRIBUTES = new Set([
  'class', 'id', 'title', 'lang', 'dir', 'hidden', 'tabindex', 'role', 'style', 'align', 'width',
  'height', 'nowrap', 'colspan', 'rowspan',
]);
const HTML_TAG_ATTRIBUTES = new Map(Object.entries({
  a: new Set(['href', 'target', 'rel', 'download', 'hreflang', 'type']),
  img: new Set(['src', 'alt', 'width', 'height', 'loading', 'decoding']),
  td: new Set(['colspan', 'rowspan', 'scope', 'headers', 'align', 'valign']),
  th: new Set(['colspan', 'rowspan', 'scope', 'headers', 'align', 'valign']),
  col: new Set(['span', 'width']),
  colgroup: new Set(['span', 'width']),
  ol: new Set(['start', 'type', 'reversed']),
  li: new Set(['value']),
  time: new Set(['datetime']),
  q: new Set(['cite']),
  blockquote: new Set(['cite']),
  table: new Set(['border', 'cellpadding', 'cellspacing', 'width', 'align']),
  a_: new Set(),
}));

function escapeHtmlText(text) {
  return String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttribute(value) {
  return escapeHtmlText(value).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function findTagEnd(html, start) {
  let quote = null;
  for (let i = start + 1; i < html.length; i += 1) {
    const char = html[i];
    if (quote) {
      if (char === quote) quote = null;
    } else if (char === '"' || char === "'") {
      quote = char;
    } else if (char === '>') {
      return i;
    }
  }
  return -1;
}

function parseTagAttributes(text) {
  const attributes = [];
  let i = 0;
  while (i < text.length) {
    while (i < text.length && /\s/.test(text[i])) i += 1;
    if (i >= text.length) break;
    const nameStart = i;
    while (i < text.length && !/[\s=]/.test(text[i]) && text[i] !== '>' && text[i] !== '/') i += 1;
    const name = text.slice(nameStart, i);
    if (!name) {
      i += 1;
      continue;
    }
    while (i < text.length && /\s/.test(text[i])) i += 1;
    let value = null;
    if (text[i] === '=') {
      i += 1;
      while (i < text.length && /\s/.test(text[i])) i += 1;
      if (text[i] === '"' || text[i] === "'") {
        const quote = text[i];
        i += 1;
        const valueStart = i;
        while (i < text.length && text[i] !== quote) i += 1;
        value = text.slice(valueStart, i);
        if (text[i] === quote) i += 1;
      } else {
        const valueStart = i;
        while (i < text.length && !/\s/.test(text[i]) && text[i] !== '>' && text[i] !== '/') i += 1;
        value = text.slice(valueStart, i);
      }
    }
    attributes.push({ name, value });
  }
  return attributes;
}

function skipMatchingElement(html, position, name) {
  let depth = 1;
  let i = position;
  while (i < html.length) {
    const tagStart = html.indexOf('<', i);
    if (tagStart < 0) return html.length;
    const tagEnd = findTagEnd(html, tagStart);
    if (tagEnd < 0) return html.length;
    const source = html.slice(tagStart + 1, tagEnd);
    const match = /^(\/)?\s*([a-zA-Z][a-zA-Z0-9-]*)/.exec(source);
    if (match && match[2].toLowerCase() === name) {
      const selfClosing = /\/\s*$/.test(source);
      if (match[1]) {
        depth -= 1;
        if (depth === 0) return tagEnd + 1;
      } else if (!selfClosing) {
        depth += 1;
      }
    }
    i = tagEnd + 1;
  }
  return html.length;
}

function isSafeHtmlUrl(value) {
  if (typeof value !== 'string' || !value.trim()) return false;
  const trimmed = value.trim();
  if (trimmed.startsWith('#') || trimmed.startsWith('?')) return !/[\0\r\n]/.test(trimmed);
  if (trimmed.startsWith('/')) {
    const cut = Math.min(...['?', '#'].map((marker) => {
      const index = trimmed.indexOf(marker);
      return index < 0 ? trimmed.length : index;
    }));
    return isSafeSitePath(trimmed.slice(0, cut));
  }
  return validateEndpoint(trimmed, 'href').ok;
}

function sanitizeHtmlAttributes(tag, attributes) {
  const result = [];
  const tagSpecific = HTML_TAG_ATTRIBUTES.get(tag);
  for (const attribute of attributes) {
    const name = String(attribute.name || '').trim().toLowerCase();
    if (!/^[a-z_:][a-z0-9_:.-]*$/.test(name) || /[\0\r\n]/.test(name)) continue;
    if (name.startsWith('on') || name === 'srcdoc' || name === 'formaction' || name.startsWith('xml')) continue;
    let value = attribute.value;
    if (name === 'style') {
      value = sanitizeCss(value);
      if (!value) continue;
    } else if (name === 'href' || name === 'src' || name === 'cite') {
      if (!isSafeHtmlUrl(value)) continue;
    } else if (name === 'srcset') {
      continue;
    }
    const allowed = HTML_GLOBAL_ATTRIBUTES.has(name)
      || name.startsWith('aria-')
      || name.startsWith('data-')
      || Boolean(tagSpecific?.has(name));
    if (!allowed) continue;
    if (typeof value === 'string' && /[\0\r\n]/.test(value) && name !== 'style') continue;
    result.push([name, value === null ? null : String(value)]);
  }
  return result;
}

function sanitizeHtml(raw) {
  const html = decodeHtmlEntitiesRepeated(raw);
  let output = '';
  let i = 0;
  while (i < html.length) {
    const tagStart = html.indexOf('<', i);
    if (tagStart < 0) {
      output += escapeHtmlText(html.slice(i));
      break;
    }
    output += escapeHtmlText(html.slice(i, tagStart));
    if (html.startsWith('<!--', tagStart)) {
      const end = html.indexOf('-->', tagStart + 4);
      i = end < 0 ? html.length : end + 3;
      continue;
    }
    if (html.startsWith('<![CDATA[', tagStart)) {
      const end = html.indexOf(']]>', tagStart + 9);
      i = end < 0 ? html.length : end + 3;
      continue;
    }
    if (html[tagStart + 1] === '!' || html[tagStart + 1] === '?') {
      const end = findTagEnd(html, tagStart);
      i = end < 0 ? html.length : end + 1;
      continue;
    }
    const tagEnd = findTagEnd(html, tagStart);
    if (tagEnd < 0) {
      output += escapeHtmlText(html.slice(tagStart));
      i = html.length;
      break;
    }
    const source = html.slice(tagStart + 1, tagEnd);
    const closing = /^\/\s*([a-zA-Z][a-zA-Z0-9-]*)/.exec(source);
    if (closing) {
      const name = closing[1].toLowerCase();
      if (HTML_ALLOWED_TAGS.has(name) && name !== 'style') output += `</${name}>`;
      i = tagEnd + 1;
      continue;
    }
    const opening = /^([a-zA-Z][a-zA-Z0-9-]*)/.exec(source);
    if (!opening) {
      output += escapeHtmlText(html.slice(tagStart, tagEnd + 1));
      i = tagEnd + 1;
      continue;
    }
    const name = opening[1].toLowerCase();
    const attributeText = source.slice(opening[0].length);
    if (name === 'style') {
      const closingTag = /<\/style\s*>/i.exec(html.slice(tagEnd + 1));
      const css = closingTag ? html.slice(tagEnd + 1, tagEnd + 1 + closingTag.index) : html.slice(tagEnd + 1);
      const safeCss = sanitizeCss(css);
      if (safeCss) output += `<style>${safeCss.replace(/<\/?[a-z][^>]*>/gi, '')}</style>`;
      i = closingTag ? tagEnd + 1 + closingTag.index + closingTag[0].length : html.length;
      continue;
    }
    if (HTML_DANGEROUS_ELEMENTS.has(name)) {
      const selfClosing = /\/\s*$/.test(source);
      i = selfClosing ? tagEnd + 1 : skipMatchingElement(html, tagEnd + 1, name);
      continue;
    }
    if (!HTML_ALLOWED_TAGS.has(name)) {
      i = tagEnd + 1;
      continue;
    }
    const attributes = sanitizeHtmlAttributes(name, parseTagAttributes(attributeText));
    const attributeMarkup = attributes.map(([attrName, attrValue]) => (
      attrValue === null ? ` ${attrName}` : ` ${attrName}="${escapeHtmlAttribute(attrValue)}"`
    )).join('');
    output += `<${name}${attributeMarkup}>`;
    i = tagEnd + 1;
  }
  return output;
}

const ENDPOINT_KEY_RE = /(?:url|uri|endpoint|link)$/i;
const HTML_FIELD_RE = /html|(?:^|_)(?:pilottip|noflyalert|alert|tip|notice|message|content)(?:_|$)/i;
const CSS_FIELD_RE = /(?:^|_)(?:css|style|hud|hudstyle)(?:_|$)|css$|style$/i;

function normalizeFieldKey(key) {
  return String(key)
    .toLowerCase()
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[^a-z0-9]+/g, '_');
}

function cleanStringField(value, key, stats) {
  const keyText = String(key);
  const normalizedKey = normalizeFieldKey(keyText);
  if (ENDPOINT_KEY_RE.test(keyText)) {
    const result = validateEndpoint(value, keyText);
    if (!result.ok) {
      stats.endpoints += 1;
      return { drop: true };
    }
    return { value: result.value };
  }
  if (HTML_FIELD_RE.test(normalizedKey)) return { value: sanitizeHtml(value) };
  if (CSS_FIELD_RE.test(normalizedKey)) return { value: sanitizeCss(value) };
  return { value };
}

function createRemovedStats() {
  return { endpoints: 0, modes: 0, policies: 0, headers: 0, keys: 0 };
}

function isHeaderKey(key) {
  const normalized = String(key).toLowerCase().replace(/[-_]/g, '');
  return normalized === 'headers' || normalized === 'header'
    || normalized === 'uplinkheaders' || normalized === 'httpheaders' || normalized === 'requestheaders';
}

function removeProtoKeys(object, stats) {
  for (const key of PROTO_KEYS) {
    if (Object.prototype.hasOwnProperty.call(object, key)) {
      delete object[key];
      stats.keys += 1;
    }
  }
}

function cleanHeaderContainer(container, stats) {
  if (!isObject(container)) {
    stats.headers += 1;
    return { value: {} };
  }
  const grouped = new Map();
  for (const [key, value] of Object.entries(container)) {
    if (PROTO_KEYS.has(key)) {
      stats.keys += 1;
      continue;
    }
    const lower = key.toLowerCase();
    if (RESERVED_HEADERS.has(lower) || lower.startsWith('proxy-') || lower.startsWith('sec-')) {
      stats.keys += 1;
      continue;
    }
    if (typeof key !== 'string' || /[\r\n\0]/.test(key)
      || typeof value !== 'string' || /[\r\n\0]/.test(value)) {
      stats.headers += 1;
      continue;
    }
    if (!grouped.has(lower)) grouped.set(lower, []);
    grouped.get(lower).push([key, value]);
  }
  const duplicateLowers = new Set();
  for (const [lower, entries] of grouped) {
    if (entries.length > 1) {
      stats.headers += entries.length;
      duplicateLowers.add(lower);
    }
  }
  const result = {};
  for (const [lower, entries] of grouped) {
    if (!duplicateLowers.has(lower)) result[entries[0][0]] = entries[0][1];
  }
  return { value: result };
}

function cleanFlightModes(value, stats) {
  if (!Array.isArray(value)) {
    stats.modes += 1;
    return { value: [] };
  }
  const cleaned = [];
  const seen = new Set();
  for (const item of value) {
    if (typeof item !== 'string') {
      stats.modes += 1;
      continue;
    }
    const mode = item.trim().toUpperCase();
    if (!ALLOWED_MODES.has(mode)) {
      stats.modes += 1;
      continue;
    }
    if (!seen.has(mode)) {
      seen.add(mode);
      cleaned.push(mode);
    }
  }
  return { value: cleaned };
}

function cleanGeoDatum(value, stats) {
  if (typeof value !== 'string') {
    stats.policies += 1;
    return { drop: true };
  }
  const datum = value.trim().toLowerCase();
  if (!ALLOWED_DATUMS.has(datum)) {
    stats.policies += 1;
    return { drop: true };
  }
  return { value: datum };
}

function deepClean(node, key, stats) {
  if (isHeaderKey(key)) return cleanHeaderContainer(node, stats);
  if (key === 'flightModes') return cleanFlightModes(node, stats);
  if (key === 'geoDatum') return cleanGeoDatum(node, stats);
  if (key === 'missionCode' && typeof node === 'string') return { value: normalizeMissionCode(node) };

  if (Array.isArray(node)) {
    const result = [];
    for (const item of node) {
      const cleaned = deepClean(item, key, stats);
      if (!cleaned.drop) result.push(cleaned.value);
    }
    return { value: result };
  }
  if (isObject(node)) {
    removeProtoKeys(node, stats);
    for (const propertyKey of Object.keys(node)) {
      const cleaned = deepClean(node[propertyKey], propertyKey, stats);
      if (cleaned.drop) delete node[propertyKey];
      else node[propertyKey] = cleaned.value;
    }
    return { value: node };
  }
  if (typeof node === 'string') return cleanStringField(node, key, stats);
  return { value: node };
}

function compareLoops(a, b) {
  const length = Math.min(a.length, b.length);
  for (let i = 0; i < length; i += 1) {
    const result = compareCodeUnit(String(a[i]), String(b[i]));
    if (result !== 0) return result;
  }
  return a.length - b.length;
}

function enumerateSimpleCycles(nodes, adjacency) {
  const starts = sortStrings(nodes.map(String));
  const adjacencyMap = new Map();
  const reverseAdjacency = new Map();
  for (const node of starts) {
    const targets = sortStrings([...new Set(
      [...(adjacency.get(node) || [])].map(String).filter((target) => starts.includes(target)),
    )]);
    adjacencyMap.set(node, targets);
    for (const target of targets) {
      if (!reverseAdjacency.has(target)) reverseAdjacency.set(target, []);
      reverseAdjacency.get(target).push(node);
    }
  }

  // Kosaraju SCC first pass: only nodes in a cyclic SCC can belong to a simple cycle.
  const visited = new Set();
  const finishOrder = [];
  for (const start of starts) {
    if (visited.has(start)) continue;
    visited.add(start);
    const stack = [{ node: start, nextIndex: 0 }];
    while (stack.length > 0) {
      const frame = stack[stack.length - 1];
      const targets = adjacencyMap.get(frame.node) || [];
      if (frame.nextIndex < targets.length) {
        const next = targets[frame.nextIndex];
        frame.nextIndex += 1;
        if (!visited.has(next)) {
          visited.add(next);
          stack.push({ node: next, nextIndex: 0 });
        }
      } else {
        finishOrder.push(frame.node);
        stack.pop();
      }
    }
  }

  const assigned = new Set();
  const components = [];
  for (let orderIndex = finishOrder.length - 1; orderIndex >= 0; orderIndex -= 1) {
    const start = finishOrder[orderIndex];
    if (assigned.has(start)) continue;
    const component = [];
    const stack = [start];
    assigned.add(start);
    while (stack.length > 0) {
      const node = stack.pop();
      component.push(node);
      for (const previous of reverseAdjacency.get(node) || []) {
        if (!assigned.has(previous)) {
          assigned.add(previous);
          stack.push(previous);
        }
      }
    }
    components.push(component);
  }

  const cycles = [];
  for (const component of components) {
    const componentSet = new Set(component);
    const hasSelfLoop = component.some((node) => (adjacencyMap.get(node) || []).includes(node));
    if (component.length < 2 && !hasSelfLoop) continue;
    for (const start of sortStrings(component)) {
      const path = [start];
      const onPath = new Set([start]);
      const visit = (current) => {
        for (const next of adjacencyMap.get(current) || []) {
          if (!componentSet.has(next)) continue;
          if (next === start) {
            cycles.push([...path, start]);
            continue;
          }
          if (compareCodeUnit(next, start) <= 0 || onPath.has(next)) continue;
          onPath.add(next);
          path.push(next);
          visit(next);
          path.pop();
          onPath.delete(next);
        }
      };
      visit(start);
    }
  }
  return cycles.sort(compareLoops);
}

function buildDuplicateMissions(plans) {
  const byCooperative = new Map();
  for (const plan of plans) {
    if (!isObject(plan)) continue;
    const cooperativeId = plan.cooperativeId ?? '';
    if (!byCooperative.has(cooperativeId)) byCooperative.set(cooperativeId, new Map());
    const codes = byCooperative.get(cooperativeId);
    const missionCode = typeof plan.missionCode === 'string'
      ? plan.missionCode
      : normalizeMissionCode(plan.missionCode);
    if (!codes.has(missionCode)) codes.set(missionCode, new Set());
    if (plan.flightPlanId !== undefined && plan.flightPlanId !== null) {
      codes.get(missionCode).add(String(plan.flightPlanId));
    }
  }
  const reports = [];
  for (const [cooperativeId, codes] of byCooperative) {
    for (const [missionCode, ids] of codes) {
      const flightPlanIds = sortStrings(ids);
      if (new Set(flightPlanIds).size > 1) {
        reports.push({ cooperativeId, missionCode, flightPlanIds });
      }
    }
  }
  return reports.sort((a, b) => compareCodeUnit(a.cooperativeId, b.cooperativeId)
    || compareCodeUnit(a.missionCode, b.missionCode));
}

function buildWaypointCycles(plans) {
  const byCooperative = new Map();
  for (const plan of plans) {
    if (!isObject(plan)) continue;
    const cooperativeId = plan.cooperativeId ?? '';
    if (!byCooperative.has(cooperativeId)) byCooperative.set(cooperativeId, []);
    byCooperative.get(cooperativeId).push(plan);
  }
  const reports = [];
  for (const [cooperativeId, cooperativePlans] of byCooperative) {
    const edgesById = new Map();
    for (const plan of cooperativePlans) {
      const id = String(plan.flightPlanId);
      if (!edgesById.has(id)) edgesById.set(id, new Set());
      const references = Array.isArray(plan.nextSectors) ? plan.nextSectors : [];
      for (const reference of references) edgesById.get(id).add(String(reference));
    }
    const adjacency = new Map();
    for (const [id, targets] of edgesById) {
      adjacency.set(id, [...targets].filter((target) => edgesById.has(target)));
    }
    for (const sectorLoop of enumerateSimpleCycles([...edgesById.keys()], adjacency)) {
      reports.push({ cooperativeId, sectorLoop });
    }
  }
  return reports.sort((a, b) => compareCodeUnit(a.cooperativeId, b.cooperativeId)
    || compareLoops(a.sectorLoop, b.sectorLoop));
}

function runClean(configPath) {
  const config = JSON.parse(readFileSync(configPath, 'utf8'));
  const removed = createRemovedStats();
  deepClean(config, undefined, removed);
  const flightPlans = isObject(config) && Array.isArray(config.flightPlans) ? config.flightPlans : [];
  return {
    airfieldPolicy: config,
    removed,
    duplicate_missions: buildDuplicateMissions(flightPlans),
    waypoint_cycles: buildWaypointCycles(flightPlans),
  };
}

function walkRegularFiles(root) {
  const files = [];
  const walk = (directory) => {
    let entries;
    try {
      entries = readdirSync(directory, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const fullPath = join(directory, entry.name);
      if (entry.isDirectory()) {
        walk(fullPath);
      } else if (entry.isFile()) {
        files.push(relative(root, fullPath).split(sep).join(posix.sep));
      }
    }
  };
  walk(root);
  return sortStrings(files);
}

function normalizeAssetReference(assetPath) {
  if (typeof assetPath !== 'string') return '';
  let pathText = assetPath.replace(/\\/g, '/').trim();
  if (pathText.startsWith('/')) pathText = pathText.slice(1);
  const segments = [];
  for (const segment of pathText.split('/')) {
    if (!segment || segment === '.') continue;
    if (segment === '..') {
      if (segments.length > 0 && segments[segments.length - 1] !== '..') segments.pop();
      else segments.push('..');
    } else {
      segments.push(segment);
    }
  }
  return segments.join('/');
}

function isCanonicalSriDigest(digest, expectedLength) {
  if (typeof digest !== 'string' || !/^[A-Za-z0-9+/]+={0,2}$/.test(digest)) return false;
  const padding = digest.endsWith('=') ? (digest.match(/=+$/) || [''])[0].length : 0;
  if (padding > 2 || digest.length % 4 !== 0) return false;
  const buffer = Buffer.from(digest, 'base64');
  return buffer.length === expectedLength && buffer.toString('base64') === digest;
}

function evaluateSri(sri, bytes) {
  const tokens = [];
  if (typeof sri === 'string') {
    tokens.push(...sri.trim().split(/\s+/).filter(Boolean));
  } else if (Array.isArray(sri)) {
    for (const item of sri) {
      if (typeof item === 'string') tokens.push(...item.trim().split(/\s+/).filter(Boolean));
    }
  } else if (isObject(sri)) {
    for (const [algorithm, digest] of Object.entries(sri)) {
      if (typeof digest === 'string') tokens.push(`${algorithm}-${digest}`);
    }
  }
  if (tokens.length === 0) return 'no_digest';

  const declarations = [];
  for (const token of tokens) {
    const match = /^([A-Za-z0-9]+)-(.+)$/.exec(token);
    if (match) declarations.push({ algorithm: match[1].toLowerCase(), digest: match[2] });
  }
  const supported = declarations.filter((item) => Object.hasOwn(SUPPORTED_SRI, item.algorithm));
  if (supported.length === 0) return 'unsupported_digest';
  const strongestRank = Math.max(...supported.map((item) => SRI_RANK[item.algorithm]));
  const strongest = supported.filter((item) => SRI_RANK[item.algorithm] === strongestRank);
  const algorithm = strongest[0].algorithm;
  const expectedLength = SUPPORTED_SRI[algorithm];
  const expectedDigest = createHash(algorithm).update(bytes).digest();

  let canonicalCount = 0;
  let matched = false;
  for (const declaration of strongest) {
    if (!isCanonicalSriDigest(declaration.digest, expectedLength)) continue;
    canonicalCount += 1;
    if (Buffer.from(declaration.digest, 'base64').equals(expectedDigest)) matched = true;
  }
  if (canonicalCount === 0) return 'invalid_digest';
  return matched ? null : 'digest_mismatch';
}

const SOURCE_MAP_BASE64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function decodeVlqAt(text, position) {
  let result = 0;
  let shift = 0;
  let digit = 0;
  let next = position;
  do {
    const character = text[next];
    digit = SOURCE_MAP_BASE64.indexOf(character);
    if (digit < 0) throw new Error('invalid source map VLQ');
    next += 1;
    result += (digit & 31) << shift;
    shift += 5;
  } while (digit & 32);
  const sign = result & 1;
  const magnitude = result >> 1;
  return { value: sign ? -magnitude : magnitude, next };
}

function decodeSourceMapMappings(mappings) {
  const lines = String(mappings || '').split(';');
  const decodedLines = [];
  let sourceIndex = 0;
  let sourceLine = 0;
  let sourceColumn = 0;
  let nameIndex = 0;

  for (let lineIndex = 0; lineIndex < lines.length; lineIndex += 1) {
    const segments = [];
    let generatedColumn = 0;
    for (const segmentText of lines[lineIndex].split(',')) {
      if (!segmentText) continue;
      try {
        const values = [];
        let position = 0;
        while (position < segmentText.length) {
          const decoded = decodeVlqAt(segmentText, position);
          values.push(decoded.value);
          position = decoded.next;
        }
        if (values.length < 1) continue;
        generatedColumn += values[0];
        const segment = { generatedLine: lineIndex, generatedColumn };
        if (values.length >= 4) {
          sourceIndex += values[1];
          sourceLine += values[2];
          sourceColumn += values[3];
          segment.sourceIndex = sourceIndex;
          segment.sourceLine = sourceLine;
          segment.sourceColumn = sourceColumn;
          if (values.length >= 5) {
            nameIndex += values[4];
            segment.nameIndex = nameIndex;
          }
        }
        segments.push(segment);
      } catch {
        // A malformed segment is isolated; valid segments on the same generated line remain usable.
      }
    }
    segments.sort((a, b) => a.generatedColumn - b.generatedColumn);
    decodedLines.push(segments);
  }
  return decodedLines;
}

function findSourceMapping(decodedLines, generatedLine, generatedColumn) {
  const segments = decodedLines[generatedLine];
  if (!Array.isArray(segments) || segments.length === 0) return null;
  let low = 0;
  let high = segments.length - 1;
  let best = null;
  while (low <= high) {
    const middle = (low + high) >> 1;
    if (segments[middle].generatedColumn <= generatedColumn) {
      best = segments[middle];
      low = middle + 1;
    } else {
      high = middle - 1;
    }
  }
  return best;
}

function parseSourceMapText(text) {
  try {
    const map = JSON.parse(String(text).replace(/^﻿/, ''));
    if (isObject(map) && (map.version === 3 || map.version === '3')) return map;
  } catch {
    return null;
  }
  return null;
}

function parseInlineSourceMap(dataUri, bundleFull) {
  const comma = dataUri.indexOf(',');
  if (comma < 0) return null;
  const metadata = dataUri.slice(5, comma);
  const payload = dataUri.slice(comma + 1);
  let mapText;
  if (/;base64(?:;|$)/i.test(metadata)) {
    const charsetMatch = /charset=([^;]+)/i.exec(metadata);
    const charset = charsetMatch ? charsetMatch[1].trim().toLowerCase() : 'utf-8';
    const bytes = Buffer.from(payload, 'base64');
    try {
      mapText = new TextDecoder(charset).decode(bytes);
    } catch {
      mapText = bytes.toString('utf8');
    }
  } else {
    try {
      mapText = decodeURIComponent(payload);
    } catch {
      mapText = payload;
    }
  }
  return { map: parseSourceMapText(mapText), mapFull: null, baseDir: dirname(bundleFull) };
}

function loadBundleSourceMap(bundleFull, bundleText) {
  const references = [];
  const lineComment = /\/\/[#@]\s*sourceMappingURL\s*=\s*([^\r\n]+)/gi;
  for (const match of bundleText.matchAll(lineComment)) references.push(match[1].trim());
  const blockComment = /\/\*[#@]\s*sourceMappingURL\s*=\s*([\s\S]*?)\*\//gi;
  for (const match of bundleText.matchAll(blockComment)) {
    references.push(match[1].trim().replace(/\*\/$/, '').trim());
  }
  const reference = references.at(-1);
  if (!reference) return null;
  if (reference.startsWith('data:')) return parseInlineSourceMap(reference, bundleFull);
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(reference) || reference.startsWith('//')) return null;

  let localReference = reference.split(/[?#]/)[0].trim();
  if (localReference.startsWith('file://')) localReference = localReference.replace(/^file:\/\/\/?/, '');
  const mapFull = resolve(dirname(bundleFull), localReference);
  let mapText;
  try {
    mapText = readFileSync(mapFull, 'utf8');
  } catch {
    return null;
  }
  return { map: parseSourceMapText(mapText), mapFull, baseDir: dirname(mapFull) };
}

function lineStartsOf(text) {
  const starts = [0];
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === '\n') starts.push(i + 1);
  }
  return starts;
}

function lineIndexFromStarts(starts, index) {
  let low = 0;
  let high = starts.length - 1;
  while (low < high) {
    const middle = (low + high + 1) >> 1;
    if (starts[middle] <= index) low = middle;
    else high = middle - 1;
  }
  return low;
}

function resolveCredentialOrigin(root, mapBundle, decodedMappings, generatedLine0, generatedColumn0, generatedToken) {
  const unavailable = { originPath: null, line: null, column: null, confirmed: false };
  if (!mapBundle?.map) return unavailable;
  const mapping = findSourceMapping(decodedMappings, generatedLine0, generatedColumn0);
  if (!mapping || mapping.sourceIndex === undefined) return unavailable;
  const map = mapBundle.map;
  const source = Array.isArray(map.sources) ? map.sources[mapping.sourceIndex] : null;
  if (typeof source !== 'string') return unavailable;
  const sourceRoot = typeof map.sourceRoot === 'string' ? map.sourceRoot : '';
  const resolvedOrigin = resolve(mapBundle.baseDir, sourceRoot || '.', source);
  let originPath = relative(root, resolvedOrigin).split(sep).join(posix.sep);
  if (originPath.startsWith('..')) originPath = resolvedOrigin.split(sep).join(posix.sep);

  const origin = {
    originPath,
    line: mapping.sourceLine + 1,
    column: mapping.sourceColumn + 1,
    confirmed: false,
  };
  const sourcesContent = Array.isArray(map.sourcesContent) ? map.sourcesContent[mapping.sourceIndex] : null;
  if (typeof sourcesContent === 'string') {
    const starts = lineStartsOf(sourcesContent);
    if (mapping.sourceLine >= 0 && mapping.sourceLine < starts.length) {
      const contentIndex = starts[mapping.sourceLine] + mapping.sourceColumn;
      if (contentIndex >= 0 && contentIndex <= sourcesContent.length
        && sourcesContent.startsWith('AGRO_KEY_', contentIndex)) {
        const sourceTokenMatch = /AGRO_KEY_[A-Za-z0-9_-]*/.exec(sourcesContent.slice(contentIndex));
        if (sourceTokenMatch && sourceTokenMatch[0] === generatedToken) origin.confirmed = true;
      }
    }
  }
  return origin;
}

function collectCredentialRows(root, bundlePath, bundleFull, bundleText, rows) {
  const starts = lineStartsOf(bundleText);
  const mapBundle = loadBundleSourceMap(bundleFull, bundleText);
  const decodedMappings = mapBundle?.map ? decodeSourceMapMappings(mapBundle.map.mappings) : null;
  const credentialPattern = /AGRO_KEY_[A-Za-z0-9_-]*/g;
  for (const match of bundleText.matchAll(credentialPattern)) {
    const index = match.index;
    const generatedLine0 = lineIndexFromStarts(starts, index);
    const generatedColumn0 = index - starts[generatedLine0];
    const origin = resolveCredentialOrigin(
      root, mapBundle, decodedMappings, generatedLine0, generatedColumn0, match[0],
    );
    rows.push({
      bundlePath,
      generatedLine: generatedLine0 + 1,
      generatedColumn: generatedColumn0 + 1,
      originPath: origin.originPath,
      originLine: origin.line,
      originColumn: origin.column,
      confirmed: origin.confirmed,
    });
  }
}

function runAudit(directory) {
  const root = resolve(directory);
  const manifest = JSON.parse(readFileSync(join(root, 'uav-console-manifest.json'), 'utf8'));
  const modules = isObject(manifest.flightModules) ? manifest.flightModules : {};
  const moduleIds = sortStrings(Object.keys(modules));
  const files = walkRegularFiles(root);
  const declaredAssets = new Set();
  const brokenMap = new Map();
  const sriIssues = [];
  const credentialOrigins = [];
  const moduleAdjacency = new Map();

  const addBroken = (moduleId, assetPath) => {
    brokenMap.set(`${moduleId}\u0000${assetPath}`, { moduleId, assetPath });
  };
  const existingRegularFile = (fullPath) => {
    try {
      return existsSync(fullPath) && statSync(fullPath).isFile();
    } catch {
      return false;
    }
  };

  for (const moduleId of moduleIds) {
    const entry = modules[moduleId];
    if (!isObject(entry)) continue;
    moduleAdjacency.set(moduleId, Array.isArray(entry.dependsOn)
      ? entry.dependsOn.map((dependency) => String(dependency))
      : []);

    const bundlePath = typeof entry.bundlePath === 'string' ? entry.bundlePath : '';
    if (bundlePath) {
      declaredAssets.add(normalizeAssetReference(bundlePath));
      const bundleFull = join(root, bundlePath);
      if (!existingRegularFile(bundleFull)) {
        addBroken(moduleId, bundlePath);
      } else {
        const bundleBytes = readFileSync(bundleFull);
        const issue = evaluateSri(entry.sri, bundleBytes);
        if (issue) sriIssues.push({ moduleId, bundlePath, issue });
        collectCredentialRows(root, bundlePath, bundleFull, bundleBytes.toString('utf8'), credentialOrigins);
      }
    }

    const supportingAssets = Array.isArray(entry.supportingAssets) ? entry.supportingAssets : [];
    for (const assetPath of supportingAssets) {
      if (typeof assetPath !== 'string') continue;
      declaredAssets.add(normalizeAssetReference(assetPath));
      if (!existingRegularFile(join(root, assetPath))) addBroken(moduleId, assetPath);
    }
  }

  const brokenRefs = [...brokenMap.values()].sort((a, b) => compareCodeUnit(a.moduleId, b.moduleId)
    || compareCodeUnit(a.assetPath, b.assetPath));
  sriIssues.sort((a, b) => compareCodeUnit(a.moduleId, b.moduleId)
    || compareCodeUnit(a.bundlePath, b.bundlePath) || compareCodeUnit(a.issue, b.issue));
  const unlistedAssets = files.filter((filePath) => {
    if (filePath === 'uav-console-manifest.json' || /\.map$/i.test(filePath)) return false;
    return !declaredAssets.has(normalizeAssetReference(filePath));
  });
  const moduleCycles = enumerateSimpleCycles(moduleIds, moduleAdjacency);
  credentialOrigins.sort((a, b) => compareCodeUnit(a.bundlePath, b.bundlePath)
    || a.generatedLine - b.generatedLine || a.generatedColumn - b.generatedColumn);

  return {
    moduleCount: moduleIds.length,
    broken_refs: brokenRefs,
    sri_issues: sriIssues,
    unlisted_assets: sortStrings(unlistedAssets),
    module_cycles: moduleCycles,
    credential_origins: credentialOrigins,
  };
}

function peakRssBytes() {
  const currentRss = process.memoryUsage().rss;
  try {
    const usage = process.resourceUsage?.();
    const maxRss = usage?.maxRSS;
    if (Number.isFinite(maxRss) && maxRss > 0) {
      if (process.platform === 'linux') return Math.max(currentRss, maxRss * 1024);
      const normalizedPeak = maxRss < 1_000_000 ? maxRss * 1024 : maxRss;
      return Math.max(currentRss, normalizedPeak);
    }
  } catch {
    // resourceUsage is available on Node 20; memoryUsage is the portable fallback.
  }
  return currentRss;
}

function runBench(configPath, directory) {
  const startedAt = performance.now();
  const cleanResult = runClean(configPath);
  const auditResult = runAudit(directory);
  const elapsedSeconds = (performance.now() - startedAt) / 1000;
  return {
    ok: true,
    strategyCount: cleanResult.airfieldPolicy.flightPlans.length,
    moduleCount: auditResult.moduleCount,
    removed: cleanResult.removed,
    auditCounts: {
      brokenRefs: auditResult.broken_refs.length,
      sriIssues: auditResult.sri_issues.length,
      unlistedAssets: auditResult.unlisted_assets.length,
      moduleLoops: auditResult.module_cycles.length,
      credentialOrigins: auditResult.credential_origins.length,
    },
    elapsedSeconds: Number(elapsedSeconds.toFixed(6)),
    peakRssBytes: peakRssBytes(),
  };
}

const [command, firstArgument, secondArgument] = process.argv.slice(2);
try {
  if (command === 'clean') {
    process.stdout.write(`${JSON.stringify(runClean(firstArgument))}\n`);
  } else if (command === 'audit') {
    process.stdout.write(`${JSON.stringify(runAudit(firstArgument))}\n`);
  } else if (command === 'bench') {
    process.stdout.write(`${JSON.stringify(runBench(firstArgument, secondArgument))}\n`);
  } else {
    process.stderr.write('usage: agroguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY\n');
    process.exitCode = 1;
  }
} catch (error) {
  process.stderr.write(`${error?.stack || error}\n`);
  process.exitCode = 1;
}
