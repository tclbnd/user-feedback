import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ------------------------------------------------------------------ */
/* generic helpers                                                     */
/* ------------------------------------------------------------------ */

const lexCompare = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

function compareStringArrays(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i += 1) {
    const c = lexCompare(a[i], b[i]);
    if (c !== 0) return c;
  }
  return a.length - b.length;
}

function posixNormalize(path) {
  const isAbs = path.charAt(0) === '/';
  const out = [];
  for (const part of path.split('/')) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (out.length > 0 && out[out.length - 1] !== '..') out.pop();
      else if (!isAbs) out.push('..');
      continue;
    }
    out.push(part);
  }
  let result = out.join('/');
  if (isAbs) result = '/' + result;
  if (result === '') result = isAbs ? '/' : '.';
  return result;
}

function posixJoin(...parts) {
  return posixNormalize(parts.filter((p) => typeof p === 'string' && p !== '').join('/'));
}

function posixDir(p) {
  const i = p.lastIndexOf('/');
  return i <= 0 ? '' : p.slice(0, i);
}

/* ------------------------------------------------------------------ */
/* HTML entity expansion (addresses and attribute values)              */
/* ------------------------------------------------------------------ */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'",
  nbsp: ' ', copy: '©', reg: '®', trade: '™',
  hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”',
  laquo: '«', raquo: '»', times: '×', divide: '÷',
  deg: '°', para: '¶', sect: '§', micro: 'µ',
  frac12: '½', frac14: '¼', frac34: '¾',
  ehbar: 'Ĥ', euml: 'ë',
};

function decodeEntities(input) {
  return String(input).replace(
    /&(#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]+);?/g,
    (whole, body) => {
      if (body.charAt(0) === '#') {
        const cp = body.charAt(1) === 'x' || body.charAt(1) === 'X'
          ? parseInt(body.slice(2), 16)
          : parseInt(body.slice(1), 10);
        if (!Number.isInteger(cp) || cp < 0 || cp > 0x10ffff) return whole;
        try {
          return String.fromCodePoint(cp);
        } catch {
          return whole;
        }
      }
      const named = NAMED_ENTITIES[body.toLowerCase()];
      return named === undefined ? whole : named;
    },
  );
}

/* ------------------------------------------------------------------ */
/* address validation                                                  */
/* ------------------------------------------------------------------ */

function pctDecodeSegment(seg) {
  return seg.replace(/%[0-9a-fA-F]{2}/g, (m) => String.fromCodePoint(parseInt(m.slice(1), 16)));
}

function safeSitePath(pathPart) {
  if (pathPart.indexOf('\\') !== -1) return false;
  // encoded path separators
  if (/%2f|%5c/i.test(pathPart)) return false;
  for (const seg of pathPart.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') return false; // literal parent segment
    const decoded = pctDecodeSegment(seg);
    if (decoded === '..') return false; // encoded parent segment
    // a still-valid percent escape after one decode means multi-round encoding
    if (/%[0-9a-fA-F]{2}/.test(decoded)) return false;
  }
  return true;
}

function parseIPv4(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return null;
  const octets = [Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4])];
  if (octets.some((o) => o > 255)) return null;
  return octets;
}

function ipv4IsBlocked(o) {
  const a = o[0];
  const b = o[1];
  const c = o[2];
  if (a === 0) return true; // 0.0.0.0/8 unspecified / reserved
  if (a === 10) return true; // 10.0.0.0/8 private
  if (a === 127) return true; // loopback
  if (a === 100 && b >= 64 && b <= 127) return true; // CGNAT 100.64.0.0/10
  if (a === 169 && b === 254) return true; // link-local 169.254.0.0/16
  if (a === 172 && b >= 16 && b <= 31) return true; // private 172.16/12
  if (a === 192 && b === 168) return true; // private 192.168/16
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return true; // 192.0.0/24, 192.0.2/24
  if (a === 192 && b === 88 && c === 99) return true; // 192.88.99.0/24
  if (a === 198 && (b === 18 || b === 19)) return true; // benchmarking 198.18/15
  if (a === 198 && b === 51 && c === 100) return true; // TEST-NET-2
  if (a === 203 && b === 0 && c === 113) return true; // TEST-NET-3
  if (a >= 224) return true; // multicast 224/4 and reserved 240/4
  return false;
}

