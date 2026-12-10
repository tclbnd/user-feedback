import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const DANGEROUS_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const PRIVILEGE_WHITELIST = ['PUBLIC', 'CLIENT_ONLY', 'ATTORNEY_WORK', 'SEALED', 'COURT_ORDER'];
const RETENTION_WHITELIST = new Set(['statute-5y', 'statute-20y', 'permanent']);
const STRONG_HASH_BYTES = { sha256: 32, sha384: 48, sha512: 64 };

const IPV4_BLOCK_RANGES = [
  [0x00000000, 0x00ffffff], // 0.0.0.0/8
  [0x0a000000, 0x0affffff], // 10/8
  [0x64400000, 0x647fffff], // 100.64/10 CGNAT
  [0x7f000000, 0x7fffffff], // 127/8 loopback
  [0xa9fe0000, 0xa9feffff], // 169.254/16 link-local
  [0xac100000, 0xac1fffff], // 172.16/12
  [0xc0a80000, 0xc0a8ffff], // 192.168/16
  [0xc0000000, 0xc00000ff], // 192.0.0/24
  [0xc0000200, 0xc00002ff], // 192.0.2/24
  [0xc0586300, 0xc05863ff], // 192.88.99/24
  [0xc6120000, 0xc613ffff], // 198.18/15 benchmark
  [0xc6336400, 0xc63364ff], // 198.51.100/24
  [0xcb007100, 0xcb0071ff], // 203.0.113/24
  [0xe0000000, 0xffffffff], // multicast and reserved 224/4
];

const HTML_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  iexcl: '¡', cent: '¢', pound: '£', curren: '¤', yen: '¥', brvbar: '¦',
  sect: '§', uml: '¨', copy: '©', ordf: 'ª', laquo: '«', not: '¬',
  shy: '­', reg: '®', macr: '¯', deg: '°', plusmn: '±', sup2: '²',
  sup3: '³', acute: '´', micro: 'µ', para: '¶', middot: '·', cedil: '¸',
  sup1: '¹', ordm: 'º', raquo: '»', frac14: '¼', frac12: '½', frac34: '¾',
  times: '×', divide: '÷', nbspa: ' ', hellip: '…', mdash: '—',
  ndash: '–', lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”', dagger: '†',
  Dagger: '‡', bull: '•', permil: '‰', prime: '′', Prime: '″',
  euro: '€', trade: '™', larr: '←', uarr: '↑', rarr: '→', darr: '↓',
  harr: '↔', forall: '∀', exist: '∃', empty: '∅', nabla: '∇', isin: '∈',
  notin: '∉', ni: '∋', prod: '∏', sum: '∑', minus: '−', lowast: '∗',
  radic: '√', prop: '∝', infin: '∞', ang: '∠', and: '∧', or: '∨',
  cap: '∩', cup: '∪', int: '∫', there4: '∴', sim: '∼', cong: '≅',
  asymp: '≈', ne: '≠', equiv: '≡', le: '≤', ge: '≥', sub: '⊂',
  sup: '⊃', nsub: '⊄', sube: '⊆', supe: '⊇', oplus: '⊕', otimes: '⊗',
  perp: '⊥', sdot: '⋅', lceil: '⌈', rceil: '⌉', lfloor: '⌊', rfloor: '⌋',
  lang: '〈', rang: '〉', loz: '◊', spades: '♠', clubs: '♣', hearts: '♥',
  diams: '♦',
};

function decodeCodePoint(n) {
  try { return String.fromCodePoint(n); } catch { return ''; }
}

function decodeHtmlEntitiesDeep(input) {
  const initial = String(input ?? '');
  if (!initial.includes('&')) return initial;
  let s = initial;
  for (let round = 0; round < 16; round += 1) {
    const before = s;
    s = s.replace(/&#([0-9]+);?/g, (_m, digits) => decodeCodePoint(Number(digits)));
    s = s.replace(/&#x([0-9a-fA-F]+);?/g, (_m, hex) => decodeCodePoint(parseInt(hex, 16)));
    s = s.replace(/&([a-zA-Z][a-zA-Z0-9]{1,31});/g, (m, name) => {
      const value = HTML_ENTITIES[name.toLowerCase()];
      return value === undefined ? m : value;
    });
    if (s === before) break;
  }
  return s;
}

function hasInvalidPercentEncoding(s) {
  return /%(?![0-9A-Fa-f]{2})/.test(s);
}

function decodePercentDeep(input) {
  let s = String(input);
  for (let i = 0; i < 12; i += 1) {
    if (!/%[0-9A-Fa-f]{2}/.test(s)) break;
    let next;
    try {
      next = decodeURIComponent(s);
    } catch {
      return null;
    }
    if (next === s) break;
    s = next;
  }
  return s;
}

function pathHasTraversal(pathPart) {
  if (!pathPart) return false;
  if (pathPart.split('/').some((seg) => seg === '.' || seg === '..')) return true;
  const decoded = decodePercentDeep(pathPart);
  if (decoded === null) return true;
  return decoded.split('/').some((seg) => seg === '.' || seg === '..');
}

function parseStandardIPv4(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return null;
  const parts = [m[1], m[2], m[3], m[4]].map(Number);
  if (parts.some((n) => n > 255)) return null;
  if ([m[1], m[2], m[3], m[4]].some((label) => label.length > 1 && label.startsWith('0'))) {
    return null;
  }
  return (((parts[0] << 24) | (parts[1] << 16) | (parts[2] << 8) | parts[3]) >>> 0);
}

function isNumericIpLikeHost(host) {
  if (/^\d+$/.test(host) || /^0x[0-9a-f]+$/i.test(host)) return true;
  const labels = host.split('.');
  return labels.length >= 2 && labels.length <= 4
    && labels.every((label) => /^(?:0x[0-9a-f]+|0[0-7]+|\d+|[0-9a-f]{1,8})$/i.test(label));
}

function isForbiddenIPv4Int(value) {
  const n = value >>> 0;
  return IPV4_BLOCK_RANGES.some(([start, end]) => n >= start && n <= end);
}

function parseIPv6Host(rawHost) {
  let s = String(rawHost);
  s = s.replace(/%25/gi, '%');
  const zoneAt = s.indexOf('%');
  if (zoneAt >= 0) s = s.slice(0, zoneAt);
  let embeddedV4 = null;
  if (s.includes('.')) {
    const colon = s.lastIndexOf(':');
    if (colon < 0) return null;
    const v4 = parseStandardIPv4(s.slice(colon + 1));
    if (v4 === null) return null;
    embeddedV4 = v4;
    s = `${s.slice(0, colon + 1)}${(v4 >>> 16).toString(16)}:${(v4 & 0xffff).toString(16)}`;
  }
  let tokens;
  const doubleColon = s.indexOf('::');
  if (doubleColon >= 0) {
    const left = s.slice(0, doubleColon);
    const right = s.slice(doubleColon + 2);
    const leftParts = left ? left.split(':') : [];
    const rightParts = right ? right.split(':') : [];
    const missing = 8 - leftParts.length - rightParts.length;
    if (missing < 0) return null;
    tokens = [...leftParts, ...Array.from({ length: missing }, () => '0'), ...rightParts];
  } else {
    tokens = s.split(':');
  }
  if (tokens.length !== 8) return null;
  const groups = [];
  for (const token of tokens) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(token)) return null;
    groups.push(parseInt(token, 16));
  }
  return { groups, embeddedV4 };
}