function parseIPv6(host) {
  let s = host.toLowerCase();
  if (s.indexOf('.') !== -1) {
    const lastColon = s.lastIndexOf(':');
    const tail = s.slice(lastColon + 1);
    const v4 = parseIPv4(tail);
    if (!v4) return null;
    const hi = ((v4[0] << 8) | v4[1]) >>> 0;
    const lo = ((v4[2] << 8) | v4[3]) >>> 0;
    s = s.slice(0, lastColon + 1) + hi.toString(16) + ':' + lo.toString(16);
  }
  let headParts;
  let tailParts;
  const double = s.indexOf('::');
  if (double !== -1) {
    headParts = s.slice(0, double).split(':').filter((p) => p !== '');
    tailParts = s.slice(double + 2).split(':').filter((p) => p !== '');
    const missing = 8 - headParts.length - tailParts.length;
    if (missing < 0) return null;
    var hextets = headParts.concat(new Array(missing).fill('0'), tailParts);
  } else {
    hextets = s.split(':');
  }
  if (hextets.length !== 8) return null;
  return hextets.map((x) => (/^[0-9a-f]{1,4}$/.test(x) ? parseInt(x, 16) : null));
}

function ipv6IsBlocked(hex) {
  if (hex.some((x) => x === null)) return true;
  const h0 = hex[0];
  const h6 = hex[6];
  const h7 = hex[7];
  // IPv4-mapped ::ffff:a.b.c.d (or hex form) follows IPv4 rules
  if (hex[0] === 0 && hex[1] === 0 && hex[2] === 0 && hex[3] === 0 && hex[4] === 0 && hex[5] === 0xffff) {
    return ipv4IsBlocked([(h6 >> 8) & 0xff, h6 & 0xff, (h7 >> 8) & 0xff, h7 & 0xff]);
  }
  // IPv4-compatible / loopback / unspecified
  if (hex[0] === 0 && hex[1] === 0 && hex[2] === 0 && hex[3] === 0 && hex[4] === 0 && hex[5] === 0) {
    if (h6 === 0 && h7 === 1) return true; // ::1
    if (h6 === 0 && h7 === 0) return true; // ::
    if (ipv4IsBlocked([(h6 >> 8) & 0xff, h6 & 0xff, (h7 >> 8) & 0xff, h7 & 0xff])) return true;
  }
  if ((h0 & 0xff00) === 0xff00) return true; // multicast ff00::/8
  if ((h0 & 0xfe00) === 0xfc00) return true; // unique local fc00::/7
  if ((h0 & 0xffc0) === 0xfe80) return true; // link-local fe80::/10
  if (h0 === 0x2001 && hex[1] === 0x0db8) return true; // documentation 2001:db8::/32
  return false;
}

function hostIsBlocked(hostRaw) {
  const h = hostRaw.toLowerCase();
  const v4 = parseIPv4(h);
  if (v4) return ipv4IsBlocked(v4);
  const v6 = parseIPv6(h);
  if (v6) return ipv6IsBlocked(v6);
  if (h === 'localhost' || h.endsWith('.localhost')) return true;
  if (h === 'local' || h.endsWith('.local')) return true;
  if (h.indexOf('.') === -1) return true; // bare local name
  return false;
}

function extractHost(authority) {
  if (authority.charAt(0) === '[') {
    const close = authority.indexOf(']');
    if (close === -1) return null;
    const h6 = authority.slice(1, close);
    const after = authority.slice(close + 1);
    if (after !== '') {
      if (after.charAt(0) !== ':') return null;
      if (!/^\d{0,5}$/.test(after.slice(1))) return null;
    }
    return h6.toLowerCase();
  }
  let host = authority;
  const colon = authority.lastIndexOf(':');
  if (colon !== -1 && /^\d+$/.test(authority.slice(colon + 1))) {
    host = authority.slice(0, colon);
  }
  return host.toLowerCase();
}

function hasControlOrBackslash(v) {
  if (v.indexOf('\\') !== -1) return true;
  for (let i = 0; i < v.length; i += 1) {
    const c = v.charCodeAt(i);
    if (c <= 0x1f || c === 0x7f || (c >= 0x80 && c <= 0x9f)) return true;
  }
  return false;
}