function isForbiddenIPv6(parsed) {
  const g = parsed.groups;
  if (g.every((x) => x === 0)) return true; // ::
  if (g.slice(0, 7).every((x) => x === 0) && g[7] === 1) return true; // ::1
  if ((g[0] & 0xfe00) === 0xfc00) return true; // fc00::/7 ULA
  if ((g[0] & 0xffc0) === 0xfe80) return true; // fe80::/10 link-local
  if ((g[0] & 0xff00) === 0xff00) return true; // ff00::/8 multicast
  if (g[0] === 0x2002) return true; // 2002::/16 6to4
  if (g[0] === 0x2001 && g[1] === 0x0000) return true; // 2001::/32 Teredo
  if (g[0] === 0x2001 && g[1] === 0x0db8) return true; // 2001:db8::/32 documentation
  if (g[0] === 0x0100 && g[1] === 0x0000) return true; // 100::/64 discard
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
    const v4 = parsed.embeddedV4 ?? (((g[6] << 16) | g[7]) >>> 0);
    return isForbiddenIPv4Int(v4); // ::ffff: mapped private/reserved IPv4
  }
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return true; // 64:ff9b::/96 NAT64
  }
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0001) {
    return true; // 64:ff9b:1::/48 NAT64
  }
  return false;
}

function isForbiddenDomain(host) {
  const h = String(host).toLowerCase().replace(/\.+$/, '');
  return h === 'localhost'
    || h === 'ip6-localhost'
    || h === 'ip6-loopback'
    || h.endsWith('.localhost')
    || h.endsWith('.local')
    || h.endsWith('.internal')
    || h.endsWith('.home.arpa');
}

function validateRelativeEndpoint(s) {
  if (!s.startsWith('/') || s.startsWith('//') || s.includes('\\')) return false;
  if (hasInvalidPercentEncoding(s)) return false;
  const queryOrHash = s.search(/[?#]/);
  const path = queryOrHash < 0 ? s : s.slice(0, queryOrHash);
  if (path.includes('//') || pathHasTraversal(path)) return false;
  const decodedPath = decodePercentDeep(path);
  if (decodedPath === null || /[\\\p{Cc}\p{Cf}]/u.test(decodedPath)) return false;
  return true;
}

function validateAbsoluteEndpoint(s) {
  const schemeMatch = /^([A-Za-z][A-Za-z0-9+.-]*):/.exec(s);
  if (!schemeMatch || schemeMatch[1].toLowerCase() !== 'https') return false;
  let rest = s.slice(schemeMatch[0].length);
  if (!rest.startsWith('//')) return false;
  rest = rest.slice(2);

  let authorityEnd = rest.length;
  for (let i = 0; i < rest.length; i += 1) {
    if (rest[i] === '/' || rest[i] === '?' || rest[i] === '#') {
      authorityEnd = i;
      break;
    }
  }
  const authority = rest.slice(0, authorityEnd);
  const tail = rest.slice(authorityEnd);
  if (!authority || authority.includes('\\') || authority.includes('@')) return false;

  let host = '';
  let bracketed = false;
  if (authority[0] === '[') {
    bracketed = true;
    const close = authority.indexOf(']');
    if (close < 2) return false;
    host = authority.slice(1, close);
    const after = authority.slice(close + 1);
    if (after) {
      if (!/^:\d{1,5}$/.test(after) || Number(after.slice(1)) > 65535) return false;
    }
  } else {
    const colon = authority.lastIndexOf(':');
    if (colon >= 0) {
      host = authority.slice(0, colon);
      const port = authority.slice(colon + 1);
      if (!/^\d{1,5}$/.test(port) || Number(port) > 65535) return false;
    } else {
      host = authority;
    }
  }
  if (!host) return false;

  const standardV4 = parseStandardIPv4(host);
  if (bracketed) {
    const ipv6 = parseIPv6Host(host);
    if (!ipv6 || isForbiddenIPv6(ipv6)) return false;
  } else if (standardV4 !== null) {
    if (isForbiddenIPv4Int(standardV4)) return false;
  } else if (host.startsWith('[')) {
    return false;
  } else if (/^[0-9a-fA-F:]+$/.test(host) && host.includes(':')) {
    const ipv6 = parseIPv6Host(host);
    if (!ipv6 || isForbiddenIPv6(ipv6)) return false;
  } else if (isNumericIpLikeHost(host)) {
    return false;
  } else {
    if (isForbiddenDomain(host)) return false;
    if (!/^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?\.?$/.test(host)) return false;
  }

  let path = '';
  if (tail.startsWith('/')) {
    const delimiter = tail.search(/[?#]/);
    path = delimiter < 0 ? tail : tail.slice(0, delimiter);
  }
  if (hasInvalidPercentEncoding(path) || pathHasTraversal(path)) return false;
  const decodedPath = decodePercentDeep(path);
  if (decodedPath === null || /[\\\p{Cc}\p{Cf}]/u.test(decodedPath)) return false;
  return true;
}

export function isSafeEndpoint(value, { court = false } = {}) {
  if (typeof value !== 'string') return false;
  const s = value;
  if (/[\p{Cc}\p{Cf}\s]/u.test(s) || hasInvalidPercentEncoding(s)) return false;
  if (s.startsWith('/')) return !court && validateRelativeEndpoint(s);
  return validateAbsoluteEndpoint(s);
}

export function isSafeAnchorHref(value) {
  if (typeof value !== 'string') return false;
  const decoded = decodeHtmlEntitiesDeep(value).trim();
  if (/^#[\w.-]+$/.test(decoded)) return true;
  return isSafeEndpoint(decoded);
}

const HTML_ALLOWED_TAGS = new Set([
  'a', 'abbr', 'address', 'article', 'aside', 'b', 'bdi', 'bdo', 'blockquote',
  'br', 'caption', 'cite', 'code', 'col', 'colgroup', 'dd', 'del', 'div',
  'dl', 'dt', 'em', 'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4', 'h5',
  'h6', 'hr', 'i', 'img', 'ins', 'kbd', 'li', 'main', 'mark', 'ol', 'p',
  'pre', 'q', 's', 'samp', 'section', 'small', 'span', 'strong', 'sub',
  'sup', 'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'time', 'tr', 'u',
  'ul', 'var',
]);

const HTML_REMOVE_SUBTREE_TAGS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'input',
  'button', 'textarea', 'select', 'option', 'optgroup', 'svg', 'math', 'canvas',
  'video', 'audio', 'source', 'track', 'link', 'meta', 'base', 'template',
  'noscript', 'noembed', 'noframes', 'frame', 'frameset', 'dialog', 'details',
  'title', 'head', 'body', 'html', 'xml',
]);

const HTML_ALLOWED_ATTRS = new Set(['class', 'lang', 'title', 'href', 'src', 'alt']);
const HTML_VOID_TAGS = new Set(['br', 'hr', 'img', 'col']);

function parseHtmlTag(src, start) {
  let i = start + 1;
  let closing = false;
  if (src[i] === '/') {
    closing = true;
    i += 1;
  }
  const nameStart = i;
  while (i < src.length && /[A-Za-z0-9-]/.test(src[i])) i += 1;
  const name = src.slice(nameStart, i).toLowerCase();
  const attrs = [];
  let selfClosing = false;

  while (i < src.length) {
    const ch = src[i];
    if (ch === '<') {
      return { name, closing, attrs, selfClosing, end: i };
    }
    if (ch === '>') {
      i += 1;
      break;
    }
    if (ch === '/' && src[i + 1] === '>') {
      selfClosing = true;
      i += 2;
      break;
    }
    if (ch === '/') {
      i += 1;
      continue;
    }
    if (/\s/.test(ch)) {
      i += 1;
      continue;
    }

    const attrNameStart = i;
    while (i < src.length && !/[\s=>/]/.test(src[i])) i += 1;
    const rawName = src.slice(attrNameStart, i);
    let value = '';
    let hasValue = false;
    let quote = '';

    while (i < src.length && /\s/.test(src[i])) i += 1;
    if (src[i] === '=') {
      hasValue = true;
      i += 1;
      while (i < src.length && /\s/.test(src[i])) i += 1;
      if (src[i] === '"' || src[i] === "'") {
        quote = src[i];
        i += 1;
        const valueStart = i;
        while (i < src.length && src[i] !== quote) i += 1;
        value = src.slice(valueStart, i);
        if (src[i] === quote) i += 1;
      } else {
        const valueStart = i;
        while (i < src.length && !/[\s>"]/.test(src[i])) i += 1;
        value = src.slice(valueStart, i);
      }
    }
    attrs.push({ name: rawName.toLowerCase(), value, hasValue, quote });
  }
  return { name, closing, attrs, selfClosing, end: i };
}

function escapeHtmlText(value) {
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function neutralizeEncodedDangerousText(rawText) {
  if (!rawText.includes('&')) return rawText;
  const decoded = decodeHtmlEntitiesDeep(rawText);
  const containsDangerousMarkup = /(?:<!--|<!\[CDATA\[|<!DOCTYPE|<\s*\/?\s*(?:script|style|iframe|object|embed|applet|svg|math|form|input|button|textarea|select|option|optgroup|link|meta|base|template|noscript|noembed|noframes|frame|frameset)\b)/i.test(decoded);
  if (!containsDangerousMarkup) return rawText;
  // The source was entity-encoded text. Decode the mutation for analysis, sanitize
  // that representation, then re-escape the result so it remains text rather than markup.
  return escapeHtmlText(sanitizeRichText(decoded));
}

export function sanitizeRichText(input) {
  const src = String(input ?? '');
  let out = '';
  let i = 0;
  const stack = [];

  while (i < src.length) {
    if (src.startsWith('<!--', i)) {
      const end = src.indexOf('-->', i + 4);
      i = end < 0 ? src.length : end + 3;
      continue;
    }
    if (src.startsWith('<![CDATA[', i)) {
      const end = src.indexOf(']]>', i + 9);
      i = end < 0 ? src.length : end + 3;
      continue;
    }
    if (src[i] === '<') {
      if (src[i + 1] === '!' || src[i + 1] === '?') {
        const end = src.indexOf('>', i + 2);
        i = end < 0 ? src.length : end + 1;
        continue;
      }
      const nextCharacter = src[i + 1];
      if (/[A-Za-z]/.test(nextCharacter ?? '')
        || (nextCharacter === '/' && /[A-Za-z]/.test(src[i + 2] ?? ''))) {
        const tag = parseHtmlTag(src, i);
        i = tag.end;
        const top = stack[stack.length - 1];

        if (tag.closing) {
          let index = -1;
          for (let j = stack.length - 1; j >= 0; j -= 1) {
            if (stack[j].name === tag.name) {
              index = j;
              break;
            }
          }
          if (index >= 0) {
            const entry = stack[index];
            if (entry.emitClose && !entry.removed) out += `</${entry.name}>`;
            stack.length = index;
          }
          continue;
        }

        if (top?.removed) {
          stack.push({ name: tag.name, removed: true, emitClose: false });
          continue;
        }
        if (HTML_REMOVE_SUBTREE_TAGS.has(tag.name)) {
          stack.push({ name: tag.name, removed: true, emitClose: false });
          continue;
        }
        if (!HTML_ALLOWED_TAGS.has(tag.name)) {
          stack.push({ name: tag.name, removed: false, emitClose: false });
          continue;
        }

        const safeAttrs = [];
        for (const attr of tag.attrs) {
          if (!HTML_ALLOWED_ATTRS.has(attr.name)) continue;
          if (attr.name === 'href') {
            if (tag.name !== 'a' || !isSafeAnchorHref(attr.value)) continue;
          } else if (attr.name === 'src') {
            if (tag.name !== 'img' || !isSafeEndpoint(decodeHtmlEntitiesDeep(attr.value).trim())) continue;
          } else if (attr.name === 'alt' && tag.name !== 'img') {
            continue;
          }
          safeAttrs.push(attr);
        }

        out += `<${tag.name}`;
        for (const attr of safeAttrs) {
          const value = attr.hasValue ? attr.value : '';
          const quote = attr.quote === "'" ? "'" : '"';
          out += ` ${attr.name}=${quote}${value}${quote}`;
        }
        out += '>';
        if (!HTML_VOID_TAGS.has(tag.name)) {
          stack.push({ name: tag.name, removed: false, emitClose: true });
        }
        continue;
      }

      out += '<';
      i += 1;
      continue;
    }

    const nextLt = src.indexOf('<', i);
    const end = nextLt < 0 ? src.length : nextLt;
    if (!stack[stack.length - 1]?.removed) {
      out += neutralizeEncodedDangerousText(src.slice(i, end));
    }
    i = end;
  }

  for (let j = stack.length - 1; j >= 0; j -= 1) {
    if (stack[j].emitClose && !stack[j].removed) out += `</${stack[j].name}>`;
  }
  return out;
}

const CSS_SAFE_PROPERTIES = new Set([
  'color', 'background-color', 'background', 'background-image', 'opacity', 'visibility', 'display', 'float', 'clear',
  'position', 'top', 'right', 'bottom', 'left', 'z-index', 'cursor', 'appearance', '-webkit-appearance',
  'font', 'font-family', 'font-size', 'font-style', 'font-variant', 'font-weight',
  'line-height', 'letter-spacing', 'word-spacing', 'text-align', 'text-decoration',
  'text-decoration-line', 'text-decoration-color', 'text-decoration-style',
  'text-indent', 'text-transform', 'white-space', 'word-break', 'overflow-wrap',
  'hyphens', 'vertical-align',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'border', 'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-width', 'border-style', 'border-color', 'border-radius',
  'border-top-left-radius', 'border-top-right-radius', 'border-bottom-right-radius',
  'border-bottom-left-radius', 'outline', 'outline-width', 'outline-style',
  'outline-color', 'text-shadow', 'box-shadow', 'object-fit', 'width', 'min-width', 'max-width', 'height', 'min-height',
  'max-height', 'overflow', 'overflow-x', 'overflow-y',
  'list-style', 'list-style-type', 'list-style-position', 'list-style-image',
  'table-layout', 'border-collapse', 'border-spacing', 'caption-side',
  'page-break-before', 'page-break-after', 'page-break-inside',
  'break-before', 'break-after', 'break-inside',
  'print-color-adjust', '-webkit-print-color-adjust', 'counter-reset', 'counter-increment',
  'content', 'quotes', 'direction', 'unicode-bidi', 'box-sizing',
]);

function stripCssComments(input) {
  let current = String(input ?? '');
  for (let round = 0; round < 8; round += 1) {
    const before = current;
    current = current.replace(/\/\*[\s\S]*?\*\//g, '');
    current = current.replace(/<!--[\s\S]*?-->/g, '').replace(/<!--|-->/g, '');
    if (current === before) break;
  }
  return current;
}

function decodeCssEscapes(input) {
  const initial = String(input ?? '');
  if (!initial.includes('\\')) return initial;
  let current = initial;
  for (let round = 0; round < 8; round += 1) {
    let decoded = '';
    let changed = false;
    for (let i = 0; i < current.length; i += 1) {
      if (current[i] === '\\' && i + 1 < current.length) {
        const escape = /^\\([0-9a-fA-F]{1,6})([ \t\n\r\f]?)/.exec(current.slice(i));
        if (escape) {
          decoded += decodeCodePoint(parseInt(escape[1], 16));
          i += escape[0].length - 1;
          changed = true;
          continue;
        }
        decoded += current[i + 1];
        i += 1;
        changed = true;
        continue;
      }
      decoded += current[i];
    }
    current = decoded;
    if (!changed) break;
  }
  return current;
}

export function sanitizePrintCss(input) {
  const source = stripCssComments(input);
  const kept = [];
  for (const rawDeclaration of source.split(';')) {
    const declaration = rawDeclaration.trim();
    if (!declaration) continue;
    const normalized = decodeCssEscapes(declaration);
    if (/@[a-zA-Z-]+/.test(normalized)) continue;
    if (/expression\s*\(|url\s*\(|image-set\s*\(|behavior\b|-moz-binding\b|javascript\s*:|vbscript\s*:|data\s*:/i.test(normalized)) {
      continue;
    }
    const colon = declaration.indexOf(':');
    if (colon < 0) continue;
    const propertyRaw = declaration.slice(0, colon).trim();
    const valueRaw = declaration.slice(colon + 1).trim();
    const property = decodeCssEscapes(propertyRaw).toLowerCase().replace(/\s+/g, '');
    if (!CSS_SAFE_PROPERTIES.has(property)) continue;
    kept.push(`${propertyRaw}: ${valueRaw}`);
  }
  return kept.join('; ');
}

const OMIT = Symbol('omit');

function defineOutputProperty(out, key, value) {
  Object.defineProperty(out, key, {
    value,
    writable: true,
    enumerable: true,
    configurable: true,
  });
}

function cleanPrivilegeLevels(value, removed) {
  if (!Array.isArray(value)) {
    removed.levels += 1;
    return [];
  }
  const kept = [];
  const seen = new Set();
  for (const item of value) {
    if (typeof item !== 'string') {
      removed.levels += 1;
      continue;
    }
    const normalized = item.trim().toUpperCase();
    if (!PRIVILEGE_WHITELIST.includes(normalized)) {
      removed.levels += 1;
      continue;
    }
    if (seen.has(normalized)) continue;
    seen.add(normalized);
    kept.push(normalized);
  }
  return kept;
}

function cleanRetentionRule(value, removed) {
  if (typeof value !== 'string') {
    removed.policies += 1;
    return OMIT;
  }
  const normalized = value.trim().toLowerCase();
  if (!RETENTION_WHITELIST.has(normalized)) {
    removed.policies += 1;
    return OMIT;
  }
  return normalized;
}

function cleanDmsHeaders(value, removed) {
  const out = {};
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    removed.headers += 1;
    return out;
  }

  const candidates = [];
  const lowercaseCounts = new Map();
  for (const [key, headerValue] of Object.entries(value)) {
    if (DANGEROUS_KEYS.has(key)) {
      removed.keys += 1;
      continue;
    }
    if (headerValue && typeof headerValue === 'object') cleanNode(headerValue, removed);
    const lower = key.toLowerCase();
    lowercaseCounts.set(lower, (lowercaseCounts.get(lower) || 0) + 1);
    candidates.push({ key, headerValue, lower });
  }

  for (const candidate of candidates) {
    const hasControl = /[\r\n\0]/.test(candidate.key)
      || (typeof candidate.headerValue === 'string' && /[\r\n\0]/.test(candidate.headerValue));
    const nonStringValue = typeof candidate.headerValue !== 'string';
    const duplicate = lowercaseCounts.get(candidate.lower) > 1;
    if (hasControl || nonStringValue || duplicate) {
      removed.headers += 1;
      continue;
    }
    defineOutputProperty(out, candidate.key, candidate.headerValue);
  }
  return out;
}

function cleanNode(value, removed) {
  if (Array.isArray(value)) return value.map((item) => cleanNode(item, removed));
  if (!value || typeof value !== 'object') return value;

  const out = {};
  for (const [key, val] of Object.entries(value)) {
    if (DANGEROUS_KEYS.has(key)) {
      removed.keys += 1;
      continue;
    }

    if (key === 'courtFilingUrl' || key === 'docketViewUrl' || key === 'clauseRefUrl') {
      if (!isSafeEndpoint(val, { court: key === 'courtFilingUrl' })) {
        removed.addresses += 1;
      } else {
        defineOutputProperty(out, key, val);
      }
    } else if (key === 'privilegeLevels') {
      defineOutputProperty(out, key, cleanPrivilegeLevels(val, removed));
    } else if (key === 'retentionRule') {
      const cleaned = cleanRetentionRule(val, removed);
      if (cleaned !== OMIT) defineOutputProperty(out, key, cleaned);
    } else if (key === 'dmsHeaders') {
      defineOutputProperty(out, key, cleanDmsHeaders(val, removed));
    } else if ((key === 'briefNoteHtml' || key === 'redactionNoticeHtml') && typeof val === 'string') {
      defineOutputProperty(out, key, sanitizeRichText(val));
    } else if (key === 'docketPrintCss' && typeof val === 'string') {
      defineOutputProperty(out, key, sanitizePrintCss(val));
    } else {
      defineOutputProperty(out, key, cleanNode(val, removed));
    }
  }
  return out;
}

function compareCodeUnits(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function compareStringArrays(a, b) {
  const length = Math.min(a.length, b.length);
  for (let i = 0; i < length; i += 1) {
    const comparison = compareCodeUnits(String(a[i]), String(b[i]));
    if (comparison !== 0) return comparison;
  }
  return a.length - b.length;
}

export function normalizeDocketNo(value) {
  return String(value ?? '')
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .toUpperCase();
}

export function enumerateSimpleCycles(nodes, adjacency) {
  const starts = [...nodes].sort(compareCodeUnits);
  const rank = new Map(starts.map((node, index) => [node, index]));
  const cycles = [];

  for (const start of starts) {
    const path = [start];
    const visited = new Set([start]);

    const dfs = (current) => {
      const neighbors = adjacency.get(current) || [];
      for (const next of neighbors) {
        if (next === start) {
          cycles.push([...path, start]);
          continue;
        }
        if (!rank.has(next) || rank.get(next) < rank.get(start)) continue;
        if (visited.has(next)) continue;
        visited.add(next);
        path.push(next);
        dfs(next);
        path.pop();
        visited.delete(next);
      }
    };

    dfs(start);
  }

  const unique = new Map();
  for (const cycle of cycles) unique.set(cycle.join('\u0000'), cycle);
  return [...unique.values()].sort(compareStringArrays);
}

function matterIdentifier(matter) {
  if (!matter || typeof matter !== 'object') return '';
  return matter.id ?? matter.matterNo ?? matter.matterId ?? matter.caseNo ?? matter.docketId ?? '';
}

function relationTargetId(relation) {
  if (typeof relation === 'string' || typeof relation === 'number') return String(relation);
  if (relation && typeof relation === 'object') {
    const target = relation.id ?? relation.matterId ?? relation.relatedMatterId
      ?? relation.targetId ?? relation.matterNo ?? relation.caseNo;
    return target === undefined || target === null ? null : String(target);
  }
  return null;
}

export function analyzeMatterTopology(config) {
  const matters = config && Array.isArray(config.matters) ? config.matters : [];
  const offices = new Map();

  for (const matter of matters) {
    if (!matter || typeof matter !== 'object') continue;
    const office = matter.officeCode === undefined || matter.officeCode === null
      ? ''
      : String(matter.officeCode);
    if (!office) continue;
    if (!offices.has(office)) offices.set(office, []);
    offices.get(office).push(matter);
  }

  const duplicate_dockets = [];
  const conflict_cycles = [];
  const sortedOffices = [...offices.entries()].sort(([a], [b]) => compareCodeUnits(a, b));

  for (const [officeCode, officeMatters] of sortedOffices) {
    const matterById = new Map();
    for (const matter of officeMatters) {
      const id = String(matterIdentifier(matter));
      if (id && !matterById.has(id)) matterById.set(id, matter);
    }

    const docketOwners = new Map();
    for (const matter of officeMatters) {
      const matterId = String(matterIdentifier(matter));
      if (!matterId || !Array.isArray(matter.dockets)) continue;
      const seenInMatter = new Set();
      for (const docket of matter.dockets) {
        const rawNo = docket && typeof docket === 'object' ? docket.docketNo : docket;
        if (typeof rawNo !== 'string') continue;
        const docketNo = normalizeDocketNo(rawNo);
        if (!docketNo || seenInMatter.has(docketNo)) continue;
        seenInMatter.add(docketNo);
        if (!docketOwners.has(docketNo)) docketOwners.set(docketNo, new Set());
        docketOwners.get(docketNo).add(matterId);
      }
    }

    for (const [docketNo, owners] of docketOwners) {
      if (owners.size < 2) continue;
      duplicate_dockets.push({
        officeCode,
        docketNo,
        matters: [...owners].sort(compareCodeUnits),
      });
    }

    const adjacency = new Map([...matterById.keys()].map((id) => [id, []]));
    for (const matter of officeMatters) {
      const from = String(matterIdentifier(matter));
      if (!matterById.has(from) || !Array.isArray(matter.relatedMatters)) continue;
      const edges = new Set();
      for (const relation of matter.relatedMatters) {
        const to = relationTargetId(relation);
        if (to !== null && matterById.has(to)) edges.add(to);
      }
      adjacency.set(from, [...edges]);
    }

    for (const cycle of enumerateSimpleCycles(matterById.keys(), adjacency)) {
      conflict_cycles.push([officeCode, ...cycle]);
    }
  }

  duplicate_dockets.sort((a, b) =>
    compareCodeUnits(a.officeCode, b.officeCode) || compareCodeUnits(a.docketNo, b.docketNo));
  conflict_cycles.sort(compareStringArrays);
  return { duplicate_dockets, conflict_cycles };
}

export function cleanMatterPolicies(val) {
  const removed = { addresses: 0, levels: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanNode(val, removed);
  const topology = analyzeMatterTopology(config);
  return { ok: true, config, removed, ...topology };
}

function toPosixPath(value) {
  return String(value).split(sep).join('/');
}

function isPathInside(root, target) {
  return target === root || target.startsWith(`${root}${sep}`);
}

function walkFiles(root) {
  const files = [];
  const walk = (directory, prefix) => {
    let entries;
    try {
      entries = readdirSync(directory, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
      const full = join(directory, entry.name);
      if (entry.isDirectory()) {
        walk(full, rel);
      } else if (entry.isFile()) {
        files.push({ rel, full });
      }
    }
  };
  walk(root, '');
  files.sort((a, b) => compareCodeUnits(a.rel, b.rel));
  return files;
}

export function evaluateIntegrity(buf, integrity) {
  if (Array.isArray(integrity)) integrity = integrity.join(' ');
  if (typeof integrity !== 'string' || !integrity.trim()) return [{ reason: 'missing' }];

  const issues = [];
  for (const token of integrity.trim().split(/\s+/).filter(Boolean)) {
    const dash = token.indexOf('-');
    if (dash <= 0) {
      issues.push({ reason: 'malformed' });
      continue;
    }
    const algorithm = token.slice(0, dash).toLowerCase();
    const digest = token.slice(dash + 1);
    if (!Object.prototype.hasOwnProperty.call(STRONG_HASH_BYTES, algorithm)) {
      issues.push({ reason: 'weak_algorithm' });
      continue;
    }
    if (!/^[A-Za-z0-9+/]+={0,2}$/.test(digest) || digest.length % 4 !== 0) {
      issues.push({ reason: 'malformed' });
      continue;
    }
    let decoded;
    try {
      decoded = Buffer.from(digest, 'base64');
    } catch {
      issues.push({ reason: 'malformed' });
      continue;
    }
    if (decoded.length !== STRONG_HASH_BYTES[algorithm] || decoded.toString('base64') !== digest) {
      issues.push({ reason: 'malformed' });
      continue;
    }
    const actual = createHash(algorithm).update(buf).digest('base64');
    if (actual !== digest) issues.push({ reason: 'mismatch' });
  }
  return issues;
}

function manifestReferencePaths(spec) {
  if (typeof spec === 'string') return [{ kind: 'file', path: spec }];
  if (!spec || typeof spec !== 'object') return [];
  const refs = [];
  if (typeof spec.file === 'string') refs.push({ kind: 'file', path: spec.file });
  const assets = Array.isArray(spec.assets)
    ? spec.assets
    : typeof spec.assets === 'string' ? [spec.assets] : [];
  for (const asset of assets) {
    if (typeof asset === 'string') refs.push({ kind: 'asset', path: asset });
    else if (asset && typeof asset === 'object' && typeof asset.path === 'string') {
      refs.push({ kind: 'asset', path: asset.path });
    }
  }
  return refs;
}

function normalizeImportTarget(target, chunks, root, chunkFileByRel) {
  if (target === undefined || target === null) return null;
  let value = target;
  if (typeof target === 'object') {
    value = target.chunk ?? target.id ?? target.name ?? target.file ?? target.path;
  }
  if (typeof value !== 'string' && typeof value !== 'number') return null;
  const raw = String(value);
  if (Object.prototype.hasOwnProperty.call(chunks, raw)) return raw;
  const resolved = resolve(root, raw);
  return chunkFileByRel.get(toPosixPath(relative(root, resolved))) ?? null;
}

export function auditCounselBundle(dir) {
  const root = resolve(dir);
  let manifest;
  try {
    manifest = JSON.parse(readFileSync(join(root, 'counsel-ui-manifest.json'), 'utf8'));
  } catch (error) {
    throw new Error(`cannot read counsel-ui-manifest.json in ${root}: ${error.message}`);
  }

  const allFiles = walkFiles(root);
  const broken_refs = [];
  const sri_issues = [];
  const referencedRels = new Set(['counsel-ui-manifest.json']);
  const scriptRels = new Set();
  const chunkIds = [];
  const chunkAdjacency = new Map();
  const chunkFileByRel = new Map();
  const chunks = manifest.chunks && typeof manifest.chunks === 'object' && !Array.isArray(manifest.chunks)
    ? manifest.chunks
    : {};

  for (const [chunkId, spec] of Object.entries(chunks)) {
    chunkIds.push(chunkId);
    chunkAdjacency.set(chunkId, []);
    const refs = manifestReferencePaths(spec);

    for (const ref of refs) {
      const resolved = resolve(root, ref.path);
      const rel = toPosixPath(relative(root, resolved));
      const inside = isPathInside(root, resolved);
      let isFile = false;
      try {
        isFile = statSync(resolved).isFile();
      } catch {
        isFile = false;
      }

      if (!inside || !isFile) {
        broken_refs.push({ chunk: chunkId, path: ref.path });
        continue;
      }

      referencedRels.add(rel);
      if (ref.kind === 'file') {
        chunkFileByRel.set(rel, chunkId);
        scriptRels.add(rel);
        let buffer = Buffer.alloc(0);
        try {
          buffer = readFileSync(resolved);
        } catch {
          buffer = Buffer.alloc(0);
        }
        for (const issue of evaluateIntegrity(buffer, spec?.integrity)) {
          sri_issues.push({ chunk: chunkId, path: ref.path, reason: issue.reason });
        }
      } else if (/\.(?:js|mjs|cjs)$/i.test(rel)) {
        scriptRels.add(rel);
      }
    }
  }

  for (const [chunkId, spec] of Object.entries(chunks)) {
    const imports = spec && Array.isArray(spec.imports) ? spec.imports : [];
    const edges = new Set();
    for (const imported of imports) {
      const target = normalizeImportTarget(imported, chunks, root, chunkFileByRel);
      if (target !== null) edges.add(String(target));
    }
    chunkAdjacency.set(chunkId, [...edges]);
  }

  const module_cycles = enumerateSimpleCycles(chunkIds, chunkAdjacency);
  const orphan_assets = allFiles
    .map((file) => file.rel)
    .filter((rel) => !referencedRels.has(rel) && !rel.endsWith('.map'))
    .sort(compareCodeUnits);
  const credential_locations = findCredentialLocations(root, scriptRels);

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}
const CREDENTIAL_PATTERN = /LEX_CRED_[A-Z0-9]{16,}/g;
const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map([...VLQ_ALPHABET].map((character, index) => [character, index]));

function lineAndColumnAt(text, index) {
  const before = text.slice(0, index);
  const line = before.split('\n').length;
  const lineStart = before.lastIndexOf('\n') + 1;
  return { line, column: index - lineStart + 1 };
}

function findLastSourceMappingUrl(text) {
  const pattern = /sourceMappingURL\s*=\s*([^\r\n]+)/gi;
  let match;
  let raw = null;
  while ((match = pattern.exec(text)) !== null) raw = match[1];
  if (raw === null) return null;
  return raw
    .trim()
    .replace(/\*\/\s*$/, '')
    .trim()
    .replace(/^["']|["']$/g, '')
    .trim();
}

function parseDataSourceMap(url) {
  if (!url.startsWith('data:')) return null;
  const comma = url.indexOf(',');
  if (comma < 0) return null;
  const metadata = url.slice(5, comma);
  const payload = url.slice(comma + 1);
  try {
    if (/;base64(?:;|$)/i.test(metadata)) {
      return JSON.parse(Buffer.from(payload.replace(/\s+/g, ''), 'base64').toString('utf8'));
    }
    return JSON.parse(decodeURIComponent(payload));
  } catch {
    return null;
  }
}

function loadSourceMapReference(url, baseDirectory, visited) {
  if (typeof url !== 'string' || !url) return null;
  if (url.startsWith('data:')) {
    const map = parseDataSourceMap(url);
    return map ? { map, baseDirectory, key: `data:${url.length}:${url.slice(0, 80)}` } : null;
  }
  if (/^https?:\/\//i.test(url)) return null;

  let pathPart = url;
  if (url.startsWith('file:')) {
    try {
      pathPart = fileURLToPath(url);
    } catch {
      pathPart = url.slice(5);
    }
  }
  pathPart = pathPart.split('#')[0].split('?')[0];
  try {
    pathPart = decodeURIComponent(pathPart);
  } catch {
    // Keep the original path when percent decoding fails.
  }

  const resolved = isAbsolute(pathPart) ? pathPart : resolve(baseDirectory, pathPart);
  if (visited.has(resolved)) return null;
  visited.add(resolved);

  let text;
  try {
    text = readFileSync(resolved, 'utf8');
  } catch {
    return null;
  }
  let map;
  try {
    map = JSON.parse(text);
  } catch {
    return null;
  }
  return { map, baseDirectory: dirname(resolved), key: resolved };
}

function decodeVLQSegment(segment) {
  const values = [];
  let accumulator = 0;
  let shift = 0;
  for (const character of segment) {
    const digit = VLQ_VALUE.get(character);
    if (digit === undefined) throw new Error('invalid VLQ character');
    accumulator += (digit & 0x1f) * (2 ** shift);
    if ((digit & 0x20) !== 0) {
      shift += 5;
      continue;
    }
    const negative = (accumulator & 1) === 1;
    const magnitude = accumulator >> 1;
    values.push(negative ? -magnitude : magnitude);
    accumulator = 0;
    shift = 0;
  }
  if (shift !== 0) throw new Error('unterminated VLQ');
  return values;
}

function parseSourceMapMappings(mappings) {
  const lines = new Map();
  if (typeof mappings !== 'string') return lines;

  let sourceIndex = 0;
  let sourceLine = 0;
  let sourceColumn = 0;
  let nameIndex = 0;
  const rawLines = mappings.replace(/\r/g, '').split(';');

  for (let lineIndex = 0; lineIndex < rawLines.length; lineIndex += 1) {
    const segments = [];
    let generatedColumn = 0;
    if (rawLines[lineIndex]) {
      for (const segmentText of rawLines[lineIndex].split(',')) {
        try {
          const values = decodeVLQSegment(segmentText);
          if (values.length !== 1 && values.length !== 4 && values.length !== 5) continue;
          generatedColumn += values[0];
          let currentSourceIndex = sourceIndex;
          let currentSourceLine = sourceLine;
          let currentSourceColumn = sourceColumn;
          let currentNameIndex = nameIndex;
          if (values.length >= 4) {
            currentSourceIndex += values[1];
            currentSourceLine += values[2];
            currentSourceColumn += values[3];
            sourceIndex = currentSourceIndex;
            sourceLine = currentSourceLine;
            sourceColumn = currentSourceColumn;
          }
          if (values.length === 5) {
            currentNameIndex += values[4];
            nameIndex = currentNameIndex;
          }
          segments.push({
            generatedColumn,
            sourceIndex: currentSourceIndex,
            sourceLine: currentSourceLine,
            sourceColumn: currentSourceColumn,
            nameIndex: currentNameIndex,
          });
        } catch {
          // Isolate a malformed segment/line without discarding the rest of the map.
        }
      }
    }
    lines.set(lineIndex, segments);
  }
  return lines;
}

function collectSourceMapProviders(map, baseDirectory, offsetLine, offsetColumn, visited, providers) {
  if (!map || typeof map !== 'object') return providers;

  if (Array.isArray(map.sections)) {
    for (const section of map.sections) {
      if (!section || typeof section !== 'object') continue;
      const offset = section.offset || {};
      const sectionLine = Number.isFinite(Number(offset.line)) ? Number(offset.line) : 0;
      const sectionColumn = Number.isFinite(Number(offset.column)) ? Number(offset.column) : 0;
      if (section.map && typeof section.map === 'object') {
        collectSourceMapProviders(
          section.map, baseDirectory,
          offsetLine + sectionLine, offsetColumn + sectionColumn,
          visited, providers,
        );
      } else if (typeof section.url === 'string') {
        const loaded = loadSourceMapReference(section.url, baseDirectory, visited);
        if (loaded) {
          collectSourceMapProviders(
            loaded.map, loaded.baseDirectory,
            offsetLine + sectionLine, offsetColumn + sectionColumn,
            visited, providers,
          );
        }
      }
    }
    return providers;
  }

  if (typeof map.mappings === 'string') {
    providers.push({
      offsetLine,
      offsetColumn,
      map,
      baseDirectory,
      lines: parseSourceMapMappings(map.mappings),
    });
  }
  return providers;
}

function buildSourceMapContext(scriptFull, scriptText) {
  const url = findLastSourceMappingUrl(scriptText);
  if (!url) return null;
  const visited = new Set();
  const providers = [];

  if (url.startsWith('data:')) {
    const map = parseDataSourceMap(url);
    if (map) collectSourceMapProviders(map, dirname(scriptFull), 0, 0, visited, providers);
  } else {
    const loaded = loadSourceMapReference(url, dirname(scriptFull), visited);
    if (loaded) {
      collectSourceMapProviders(loaded.map, loaded.baseDirectory, 0, 0, visited, providers);
    }
  }
  return providers.length > 0 ? { providers } : null;
}

function locateSourceMapping(context, lineOneBased, columnOneBased) {
  const generatedLine = lineOneBased - 1;
  const generatedColumn = columnOneBased - 1;
  const applicable = context.providers
    .filter((provider) => generatedLine > provider.offsetLine
      || (generatedLine === provider.offsetLine && generatedColumn >= provider.offsetColumn))
    .sort((a, b) => b.offsetLine - a.offsetLine || b.offsetColumn - a.offsetColumn);

  for (const provider of applicable) {
    const localLine = generatedLine - provider.offsetLine;
    const localColumn = generatedLine === provider.offsetLine
      ? generatedColumn - provider.offsetColumn
      : generatedColumn;
    const segments = provider.lines.get(localLine);
    if (!segments) continue;
    let best = null;
    for (const segment of segments) {
      if (segment.generatedColumn <= localColumn
        && (!best || segment.generatedColumn > best.generatedColumn)) {
        best = segment;
      }
    }
    if (best) return { provider, segment: best };
  }
  return null;
}

function hasUriScheme(value) {
  return /^[a-z][a-z0-9+.-]*:/i.test(String(value));
}

function joinLogicalSource(sourceRoot, source) {
  if (hasUriScheme(source)) return source;
  if (sourceRoot && hasUriScheme(sourceRoot)) {
    try {
      return new URL(source, sourceRoot).href;
    } catch {
      // Fall through to lexical joining.
    }
  }
  const rootPart = sourceRoot ? String(sourceRoot).replace(/\/+$/, '') : '';
  const combined = rootPart ? `${rootPart}/${source}` : String(source);
  const normalized = [];
  for (const part of combined.split('/')) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (normalized.length > 0 && normalized[normalized.length - 1] !== '..') normalized.pop();
      else normalized.push('..');
    } else {
      normalized.push(part);
    }
  }
  return normalized.join('/');
}

function formatMappedSource(provider, segment, auditRoot) {
  const source = Array.isArray(provider.map.sources)
    ? provider.map.sources[segment.sourceIndex]
    : undefined;
  if (source === undefined || source === null) return null;
  const sourceRoot = typeof provider.map.sourceRoot === 'string' ? provider.map.sourceRoot : '';
  if (hasUriScheme(source) || hasUriScheme(sourceRoot)) {
    return joinLogicalSource(sourceRoot, source);
  }
  try {
    const fullSource = resolve(provider.baseDirectory, sourceRoot || '', String(source));
    return toPosixPath(relative(auditRoot, fullSource));
  } catch {
    return joinLogicalSource(sourceRoot, source);
  }
}

function findCredentialLocations(root, scriptRels) {
  const locations = [];
  for (const rel of scriptRels) {
    const scriptFull = join(root, rel);
    let scriptText;
    try {
      scriptText = readFileSync(scriptFull, 'utf8');
    } catch {
      continue;
    }

    let context;
    CREDENTIAL_PATTERN.lastIndex = 0;
    let match;
    while ((match = CREDENTIAL_PATTERN.exec(scriptText)) !== null) {
      const credential = match[0];
      const position = lineAndColumnAt(scriptText, match.index);
      if (context === undefined) context = buildSourceMapContext(scriptFull, scriptText);

      let source = null;
      let sourceLine = null;
      let sourceColumn = null;
      let confirmed = false;

      if (context) {
        const located = locateSourceMapping(context, position.line, position.column);
        if (located) {
          const { provider, segment } = located;
          source = formatMappedSource(provider, segment, root);
          sourceLine = segment.sourceLine + 1;
          sourceColumn = segment.sourceColumn + 1;
          const sourcesContent = provider.map.sourcesContent;
          const originalContent = Array.isArray(sourcesContent)
            ? sourcesContent[segment.sourceIndex]
            : null;
          if (typeof originalContent === 'string') {
            const originalLines = originalContent.split(/\r\n|\n|\r/);
            const originalLine = originalLines[segment.sourceLine] ?? '';
            const candidate = /^LEX_CRED_[A-Z0-9]{16,}/.exec(originalLine.slice(segment.sourceColumn));
            if (candidate && candidate[0] === credential) confirmed = true;
          }
        }
      }

      locations.push({
        file: rel,
        line: position.line,
        column: position.column,
        source,
        source_line: sourceLine,
        source_column: sourceColumn,
        confirmed,
      });
    }
  }
  return locations;
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanMatterPolicies(src);
  const a = auditCounselBundle(dir);
  return {
    ok: true, matters: (c.config.matters || []).length, removed: c.removed,
    duplicate_dockets: c.duplicate_dockets.length, conflict_cycles: c.conflict_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanMatterPolicies(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditCounselBundle(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node lexguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