// Returns the normalized accepted address, or null when rejected.
function safeAddress(raw) {
  if (typeof raw !== 'string') return null;
  const v = decodeEntities(raw).trim();
  if (v === '' || hasControlOrBackslash(v)) return null;

  const schemeMatch = /^([a-zA-Z][a-zA-Z0-9+.-]*):/.exec(v);
  if (schemeMatch) {
    const scheme = schemeMatch[1].toLowerCase();
    if (scheme !== 'https') return null; // only public HTTPS
    let rest = v.slice(schemeMatch[0].length);
    if (rest.indexOf('//') !== 0) return null;
    rest = rest.slice(2);
    const cut = rest.search(/[/?#]/);
    const authority = cut === -1 ? rest : rest.slice(0, cut);
    const tail = cut === -1 ? '' : rest.slice(cut);
    if (authority === '' || authority.indexOf('@') !== -1) return null; // userinfo marker
    const host = extractHost(authority);
    if (host === null || hostIsBlocked(host)) return null;
    const pathPart = tail.split(/[?#]/)[0];
    if (!safeSitePath(pathPart.charAt(0) === '/' ? pathPart : '/' + pathPart)) return null;
    return v;
  }

  if (v.charAt(0) === '/') {
    if (v.indexOf('//') === 0) return null; // protocol-relative
    const pathPart = v.split(/[?#]/)[0];
    if (!safeSitePath(pathPart)) return null;
    return v;
  }
  return null;
}

// Validated single-slash in-site start path; returns normalized value or null.
function sitePathValue(raw) {
  if (typeof raw !== 'string') return null;
  const v = decodeEntities(raw).trim();
  if (v.charAt(0) !== '/' || v.indexOf('//') === 0) return null;
  if (hasControlOrBackslash(v)) return null;
  if (!safeSitePath(v.split(/[?#]/)[0])) return null;
  return v;
}

/* ------------------------------------------------------------------ */
/* canonical path for cycle nodes                                      */
/* ------------------------------------------------------------------ */

const UNRESERVED = new Set(
  'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~'.split(''),
);

function canonicalSegment(seg) {
  return seg.replace(/%[0-9a-fA-F]{2}/g, (m) => {
    const code = parseInt(m.slice(1), 16);
    const ch = String.fromCodePoint(code);
    if (UNRESERVED.has(ch)) return ch;
    return '%' + m.slice(1).toUpperCase();
  });
}

function canonicalPath(pathWithQuery) {
  const path = String(pathWithQuery).split(/[?#]/)[0];
  const stack = [];
  for (const rawSeg of path.split('/')) {
    const seg = canonicalSegment(rawSeg);
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      stack.pop();
      continue;
    }
    stack.push(seg);
  }
  return stack.length === 0 ? '/' : '/' + stack.join('/');
}

/* ------------------------------------------------------------------ */
/* reserved-key scrubbing                                              */
/* ------------------------------------------------------------------ */

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

function scrubTree(value, blocked) {
  if (Array.isArray(value)) return value.map((item) => scrubTree(item, blocked));
  if (value !== null && typeof value === 'object') {
    const out = {};
    for (const key of Object.keys(value)) {
      // recurse first so reserved keys nested inside a deleted field are counted too
      const child = scrubTree(value[key], blocked);
      if (RESERVED_KEYS.has(key)) {
        blocked.keys += 1;
        continue;
      }
      out[key] = child;
    }
    return out;
  }
  return value;
}

/* ------------------------------------------------------------------ */
/* HTML fragment sanitizer                                             */
/* ------------------------------------------------------------------ */

const DROP_TAGS = new Set([
  'script', 'style', 'iframe', 'xmp', 'noscript', 'textarea', 'title',
  'noembed', 'noframes', 'object', 'svg', 'math', 'template', 'form',
  'video', 'audio',
]);

const KEEP_TAGS = new Set([
  'a', 'p', 'br', 'hr', 'img',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'blockquote', 'pre', 'code', 'kbd', 'samp', 'var', 'tt', 'wbr',
  'b', 'strong', 'i', 'em', 'u', 's', 'del', 'ins', 'mark', 'small',
  'sub', 'sup', 'big', 'q', 'cite', 'abbr', 'time', 'address', 'span', 'div',
  'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption',
  'colgroup', 'col',
  'figure', 'figcaption', 'details', 'summary',
  'section', 'article', 'header', 'footer', 'nav', 'main', 'aside',
]);

const VOID_TAGS = new Set(['br', 'hr', 'img', 'wbr', 'col']);

const KEEP_ATTRS = new Set([
  'title', 'lang', 'dir', 'class', 'id', 'aria-label',
  'href', 'src', 'alt', 'width', 'height',
  'colspan', 'rowspan', 'scope', 'start', 'open',
]);

const URL_ATTRS = new Set(['href', 'src']);

const ATTR_SOURCE = '([A-Za-z_:][A-Za-z0-9_:.-]*)(?:[ \\t\\n\\r\\f]*=[ \\t\\n\\r\\f]*(?:"([^"]*)"|\'([^\']*)\'|([^\\s"\'=<>`]+)))?';

function parseTagAt(s, i) {
  let j = i + 1;
  const nameStart = j;
  while (j < s.length && /[A-Za-z0-9-]/.test(s.charAt(j))) j += 1;
  const name = s.slice(nameStart, j).toLowerCase();
  if (name === '') return null;

  let k = j;
  let quote = null;
  let tagEnd = -1;
  while (k < s.length) {
    const ch = s.charAt(k);
    if (quote !== null) {
      if (ch === quote) quote = null;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === '>') {
      tagEnd = k;
      break;
    }
    k += 1;
  }
  if (tagEnd === -1) return null;

  const body = s.slice(j, tagEnd);
  const attrs = [];
  const attrRe = new RegExp(ATTR_SOURCE, 'g');
  let am;
  while ((am = attrRe.exec(body)) !== null) {
    let value = null;
    let hadValue = false;
    if (am[2] !== undefined) { value = am[2]; hadValue = true; }
    else if (am[3] !== undefined) { value = am[3]; hadValue = true; }
    else if (am[4] !== undefined) { value = am[4]; hadValue = true; }
    attrs.push({ name: am[1].toLowerCase(), value, hadValue });
  }
  return { name, attrs, end: tagEnd + 1 };
}

function parseCloseAt(s, i) {
  let j = i + 2;
  while (j < s.length && /\s/.test(s.charAt(j))) j += 1;
  const nameStart = j;
  while (j < s.length && /[A-Za-z0-9-]/.test(s.charAt(j))) j += 1;
  const name = s.slice(nameStart, j).toLowerCase();
  if (name === '') return null;
  while (j < s.length && /\s/.test(s.charAt(j))) j += 1;
  if (s.charAt(j) !== '>') return null;
  return { name, end: j + 1 };
}

function findCommentEnd(s, from) {
  const a = s.indexOf('-->', from);
  const b = s.indexOf('--!>', from);
  const candidates = [];
  if (a !== -1) candidates.push([a, 3]);
  if (b !== -1) candidates.push([b, 4]);
  if (candidates.length === 0) return -1;
  candidates.sort((x, y) => x[0] - y[0]);
  return candidates[0][0] + candidates[0][1];
}

function findMarkupClose(s, i) {
  let quote = null;
  for (let k = i; k < s.length; k += 1) {
    const ch = s.charAt(k);
    if (quote !== null) {
      if (ch === quote) quote = null;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === '>') {
      return k + 1;
    }
  }
  return s.length;
}

function skipDroppedElement(s, pos, name) {
  const rawText = name === 'script' || name === 'style' || name === 'xmp';
  let depth = 1;
  let i = pos;
  while (i < s.length) {
    const lt = s.indexOf('<', i);
    if (lt === -1) return s.length;
    if (s.startsWith('</', lt)) {
      const ct = parseCloseAt(s, lt);
      if (ct && ct.name === name) {
        depth -= 1;
        if (depth === 0) return ct.end;
      }
      i = ct ? ct.end : lt + 1;
    } else if (!rawText) {
      const ot = parseTagAt(s, lt);
      if (ot && ot.name === name) {
        depth += 1;
        i = ot.end;
      } else {
        i = ot ? ot.end : lt + 1;
      }
    } else {
      i = lt + 1;
    }
  }
  return s.length;
}

function escapeAttrValue(value) {
  return value
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function serializeAttributes(attrs, blocked) {
  const parts = [];
  const seen = new Set();
  for (const attr of attrs) {
    const name = attr.name;
    if (!KEEP_ATTRS.has(name) || seen.has(name)) continue;
    seen.add(name);
    if (URL_ATTRS.has(name)) {
      const safe = safeAddress(attr.hadValue ? attr.value : '');
      if (safe === null) {
        blocked.urls += 1;
        continue;
      }
      parts.push(name + '="' + escapeAttrValue(safe) + '"');
    } else if (!attr.hadValue) {
      parts.push(name);
    } else {
      parts.push(name + '="' + escapeAttrValue(decodeEntities(attr.value)) + '"');
    }
  }
  return parts.join(' ');
}

function sanitizeHtml(html, blocked) {
  const s = typeof html === 'string' ? html : String(html == null ? '' : html);
  const counters = blocked || { urls: 0, keys: 0 };
  const out = [];
  const stack = [];
  let i = 0;
  while (i < s.length) {
    const lt = s.indexOf('<', i);
    if (lt === -1) {
      out.push(s.slice(i));
      break;
    }
    if (lt > i) out.push(s.slice(i, lt)); // raw text: entities stay as authored
    i = lt;

    if (s.startsWith('<!--', i)) {
      const end = findCommentEnd(s, i + 4);
      i = end === -1 ? s.length : end; // unterminated comment swallowed to EOF
      continue;
    }
    if (s.charAt(i + 1) === '!') {
      i = findMarkupClose(s, i); // declarations / bogus comments
      continue;
    }
    if (s.charAt(i + 1) === '?') {
      const piEnd = s.indexOf('?>', i);
      if (piEnd !== -1) i = piEnd + 2;
      else {
        const gt = s.indexOf('>', i);
        i = gt === -1 ? s.length : gt + 1;
      }
      continue;
    }
    if (s.charAt(i + 1) === '/') {
      const ct = parseCloseAt(s, i);
      if (!ct) {
        out.push('<');
        i += 1;
        continue;
      }
      if (KEEP_TAGS.has(ct.name)) {
        const idx = stack.lastIndexOf(ct.name);
        if (idx !== -1) {
          out.push('</' + ct.name + '>');
          stack.length = idx;
        }
        // orphan closing tag is discarded
      }
      i = ct.end;
      continue;
    }

    const ot = parseTagAt(s, i);
    if (!ot) {
      out.push('<');
      i += 1;
      continue;
    }
    if (DROP_TAGS.has(ot.name)) {
      i = skipDroppedElement(s, ot.end, ot.name); // tag plus child content
      continue;
    }
    if (!KEEP_TAGS.has(ot.name)) {
      i = ot.end; // unknown tag: strip the tag itself, keep inner content
      continue;
    }

    const attrText = serializeAttributes(ot.attrs, counters);
    out.push('<' + ot.name + (attrText ? ' ' + attrText : '') + '>');
    if (!VOID_TAGS.has(ot.name)) stack.push(ot.name);
    i = ot.end;
  }
  return out.join('');
}

/* ------------------------------------------------------------------ */
/* snippet templates                                                  */
/* ------------------------------------------------------------------ */

const LANGUAGE_RE = /^[A-Za-z][A-Za-z0-9+.-]{0,23}$/;

function escapeCodeTemplate(template) {
  return String(template)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function processCards(cards, blocked) {
  for (const card of cards) {
    if (!card || typeof card !== 'object') continue;
    if (typeof card.summary === 'string') card.summary = sanitizeHtml(card.summary, blocked);
    if (typeof card.body === 'string') card.body = sanitizeHtml(card.body, blocked);
    if (Object.prototype.hasOwnProperty.call(card, 'href') && safeAddress(card.href) === null) {
      delete card.href;
      blocked.urls += 1;
    }
    if (Array.isArray(card.cards)) processCards(card.cards, blocked);
  }
}

/* ------------------------------------------------------------------ */
/* elementary cycle enumeration (min-node rotation built in)           */
/* ------------------------------------------------------------------ */

function enumerateCycles(adjacency) {
  const nodes = [...adjacency.keys()].sort(lexCompare);
  const cycles = [];
  const seen = new Set();

  for (const start of nodes) {
    const path = [start];
    const onPath = new Set([start]);

    const dfs = (node) => {
      const outs = adjacency.get(node);
      if (!outs) return;
      for (const next of outs) {
        if (typeof next !== 'string') continue;
        if (next === start) {
          const cycle = path.concat(start); // repeat first node to close
          const key = JSON.stringify(cycle);
          if (!seen.has(key)) {
            seen.add(key);
            cycles.push(cycle);
          }
        } else if (!onPath.has(next) && lexCompare(next, start) >= 0) {
          // only visit nodes not smaller than the cycle's minimum (start)
          onPath.add(next);
          path.push(next);
          dfs(next);
          path.pop();
          onPath.delete(next);
        }
      }
    };

    dfs(start);
  }

  cycles.sort(compareStringArrays);
  return cycles;
}

/* ------------------------------------------------------------------ */
/* clean(config)                                                       */
/* ------------------------------------------------------------------ */

export function clean(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    throw new Error('expected an object');
  }

  const blocked = { urls: 0, keys: 0 };
  const config = scrubTree(input, blocked);

  const redirectGraph = new Map(); // canonical start -> canonical in-site target

  const locales = config.locales;
  if (locales && typeof locales === 'object' && !Array.isArray(locales)) {
    for (const locale of Object.values(locales)) {
      if (!locale || typeof locale !== 'object' || Array.isArray(locale)) continue;

      const articles = Array.isArray(locale.articles) ? locale.articles : [];
      for (const article of articles) {
        if (!article || typeof article !== 'object') continue;

        if (typeof article.body === 'string') {
          article.body = sanitizeHtml(article.body, blocked);
        }

        if (Array.isArray(article.references)) {
          for (const reference of article.references) {
            if (reference && typeof reference === 'object'
              && Object.prototype.hasOwnProperty.call(reference, 'href')
              && safeAddress(reference.href) === null) {
              delete reference.href;
              blocked.urls += 1;
            }
          }
        }

        if (Array.isArray(article.cards)) processCards(article.cards, blocked);

        if (Array.isArray(article.snippets)) {
          for (const snippet of article.snippets) {
            if (!snippet || typeof snippet !== 'object') continue;
            if (typeof snippet.language === 'string' && !LANGUAGE_RE.test(snippet.language)) {
              delete snippet.language; // unknown language field removed, template kept
            }
            if (typeof snippet.template === 'string') {
              snippet.template = escapeCodeTemplate(snippet.template);
            }
          }
        }
      }

      const redirects = locale.redirects;
      if (redirects && typeof redirects === 'object' && !Array.isArray(redirects)) {
        for (const [from, to] of Object.entries(redirects)) {
          const fromValue = sitePathValue(from);
          const toValue = safeAddress(to);
          if (fromValue === null || toValue === null) {
            delete redirects[from]; // bad redirect removed wholesale
            blocked.urls += 1; // each deleted redirect counts once
            continue;
          }
          const targetPath = toValue.charAt(0) === '/' ? toValue.split(/[?#]/)[0] : null;
          if (targetPath !== null) {
            // external HTTPS targets are leaves; only in-site edges join the graph
            redirectGraph.set(canonicalPath(fromValue), canonicalPath(targetPath));
          }
        }
      }
    }
  }

  const adjacency = new Map();
  for (const [from, to] of redirectGraph) adjacency.set(from, [to]);
  const redirect_cycles = enumerateCycles(adjacency);

  return { ok: true, config, blocked, redirect_cycles };
}

/* ------------------------------------------------------------------ */
/* audit(directory): recursive file walk                               */
/* ------------------------------------------------------------------ */

function walkFiles(rootDir) {
  const result = [];
  const walk = (dir, relPrefix) => {
    let entries;
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const rel = relPrefix === '' ? entry.name : relPrefix + '/' + entry.name;
      if (entry.isDirectory()) {
        walk(join(dir, entry.name), rel);
      } else if (entry.isFile()) {
        result.push(rel); // symlinks are not followed
      }
    }
  };
  walk(rootDir, '');
  result.sort(lexCompare);
  return result;
}

/* ------------------------------------------------------------------ */
/* audit(directory): credentials + source maps                         */
/* ------------------------------------------------------------------ */

const CREDENTIAL_RE = /(?<![A-Za-z0-9_])HELP_DEMO_(?:TOKEN|KEY)_([a-z0-9]{12,48})(?![a-z0-9])/g;
const JS_EXT_RE = /\.(?:js|mjs|cjs)$/i;
const SOURCEMAP_DIRECTIVE_RE = /\/\/[#@]\s*sourceMappingURL\s*=\s*([^\s\r\n*]+)/g;
const VLQ_B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function vlqDecodeAll(text) {
  const values = [];
  let pos = 0;
  while (pos < text.length) {
    let result = 0;
    let shift = 0;
    let digit;
    do {
      const ch = text.charAt(pos);
      pos += 1;
      digit = VLQ_B64.indexOf(ch);
      if (digit === -1) throw new Error('invalid VLQ');
      result |= (digit & 31) << shift;
      shift += 5;
    } while (digit & 32);
    const magnitude = result >> 1;
    values.push((result & 1) !== 0 ? -magnitude : magnitude);
  }
  return values;
}

function decodeMappings(mappings) {
  const lines = [];
  let genCol = 0;
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  for (const line of String(mappings).split(';')) {
    genCol = 0; // generated column deltas restart per generated line
    const segments = [];
    if (line.length > 0) {
      for (const seg of line.split(',')) {
        if (seg === '') continue;
        const v = vlqDecodeAll(seg);
        genCol += v[0];
        const record = { genCol, hasSource: false };
        if (v.length >= 4) {
          srcIdx += v[1];
          srcLine += v[2];
          srcCol += v[3];
          record.hasSource = true;
          record.srcIdx = srcIdx;
          record.srcLine = srcLine;
          record.srcCol = srcCol;
        }
        segments.push(record);
      }
    }
    lines.push(segments);
  }
  return lines;
}

function loadSourceMap(content, jsRel, directory) {
  let directive = null;
  let m;
  SOURCEMAP_DIRECTIVE_RE.lastIndex = 0;
  while ((m = SOURCEMAP_DIRECTIVE_RE.exec(content)) !== null) {
    directive = m[1]; // last directive wins
  }
  if (directive === null) return null;

  const url = directive.trim();
  let mapText;
  let baseRel;

  if (url.indexOf('data:') === 0) {
    const comma = url.indexOf(',');
    if (comma === -1) return null;
    const meta = url.slice(5, comma);
    const payload = url.slice(comma + 1);
    if (/;base64(?:;|$)/i.test(meta) || /base64/i.test(meta)) {
      mapText = Buffer.from(payload, 'base64').toString('utf8');
    } else {
      try {
        mapText = decodeURIComponent(payload);
      } catch {
        mapText = payload;
      }
    }
    baseRel = posixDir(jsRel); // inline map is based on the generated file
  } else {
    let u = url;
    const cut = u.search(/[?#]/); // query/fragment on the map URL are ignored
    if (cut !== -1) u = u.slice(0, cut);
    u = u.replace(/\\/g, '/');
    let mapRel;
    if (u.charAt(0) === '/') {
      mapRel = posixNormalize(u.slice(1)); // web-root absolute maps to package root
    } else {
      mapRel = posixJoin(posixDir(jsRel), u); // relative to the JS file's directory
    }
    try {
      mapText = readFileSync(join(directory, mapRel), 'utf8');
    } catch {
      return null;
    }
    baseRel = posixDir(mapRel); // source paths are based on the map file path
  }

  let map;
  try {
    map = JSON.parse(mapText);
  } catch {
    return null;
  }
  if (!map || typeof map !== 'object') return null;

  let mappings = null;
  try {
    mappings = decodeMappings(map.mappings || '');
  } catch {
    mappings = null;
  }
  return { map, mappings, baseRel };
}

function isAbsoluteSourcePath(src) {
  if (src.charAt(0) === '/' || src.charAt(0) === '\\') return true;
  if (/^[A-Za-z]:[\\/]/.test(src)) return true;
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(src)) return true; // URI scheme such as webpack://
  return false;
}

function resolveSourcePath(info, segment) {
  const sources = Array.isArray(info.map.sources) ? info.map.sources : [];
  const src = sources[segment.srcIdx];
  if (typeof src !== 'string') return null;
  if (isAbsoluteSourcePath(src)) return src; // absolute source paths stay absolute
  const sourceRoot = typeof info.map.sourceRoot === 'string' ? info.map.sourceRoot : '';
  return posixJoin(info.baseRel, sourceRoot, src);
}

function scanCredentials(directory, files) {
  const reports = [];
  for (const rel of files) {
    if (!JS_EXT_RE.test(rel)) continue;
    let content;
    try {
      content = readFileSync(join(directory, rel), 'utf8');
    } catch {
      continue;
    }
    const mapInfo = loadSourceMap(content, rel, directory);
    const lines = content.split(/\r\n|\n|\r/);

    for (let lineIndex = 0; lineIndex < lines.length; lineIndex += 1) {
      const line = lines[lineIndex];
      const re = new RegExp(CREDENTIAL_RE.source, 'g');
      let match;
      while ((match = re.exec(line)) !== null) {
        const column0 = match.index; // UTF-16 code unit offset
        let source = null;
        let sourceLine = null;
        let sourceColumn = null;

        if (mapInfo && mapInfo.mappings) {
          const segments = mapInfo.mappings[lineIndex];
          if (segments) {
            let chosen = null;
            for (const seg of segments) {
              if (seg.genCol <= column0) chosen = seg; // last segment not after the position
            }
            if (chosen && chosen.hasSource) {
              source = resolveSourcePath(mapInfo, chosen);
              sourceLine = chosen.srcLine + 1; // all output coordinates are 1-based
              sourceColumn = chosen.srcCol + 1;
            }
          }
        }

        reports.push({
          file: rel,
          line: lineIndex + 1,
          column: column0 + 1,
          source,
          source_line: sourceLine,
          source_column: sourceColumn,
        });
      }
    }
  }
  return reports;
}

/* ------------------------------------------------------------------ */
/* audit(directory)                                                    */
/* ------------------------------------------------------------------ */

export function audit(directory) {
  const manifest = JSON.parse(readFileSync(join(directory, 'help-release.json'), 'utf8'));
  if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest)) {
    throw new Error('invalid help-release.json');
  }

  const missing = [];
  const missingSeen = new Set();
  const addMissing = (kind, owner, path) => {
    if (typeof path !== 'string' || path === '') return;
    const key = kind + '\u0000' + owner + '\u0000' + path;
    if (missingSeen.has(key)) return;
    missingSeen.add(key);
    missing.push({ kind, owner: owner || '', path });
  };
  const existsRel = (p) => {
    try {
      return existsSync(join(directory, p));
    } catch {
      return false;
    }
  };

  const used = new Set();

  const entrances = manifest.entrances && typeof manifest.entrances === 'object' ? manifest.entrances : {};
  for (const [owner, path] of Object.entries(entrances)) {
    used.add(path);
    if (!existsRel(path)) addMissing('entrance', owner, path);
  }

  for (const field of ['search', 'locales']) {
    const shardMap = manifest[field] && typeof manifest[field] === 'object' ? manifest[field] : {};
    for (const [owner, paths] of Object.entries(shardMap)) {
      if (!Array.isArray(paths)) continue;
      for (const path of paths) {
        used.add(path);
        if (!existsRel(path)) addMissing(field, owner, path);
      }
    }
  }

  if (Array.isArray(manifest.assets)) {
    for (const path of manifest.assets) {
      used.add(path);
      if (!existsRel(path)) addMissing('asset', '', path);
    }
  }

  const modules = manifest.modules && typeof manifest.modules === 'object' ? manifest.modules : {};
  const moduleAdj = new Map();
  for (const [modulePath, dependencies] of Object.entries(modules)) {
    used.add(modulePath);
    if (!existsRel(modulePath)) addMissing('module', '', modulePath);

    const depList = Array.isArray(dependencies)
      ? dependencies.filter((d) => typeof d === 'string')
      : [];
    moduleAdj.set(modulePath, [...new Set(depList)]);
    for (const dep of depList) {
      used.add(dep);
      if (!existsRel(dep)) addMissing('dependency', modulePath, dep);
    }
  }

  const allFiles = walkFiles(directory);
  const orphans = allFiles
    .filter((p) => p !== 'help-release.json' && !p.endsWith('.map') && !used.has(p))
    .sort(lexCompare);

  /* integrity */
  const integrity = [];
  const integritySeen = new Set();
  const addIntegrity = (path, status) => {
    if (integritySeen.has(path)) return;
    integritySeen.add(path);
    integrity.push({ path, status });
  };

  const entrancePaths = new Set(
    Object.values(entrances).filter((p) => typeof p === 'string'),
  );
  const integrityMap = manifest.integrity && typeof manifest.integrity === 'object' ? manifest.integrity : {};
  const STRONG_DIGEST_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/;
  const HASH_LENGTH = { sha256: 32, sha384: 48, sha512: 64 };

  for (const [path, tokenField] of Object.entries(integrityMap)) {
    const tokens = String(tokenField == null ? '' : tokenField).split(/\s+/).filter(Boolean);
    const strong = [];
    for (const token of tokens) {
      const mm = STRONG_DIGEST_RE.exec(token);
      if (!mm) continue;
      const algo = mm[1];
      const payload = mm[2];
      try {
        const buf = Buffer.from(payload, 'base64');
        if (buf.length === HASH_LENGTH[algo] && buf.toString('base64') === payload) {
          strong.push({ algo, payload });
        }
      } catch {
        // malformed digest token: ignore as strong candidate
      }
    }

    if (!existsRel(path)) {
      addIntegrity(path, 'missing');
      continue;
    }
    if (strong.length === 0) {
      addIntegrity(path, entrancePaths.has(path) ? 'required' : 'invalid');
      continue;
    }

    let data;
    try {
      data = readFileSync(join(directory, path));
    } catch {
      addIntegrity(path, 'missing');
      continue;
    }
    let mismatch = false;
    for (const digest of strong) {
      const actual = createHash(digest.algo).update(data).digest('base64');
      if (actual !== digest.payload) {
        mismatch = true;
        break;
      }
    }
    if (mismatch) addIntegrity(path, 'mismatch'); // one report per path
  }

  for (const entrancePath of entrancePaths) {
    if (!Object.prototype.hasOwnProperty.call(integrityMap, entrancePath) && existsRel(entrancePath)) {
      addIntegrity(entrancePath, 'required');
    }
  }
  integrity.sort((a, b) => lexCompare(a.path, b.path));

  const module_cycles = enumerateCycles(moduleAdj);
  const credentials = scanCredentials(directory, allFiles);
  credentials.sort((a, b) => lexCompare(a.file, b.file) || a.line - b.line || a.column - b.column);

  missing.sort(
    (a, b) => lexCompare(a.kind, b.kind)
      || lexCompare(a.owner, b.owner)
      || lexCompare(a.path, b.path),
  );

  return { ok: true, missing, orphans, integrity, module_cycles, credentials };
}

/* ------------------------------------------------------------------ */
/* CLI                                                                 */
/* ------------------------------------------------------------------ */

const invokedAsMain = process.argv[1]
  && import.meta.url === pathToFileURL(process.argv[1]).href;

if (invokedAsMain) {
  try {
    const [command, target] = process.argv.slice(2);
    if (!target || (command !== 'clean' && command !== 'audit')) {
      throw new Error('usage: helpshield.mjs clean CONFIG | audit DIRECTORY');
    }
    const result = command === 'clean'
      ? clean(JSON.parse(readFileSync(target, 'utf8')))
      : audit(target);
    process.stdout.write(JSON.stringify(result) + '\n');
  } catch (error) {
    process.stdout.write(JSON.stringify({
      ok: false,
      error: error && typeof error.message === 'string' ? error.message : String(error),
    }) + '\n');
    process.exitCode = 1;
  }
}
