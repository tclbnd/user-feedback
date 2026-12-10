import { createHash, timingSafeEqual } from 'node:crypto';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve, dirname, relative, posix } from 'node:path';
import { pathToFileURL } from 'node:url';

const TIER_WHITELIST = new Set(['GENERAL', 'RARE_BOOK', 'PERIODICAL', 'MEDIA', 'INTERLIBRARY']);
const COPY_WHITELIST = new Set(['onsite-only', 'home-14d', 'digital-drm']);
const PROTO_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

const STRONG_SRI = new Map([
  ['sha256', 32],
  ['sha384', 48],
  ['sha512', 64],
]);

function isPlainObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v);
}

function compareStringArrays(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return a.length - b.length;
}

/**
 * Enumerate every directed simple cycle of a graph whose adjacency is given by
 * `edges(node) -> iterable of target node ids`. Each cycle is emitted once,
 * rotated so the lexicographically smallest node is first and closed with the
 * same node at the end: [min, ..., min].
 */
function enumerateSimpleCycles(nodes, edges) {
  const nodeSet = new Set(nodes);
  const adj = new Map();
  for (const n of nodeSet) {
    const targets = new Set();
    for (const t of edges(n) || []) {
      if (t != null) targets.add(String(t));
    }
    adj.set(String(n), [...targets].sort());
  }
  const sortedNodes = [...adj.keys()].sort();
  const cycles = [];
  for (const start of sortedNodes) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (cur) => {
      for (const next of adj.get(cur) || []) {
        if (next < start) continue; // every cycle is reported at its minimum node
        if (next === start && path.length >= 1) {
          cycles.push([...path, start]);
        } else if (!onPath.has(next) && adj.has(next)) {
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
  // Canonical rotation guard (DFS already starts at the global minimum), dedupe
  // identical closed cycles and sort lexicographically.
  const seen = new Set();
  const out = [];
  for (const c of cycles) {
    const open = c.slice(0, -1);
    let minIdx = 0;
    for (let i = 1; i < open.length; i++) if (open[i] < open[minIdx]) minIdx = i;
    const rot = [...open.slice(minIdx), ...open.slice(0, minIdx), open[minIdx]];
    const key = rot.join('\u0000');
    if (!seen.has(key)) {
      seen.add(key);
      out.push(rot);
    }
  }
  out.sort(compareStringArrays);
  return out;
}


/* ------------------------------------------------------------------ */
/* HTML entity decoding (multi-round to fixed point)                   */
/* ------------------------------------------------------------------ */

const NAMED_ENTITIES = new Map(Object.entries({
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  ldquo: '“', rdquo: '”', lsquo: '‘', rsquo: '’', laquo: '«', raquo: '»',
  times: '×', divide: '÷', deg: '°', plusmn: '±', micro: 'µ', para: '¶',
  sect: '§', bull: '•', dagger: '†', Dagger: '‡', permil: '‰', prime: '′',
  Prime: '″', euro: '€', pound: '£', yen: '¥', cent: '¢', franc: '₣',
  colon: ':', sol: '/', bsol: '\\', equals: '=', quest: '?', excl: '!',
  lpar: '(', rpar: ')', lcub: '{', rcub: '}', lbrack: '[', rbrack: ']',
  commat: '@', num: '#', dollar: '$', percent: '%', tab: '\t',
  newline: '\n', NewLine: '\n', thinsp: ' ', ensp: ' ', emsp: ' ',
  zwj: '‍', zwnj: '‌', lrm: '‎', rlm: '‏', shy: '­',
  auml: 'ä', Auml: 'Ä', ouml: 'ö', Ouml: 'Ö', uuml: 'ü', Uuml: 'Ü',
  agrave: 'à', Agrave: 'À', aacute: 'á', Aacute: 'Á', acirc: 'â', Acirc: 'Â',
  atilde: 'ã', Atilde: 'Ã', aring: 'å', Aring: 'Å', aelig: 'æ', AElig: 'Æ',
  egrave: 'è', Egrave: 'È', eacute: 'é', Eacute: 'É', ecirc: 'ê', Ecirc: 'Ê',
  euml: 'ë', Euml: 'Ë', igrave: 'ì', Igrave: 'Ì', iacute: 'í', Iacute: 'Í',
  icirc: 'î', Icirc: 'Î', iuml: 'ï', Iuml: 'Ï', ntilde: 'ñ', Ntilde: 'Ñ',
  ograve: 'ò', Ograve: 'Ò', oacute: 'ó', Oacute: 'Ó', ocirc: 'ô', Ocirc: 'Ô',
  otilde: 'õ', Otilde: 'Õ', oslash: 'ø', Oslash: 'Ø', ugrave: 'ù', Ugrave: 'Ù',
  uacute: 'ú', Uacute: 'Ú', ucirc: 'û', Ucirc: 'Û', uuml2: 'ü',
  yacute: 'ý', Yacute: 'Ý', yuml: 'ÿ', Yuml: 'Ÿ', ccedil: 'ç', Ccedil: 'Ç',
  szlig: 'ß', thorn: 'þ', THORN: 'Þ',
}));

function decodeHtmlEntitiesOnce(s) {
  return s.replace(/&(#x[0-9a-fA-F]{1,6}|#\d{1,7}|[A-Za-z][A-Za-z0-9]{1,31});/g, (m, body) => {
    if (body[0] === '#') {
      const hex = body[1] === 'x' || body[1] === 'X';
      const code = parseInt(hex ? body.slice(2) : body.slice(1), hex ? 16 : 10);
      if (Number.isFinite(code) && code >= 0 && code <= 0x10FFFF &&
          !(code >= 0xD800 && code <= 0xDFFF)) {
        try { return String.fromCodePoint(code); } catch { return m; }
      }
      return m;
    }
    const named = NAMED_ENTITIES.get(body) ?? NAMED_ENTITIES.get(body.toLowerCase());
    return named === undefined ? m : named;
  });
}

function decodeHtmlEntitiesDeep(s) {
  let cur = String(s);
  for (let i = 0; i < 12; i++) {
    const next = decodeHtmlEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

/* ------------------------------------------------------------------ */
/* Endpoint / host validation                                           */
/* ------------------------------------------------------------------ */

const INVISIBLE_RE = /[\u200B-\u200F\u2028-\u202E\u2060-\u2064\uFEFF\uFFF9-\uFFFB]/;
const CONTROL_RE = /[\x00-\x1F\x7F]/;

function hasInvisibleOrControl(s) {
  return CONTROL_RE.test(s) || INVISIBLE_RE.test(s);
}

function safePercentDecode(s) {
  try {
    return decodeURIComponent(s);
  } catch {
    return s.replace(/%([0-9A-Fa-f]{2})/g, (_m, h) => String.fromCharCode(parseInt(h, 16)));
  }
}

function decodePercentDeep(s) {
  let cur = s;
  for (let i = 0; i < 8; i++) {
    const next = safePercentDecode(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function pathHasTraversal(pathPart) {
  const rawSegments = pathPart.split('/');
  for (const seg of rawSegments) {
    if (seg === '.' || seg === '..') return true;
    const dec = decodePercentDeep(seg);
    for (const part of dec.split(/[\\/]/)) {
      if (part === '.' || part === '..') return true;
    }
  }
  return false;
}

const NUMERIC_LABEL_RE = /^(?:0[xX][0-9a-fA-F]+|0[oO][0-7]+|0[0-7]+|\d+)$/;

function parseNumericLabel(lab) {
  if (/^0[xX][0-9a-fA-F]+$/.test(lab)) return BigInt('0x' + lab.slice(2));
  if (/^0[oO][0-7]+$/.test(lab)) return BigInt('0o' + lab.slice(2));
  if (/^0[0-7]+$/.test(lab)) return BigInt('0o' + lab.slice(1));
  if (/^\d+$/.test(lab)) return BigInt(lab);
  return null;
}

/** Canonicalize an inet_aton-style numeric IPv4 host to a uint32, or null if
 *  the host is not an all-numeric deformation / is malformed. */
function canonicalNumericV4(host) {
  let h = host;
  if (h.endsWith('.')) h = h.slice(0, -1);
  const labels = h.split('.');
  if (labels.length === 0 || labels.length > 4) return { malformed: true };
  const nums = [];
  for (const lab of labels) {
    if (!NUMERIC_LABEL_RE.test(lab)) return null; // ordinary domain
    const n = parseNumericLabel(lab);
    if (n === null) return { malformed: true };
    nums.push(n);
  }
  let addr;
  if (nums.length === 4) {
    if (nums.some((n) => n > 0xFFn)) return { malformed: true };
    addr = (nums[0] << 24n) | (nums[1] << 16n) | (nums[2] << 8n) | nums[3];
  } else if (nums.length === 3) {
    if (nums[0] > 0xFFn || nums[1] > 0xFFn || nums[2] > 0xFFFFn) return { malformed: true };
    addr = (nums[0] << 24n) | (nums[1] << 16n) | nums[2];
  } else if (nums.length === 2) {
    if (nums[0] > 0xFFn || nums[1] > 0xFFFFFFn) return { malformed: true };
    addr = (nums[0] << 24n) | nums[1];
  } else {
    if (nums[0] > 0xFFFFFFFFn) return { malformed: true };
    addr = nums[0];
  }
  return { value: Number(addr) >>> 0 };
}

function isPublicV4(addr) {
  const a = (addr >>> 24) & 255;
  const b = (addr >>> 16) & 255;
  const c = (addr >>> 8) & 255;
  if (a === 0) return false;                 // 0.0.0.0/8 "this network"
  if (a === 10) return false;               // RFC1918
  if (a === 100 && b >= 64 && b <= 127) return false; // CGNAT 100.64.0.0/10
  if (a === 127) return false;               // loopback
  if (a === 169 && b === 254) return false;  // link-local
  if (a === 172 && b >= 16 && b <= 31) return false; // RFC1918
  if (a === 192 && b === 168) return false;  // RFC1918
  if (a === 192 && b === 0 && c === 0) return false;  // 192.0.0.0/24
  if (a === 192 && b === 2 && c === 0) return false;  // TEST-NET-1
  if (a === 198 && b === 51 && c === 100) return false; // TEST-NET-2
  if (a === 203 && b === 0 && c === 113) return false; // TEST-NET-3
  if (a === 198 && (b === 18 || b === 19)) return false; // benchmarking
  if (a === 192 && b === 88 && c === 99) return false; // 6to4 relay anycast
  if (a >= 224) return false;                // multicast + reserved 240/4 + broadcast
  return true;
}

/** Parse an IPv6 literal (without brackets, may contain embedded IPv4 and a
 *  zone id) into a 128-bit BigInt, or null when malformed. */
function parseIpv6(input) {
  let addr = String(input);
  const pct = addr.indexOf('%');
  if (pct >= 0) addr = addr.slice(0, pct);
  if (addr.length === 0) return null;
  // Expand a trailing embedded IPv4 literal into two hextets in place.
  const dot = addr.lastIndexOf('.');
  if (dot >= 0) {
    const colon = addr.lastIndexOf(':', dot);
    if (colon < 0) return null;
    const v4 = addr.slice(colon + 1);
    const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(v4);
    if (!m) return null;
    const octs = m.slice(1).map(Number);
    if (octs.some((o) => o > 255)) return null;
    const v4n = ((octs[0] << 24) | (octs[1] << 16) | (octs[2] << 8) | octs[3]) >>> 0;
    const hi = ((v4n >>> 16) & 0xFFFF).toString(16);
    const lo = (v4n & 0xFFFF).toString(16);
    addr = addr.slice(0, colon + 1) + hi + ':' + lo;
  }
  let groups;
  const dbl = addr.indexOf('::');
  if (dbl >= 0) {
    if (addr.indexOf('::', dbl + 2) >= 0) return null;
    const left = addr.slice(0, dbl);
    const right = addr.slice(dbl + 2);
    const lg = left.length ? left.split(':') : [];
    const rg = right.length ? right.split(':') : [];
    if (lg.some((g) => !/^[0-9a-fA-F]{1,4}$/.test(g))) return null;
    if (rg.some((g) => !/^[0-9a-fA-F]{1,4}$/.test(g))) return null;
    const missing = 8 - lg.length - rg.length;
    if (missing < 0) return null;
    groups = [...lg, ...Array(missing).fill('0'), ...rg];
  } else {
    groups = addr.split(':');
    if (groups.length !== 8) return null;
    if (groups.some((g) => !/^[0-9a-fA-F]{1,4}$/.test(g))) return null;
  }
  let value = 0n;
  for (const g of groups) value = (value << 16n) | BigInt('0x' + g);
  return value;
}

/** Return true only for globally reachable public IPv6 targets. */
function isPublicV6(v) {
  if (v === 0n) return false;                                   // :: unspecified
  if (v === 1n) return false;                                   // ::1 loopback
  if ((v >> 118n) === 0x3fan) return false;                     // fe80::/10 link-local
  if ((v & 0xfe000000000000000000000000000000n) === 0xfc000000000000000000000000000000n) {
    return false;                                               // fc00::/7 ULA
  }
  if ((v >> 112n) === 0xff02n || (v >> 112n) === 0xff00n) return false; // multicast ff00::/8
  if ((v >> 96n) === 0x20010db8n) return false;                 // 2001:db8::/32 docs
  if ((v >> 32n) === 0xffffn) {
    // ::ffff:a.b.c.d IPv4-mapped (::ffff:0:0/96): classify the embedded v4
    return isPublicV4(Number(v & 0xffffffffn));
  }
  if ((v >> 96n) === 0x0064ff9bn && (v >> 80n) !== 0x0064ff9b0001n) {
    // 64:ff9b::/96 NAT64 well-known: embedded IPv4 in low 32 bits
    return isPublicV4(Number(v & 0xffffffffn));
  }
  if ((v >> 80n) === 0x0064ff9b0001n) return false;            // 64:ff9b:1::/48 local
  if ((v >> 112n) === 0x2002n) {                                // 6to4 2002::/16
    const embedded = Number((v >> 80n) & 0xffffffffn);
    return isPublicV4(embedded);
  }
  if ((v >> 96n) === 0x20010000n) {                            // Teredo 2001::/32
    const server = Number((v >> 64n) & 0xffffffffn);
    const clientObf = Number(v & 0xffffffffn);
    const client = (clientObf ^ 0xffffffff) >>> 0;
    return isPublicV4(server) && isPublicV4(client);
  }
  if ((v >> 96n) === 0x0064ff9bn) return false;                 // other NAT64-ish
  if ((v >> 64n) === 0x0100000000000000n) return false;          // 100::/64 discard
  return true;
}

function validPort(portStr) {
  if (!/^\d{1,5}$/.test(portStr)) return false;
  const n = Number(portStr);
  return n >= 0 && n <= 65535;
}

function checkBannedDomain(host) {
  const h = host.toLowerCase().replace(/\.$/, '');
  if (h === 'localhost') return false;
  const labels = h.split('.');
  const last = labels[labels.length - 1];
  if (last === 'localhost' || last === 'local' || last === 'internal') return false;
  if (labels.length >= 2 && labels[labels.length - 2] === 'home' && last === 'arpa') return false;
  return true;
}

/** Validate a safe site-relative path (single leading slash, no protocol). */
function validateRelativePath(s) {
  if (!s.startsWith('/') || s.startsWith('//')) return false;
  if (s.includes('\\') || hasInvisibleOrControl(s)) return false;
  const q = s.search(/[?#]/);
  const pathPart = q >= 0 ? s.slice(0, q) : s;
  if (pathPart.includes('//')) return false;
  return !pathHasTraversal(pathPart);
}

/** Validate a public https URL with a safe public host and no traversal. */
function validateHttpsUrl(s) {
  const m = /^([A-Za-z][A-Za-z0-9+.-]*):\/\//.exec(s);
  if (!m || m[1].toLowerCase() !== 'https') return false;
  const rest = s.slice(m[0].length);
  if (rest.length === 0 || hasInvisibleOrControl(s) || s.includes('\\') || /\s/.test(s)) return false;
  const authEnd = rest.search(/[/?#]/);
  const authority = authEnd === -1 ? rest : rest.slice(0, authEnd);
  const tail = authEnd === -1 ? '' : rest.slice(authEnd);
  if (!authority || authority.includes('@')) return false; // embedded credentials
  let host;
  if (authority.startsWith('[')) {
    const close = authority.indexOf(']');
    if (close === -1) return false;
    const literal = authority.slice(1, close);
    const after = authority.slice(close + 1);
    if (after !== '') {
      if (!after.startsWith(':') || !validPort(after.slice(1))) return false;
    }
    const v6 = parseIpv6(literal);
    if (v6 === null || !isPublicV6(v6)) return false;
    host = literal;
  } else {
    let portStr = null;
    const colonCount = (authority.match(/:/g) || []).length;
    if (colonCount > 1) return false; // unbracketed IPv6 / malformed
    const ci = authority.indexOf(':');
    if (ci >= 0) {
      host = authority.slice(0, ci);
      portStr = authority.slice(ci + 1);
      if (!validPort(portStr)) return false;
    } else {
      host = authority;
    }
    if (!host) return false;
    const numeric = canonicalNumericV4(host);
    if (numeric) {
      if (numeric.malformed || !isPublicV4(numeric.value)) return false;
    } else if (!checkBannedDomain(host)) {
      return false;
    }
  }
  const q = tail.search(/[?#]/);
  const pathPart = q >= 0 ? tail.slice(0, q) : tail;
  if (pathPart && pathHasTraversal(pathPart)) return false;
  return true;
}

/**
 * Endpoint gate for catalogLinkUrl / readingRoomUrl and HTML href/src:
 * either a safe site-relative path or a safe public https URL.
 */
export function validateEndpoint(v) {
  if (typeof v !== 'string' || v.length === 0) return false;
  if (/^[A-Za-z][A-Za-z0-9+.-]*:\/\//.test(v)) return validateHttpsUrl(v);
  if (v.startsWith('/')) return validateRelativePath(v);
  return false;
}

/** Relay gateway: public https only, relative paths rejected. */
export function validateRelayUrl(v) {
  return typeof v === 'string' && validateHttpsUrl(v);
}

/* ------------------------------------------------------------------ */
/* Reader notice / copyright HTML sanitizer                             */
/* ------------------------------------------------------------------ */

const HTML_TAG_WHITELIST = new Set([
  'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'cite', 'code', 'col',
  'colgroup', 'dd', 'del', 'details', 'dfn', 'div', 'dl', 'dt', 'em',
  'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i',
  'img', 'ins', 'kbd', 'li', 'mark', 'ol', 'p', 'pre', 'q', 's', 'samp', 'small',
  'span', 'strong', 'sub', 'summary', 'sup', 'table', 'tbody', 'td', 'tfoot',
  'th', 'thead', 'time', 'tr', 'ul', 'var', 'wbr', 'font',
]);

const HTML_DANGER_SUBTREE = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'input',
  'button', 'select', 'textarea', 'link', 'meta', 'base', 'title', 'head',
  'body', 'html', 'noscript', 'noframes', 'template', 'svg', 'math', 'canvas',
  'video', 'audio', 'source', 'track', 'param', 'picture', 'portal',
]);

const SAFE_GLOBAL_ATTRS = new Set(['class', 'lang', 'title']);

function escapeAttrValue(s) {
  return String(s).replace(/&/g, '&amp;').replace(/"/g, '&quot;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function tokenizeHtml(s) {
  const tokens = [];
  const n = s.length;
  let i = 0;
  const pushText = (end) => {
    if (end > i) tokens.push({ type: 'text', raw: s.slice(i, end) });
  };
  while (i < n) {
    const lt = s.indexOf('<', i);
    if (lt === -1) { pushText(n); break; }
    if (lt > i) pushText(lt);
    i = lt;
    if (s.startsWith('<!--', i)) {
      const end = s.indexOf('-->', i + 4);
      const stop = end === -1 ? n : end + 3;
      tokens.push({ type: 'comment', raw: s.slice(i, stop) });
      i = stop;
      continue;
    }
    if (s.startsWith('<![CDATA[', i)) {
      const end = s.indexOf(']]>', i + 9);
      const stop = end === -1 ? n : end + 3;
      tokens.push({ type: 'cdata', raw: s.slice(i, stop) });
      i = stop;
      continue;
    }
    if (s.startsWith('<!', i)) {
      const end = s.indexOf('>', i + 2);
      const stop = end === -1 ? n : end + 1;
      tokens.push({ type: 'decl', raw: s.slice(i, stop) });
      i = stop;
      continue;
    }
    if (s.startsWith('<?', i)) {
      const end = s.indexOf('?>', i + 2);
      const stop = end === -1 ? (s.indexOf('>', i + 2) === -1 ? n : s.indexOf('>', i + 2) + 1) : end + 2;
      tokens.push({ type: 'pi', raw: s.slice(i, stop) });
      i = stop;
      continue;
    }
    if (s.startsWith('</', i)) {
      let j = i + 2;
      const nameStart = j;
      while (j < n && /[A-Za-z0-9:-]/.test(s[j])) j++;
      const name = s.slice(nameStart, j).toLowerCase();
      const gt = s.indexOf('>', j);
      const stop = gt === -1 ? n : gt + 1;
      tokens.push({ type: 'end', name, raw: s.slice(i, stop) });
      i = stop;
      continue;
    }
    if (i + 1 < n && /[A-Za-z]/.test(s[i + 1])) {
      let j = i + 1;
      const nameStart = j;
      while (j < n && /[A-Za-z0-9:-]/.test(s[j])) j++;
      const name = s.slice(nameStart, j).toLowerCase();
      const attrs = [];
      let selfClosing = false;
      // Parse attributes until the closing '>'.
      while (j < n) {
        const ch = s[j];
        if (ch === '>') { j++; break; }
        if (ch === '/' ) {
          selfClosing = true;
          j++;
          continue;
        }
        if (/\s/.test(ch)) { j++; continue; }
        const attrStart = j;
        while (j < n && !/[\s=/>"]/.test(s[j])) j++;
        const attrNameRaw = s.slice(attrStart, j);
        let value = '';
        let hasValue = false;
        if (s[j] === '=') {
          j++;
          while (j < n && /\s/.test(s[j])) j++;
          if (s[j] === '"' || s[j] === "'") {
            const q = s[j];
            j++;
            const vStart = j;
            while (j < n && s[j] !== q) j++;
            value = s.slice(vStart, j);
            if (j < n) j++;
          } else {
            const vStart = j;
            while (j < n && !/[\s>]/.test(s[j])) j++;
            value = s.slice(vStart, j);
          }
          hasValue = true;
        }
        if (attrNameRaw) {
          attrs.push({ name: attrNameRaw.toLowerCase(), rawName: attrNameRaw, value, hasValue });
        }
      }
      tokens.push({ type: 'start', name, attrs, selfClosing, raw: s.slice(i, j) });
      i = j;
      continue;
    }
    // A lone '<' that does not begin any construct: keep as literal text.
    tokens.push({ type: 'text', raw: '<' });
    i++;
  }
  return tokens;
}

function safeAnchor(v) {
  return /^#[\w.-]+$/.test(v);
}

function sanitizeHtml(s) {
  const tokens = tokenizeHtml(String(s));
  let out = '';
  const dropStack = []; // tag names whose dangerous subtree is being skipped
  for (const tok of tokens) {
    if (tok.type === 'comment' || tok.type === 'cdata' || tok.type === 'decl' || tok.type === 'pi') {
      continue;
    }
    if (tok.type === 'text') {
      if (dropStack.length === 0) out += tok.raw;
      continue;
    }
    if (tok.type === 'end') {
      if (dropStack.length > 0) {
        if (dropStack[dropStack.length - 1] === tok.name) dropStack.pop();
        continue;
      }
      if (HTML_TAG_WHITELIST.has(tok.name)) out += `</${tok.name}>`;
      continue;
    }
    // start tag
    if (dropStack.length > 0) {
      if (HTML_DANGER_SUBTREE.has(tok.name) && !tok.selfClosing) dropStack.push(tok.name);
      continue;
    }
    if (HTML_DANGER_SUBTREE.has(tok.name)) {
      // Drop the dangerous element and its whole subtree. Void-ish markers need
      // no matching close; container elements enter skip mode.
      const isVoid = tok.selfClosing || ['link', 'meta', 'base', 'input', 'param', 'source', 'track', 'hr', 'br', 'img', 'col', 'wbr'].includes(tok.name);
      if (!isVoid) dropStack.push(tok.name);
      continue;
    }
    if (!HTML_TAG_WHITELIST.has(tok.name)) {
      // Unknown / non-whitelisted tag: drop only the tag marker, keep children.
      continue;
    }
    // Filter attributes (first occurrence of each name wins, like browsers).
    const seenNames = new Set();
    const kept = [];
    for (const attr of tok.attrs) {
      const name = attr.name;
      if (seenNames.has(name)) continue;
      seenNames.add(name);
      if (name.startsWith('on')) continue;          // event handlers
      if (name === 'style') continue;               // inline styles
      if (SAFE_GLOBAL_ATTRS.has(name)) {
        kept.push({ name, value: decodeHtmlEntitiesDeep(attr.value) });
        continue;
      }
      if (tok.name === 'img' && name === 'alt') {
        kept.push({ name: 'alt', value: decodeHtmlEntitiesDeep(attr.value) });
        continue;
      }
      if (tok.name === 'a' && name === 'href') {
        const dec = decodeHtmlEntitiesDeep(attr.value).trim();
        if (safeAnchor(dec) || validateEndpoint(dec)) {
          kept.push({ name: 'href', value: dec });
        }
        continue;
      }
      if (tok.name === 'img' && name === 'src') {
        const dec = decodeHtmlEntitiesDeep(attr.value).trim();
        if (validateEndpoint(dec)) kept.push({ name: 'src', value: dec });
        continue;
      }
      // Any other attribute (id, data-*, target, ...) is removed.
    }
    let tag = '<' + tok.name;
    for (const a of kept) tag += ` ${a.name}="${escapeAttrValue(a.value)}"`;
    tag += '>';
    out += tag;
  }
  return out;
}

const cleanHtml = sanitizeHtml;

const CSS_SAFE_PROPERTIES = new Set([
  'color', 'background', 'background-color', 'background-position', 'background-repeat',
  'background-size', 'background-clip', 'background-origin', 'background-attachment',
  'font', 'font-family', 'font-size', 'font-weight', 'font-style', 'font-variant',
  'font-stretch', 'line-height', 'letter-spacing', 'word-spacing', 'text-align',
  'text-align-last', 'text-decoration', 'text-decoration-color', 'text-decoration-line',
  'text-decoration-style', 'text-indent', 'text-transform', 'text-overflow', 'text-shadow',
  'white-space', 'word-break', 'word-wrap', 'overflow-wrap', 'tab-size', 'hyphens',
  'width', 'min-width', 'max-width', 'height', 'min-height', 'max-height',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'border', 'border-width', 'border-style', 'border-color',
  'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
  'border-top-style', 'border-right-style', 'border-bottom-style', 'border-left-style',
  'border-top-color', 'border-right-color', 'border-bottom-color', 'border-left-color',
  'border-radius', 'border-top-left-radius', 'border-top-right-radius',
  'border-bottom-left-radius', 'border-bottom-right-radius',
  'outline', 'outline-width', 'outline-style', 'outline-color', 'outline-offset',
  'display', 'visibility', 'opacity', 'overflow', 'overflow-x', 'overflow-y',
  'position', 'top', 'right', 'bottom', 'left', 'z-index', 'float', 'clear',
  'flex', 'flex-basis', 'flex-grow', 'flex-shrink', 'flex-direction', 'flex-wrap',
  'justify-content', 'align-items', 'align-self', 'align-content', 'order',
  'gap', 'row-gap', 'column-gap',
  'grid', 'grid-template', 'grid-template-columns', 'grid-template-rows',
  'grid-column', 'grid-row', 'grid-area', 'grid-gap',
  'box-sizing', 'box-shadow', 'cursor', 'vertical-align', 'object-fit', 'object-position',
  'list-style', 'list-style-type', 'list-style-position', 'list-style-image',
  'border-collapse', 'border-spacing', 'table-layout', 'caption-side', 'empty-cells',
  'transition', 'transition-property', 'transition-duration', 'transition-timing-function',
  'transition-delay', 'animation', 'animation-name', 'animation-duration',
  'animation-timing-function', 'animation-delay', 'animation-iteration-count',
  'animation-direction', 'animation-fill-mode', 'animation-play-state',
  'transform', 'transform-origin', 'transform-style',
  'clip', 'clip-path', 'clip-rule', 'mask', 'mask-image', 'mask-size', 'mask-position',
  'content', 'quotes', 'resize', 'user-select', 'pointer-events', 'appearance',
  'direction', 'unicode-bidi', 'writing-mode', 'scroll-behavior', 'scroll-margin',
  'scroll-margin-top', 'scroll-margin-right', 'scroll-margin-bottom', 'scroll-margin-left',
  'scroll-padding', 'scroll-padding-top', 'scroll-padding-right',
  'scroll-padding-bottom', 'scroll-padding-left', 'overscroll-behavior',
  '-webkit-text-size-adjust', '-webkit-font-smoothing', '-webkit-user-select',
  'accent-color', 'aspect-ratio', 'mix-blend-mode', 'isolation', 'filter',
]);

function stripCssComments(s) {
  return String(s).replace(/\/\*[\s\S]*?\*\//g, '');
}

/** Restore CSS backslash hex escapes (e.g. `\63 olor` -> `color`). */
function decodeCssEscapes(s) {
  return String(s)
    .replace(/\\([0-9a-fA-F]{1,6})(?:[ \t\n\r\f])?/g, (_m, hex) => {
      try { return String.fromCodePoint(parseInt(hex, 16)); } catch { return ''; }
    })
    .replace(/\\([^\s0-9a-fA-F])/g, '$1');
}

function splitCssDeclarations(s) {
  const parts = [];
  let depth = 0;
  let quote = null;
  let start = 0;
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (quote) {
      if (ch === quote && s[i - 1] !== '\\') quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; continue; }
    if (ch === '(') depth++;
    else if (ch === ')') depth = Math.max(0, depth - 1);
    else if (ch === ';' && depth === 0) { parts.push(s.slice(start, i)); start = i + 1; }
  }
  parts.push(s.slice(start));
  return parts;
}

function cleanCss(input) {
  let s = stripCssComments(String(input));
  s = decodeCssEscapes(s);
  s = s.replace(/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/g, '');
  const kept = [];
  for (const declRaw of splitCssDeclarations(s)) {
    const decl = declRaw.trim();
    if (!decl || decl.includes('@')) continue; // @import / @media / @charset ...
    const colon = decl.indexOf(':');
    if (colon <= 0) continue;
    const prop = decl.slice(0, colon).trim().toLowerCase();
    const value = decl.slice(colon + 1).trim();
    if (!CSS_SAFE_PROPERTIES.has(prop)) continue;
    const low = value.toLowerCase();
    if (/url\s*\(/.test(low)) continue;              // url()
    if (/expression\s*\(/.test(low)) continue;      // IE expression()
    if (/image-set\s*\(/.test(low)) continue;       // image-set()
    if (/javascript\s*:/.test(low) || /vbscript\s*:/.test(low)) continue;
    if (/^\s*data\s*:/.test(low)) continue;         // dangerous protocol value
    if (/behavior|moz-binding/.test(low)) continue;  // hidden behavior references
    kept.push(`${prop}: ${value}`);
  }
  return kept.join('; ');
}

function cleanHeaders(value, rem) {
  const rawEntries = [];
  if (isPlainObject(value)) {
    for (const [k, v] of Object.entries(value)) {
      if (PROTO_KEYS.has(k)) { rem.keys++; continue; }
      rawEntries.push([k, v]);
    }
  } else if (Array.isArray(value)) {
    for (const e of value) {
      if (Array.isArray(e) && e.length >= 2) {
        const k = String(e[0]);
        if (PROTO_KEYS.has(k)) { rem.keys++; continue; }
        rawEntries.push([k, e[1]]);
      } else if (isPlainObject(e) && typeof e.key === 'string') {
        if (PROTO_KEYS.has(e.key)) { rem.keys++; continue; }
        rawEntries.push([e.key, e.value]);
      } else rem.headers++;
    }
  }
  const valid = [];
  for (const [k, v] of rawEntries) {
    if (typeof k !== 'string' || typeof v !== 'string') { rem.headers++; continue; }
    if (CONTROL_RE.test(k) || CONTROL_RE.test(v)) { rem.headers++; continue; } // CR/LF/NUL & friends
    valid.push({ key: k, value: v, lower: k.toLowerCase() });
  }
  const groups = new Map();
  for (const e of valid) {
    if (!groups.has(e.lower)) groups.set(e.lower, []);
    groups.get(e.lower).push(e);
  }
  const out = {};
  for (const group of groups.values()) {
    if (group.length > 1) {
      for (const _e of group) rem.headers++; // case-insensitive collision: drop all names
    } else {
      out[group[0].key] = group[0].value;
    }
  }
  return out;
}

function cleanTiers(value, rem) {
  const kept = [];
  for (const item of value) {
    if (typeof item !== 'string') { rem.tiers++; continue; }
    const u = item.trim().toUpperCase();
    if (!TIER_WHITELIST.has(u)) { rem.tiers++; continue; }
    if (!kept.includes(u)) kept.push(u); // dedupe silently (not a removed item)
  }
  return kept;
}

function cleanNode(v, rem) {
  if (Array.isArray(v)) return v.map((x) => cleanNode(x, rem));
  if (!isPlainObject(v)) return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (PROTO_KEYS.has(k)) { rem.keys++; continue; } // never assign prototype chain keys
    if (k === 'illRelayUrl') {
      if (validateRelayUrl(val)) out[k] = val;
      else rem.addresses++;
    } else if (k === 'catalogLinkUrl' || k === 'readingRoomUrl') {
      if (validateEndpoint(val)) out[k] = val;
      else rem.addresses++;
    } else if (k === 'loanTiers' && Array.isArray(val)) {
      out[k] = cleanTiers(val, rem);
    } else if (k === 'copyPolicy') {
      if (typeof val === 'string') {
        const norm = val.trim().toLowerCase();
        if (COPY_WHITELIST.has(norm)) out[k] = norm;
        else rem.policies++;
      } else {
        rem.policies++;
      }
    } else if (k === 'opacHeaders') {
      out[k] = cleanHeaders(val, rem);
    } else if ((k === 'readerNoticeHtml' || k === 'copyrightTipHtml') && typeof val === 'string') {
      out[k] = sanitizeHtml(val);
    } else if (k === 'kioskNoticeCss' && typeof val === 'string') {
      out[k] = cleanCss(val);
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

function normalizeCallNumber(cn) {
  return String(cn).trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function relayNodeId(r) {
  if (typeof r === 'string') return r;
  if (isPlainObject(r)) {
    const cand = r.id ?? r.branchId ?? r.libraryId ?? r.relayLibrary;
    if (cand != null && typeof cand !== 'object') return String(cand);
  }
  return null;
}

/** Branch-scoped duplicate call numbers and all closed relay routing cycles. */
function buildTopology(policies) {
  const callGroups = new Map();   // branchId -> Map(callNumber -> Set(policyId))
  const branchGraphs = new Map();  // branchId -> Map(node -> Set(target))
  const list = Array.isArray(policies) ? policies : [];

  list.forEach((p, idx) => {
    if (!isPlainObject(p)) return;
    const branchId = p.branchId != null ? String(p.branchId) : '';
    const pid = p.id != null ? String(p.id) : `policy#${idx}`;

    let cmap = callGroups.get(branchId);
    if (!cmap) { cmap = new Map(); callGroups.set(branchId, cmap); }
    const holdings = Array.isArray(p.holdings) ? p.holdings : [];
    for (const h of holdings) {
      if (!isPlainObject(h) || typeof h.callNumber !== 'string') continue;
      const cn = normalizeCallNumber(h.callNumber);
      if (!cn) continue;
      let set = cmap.get(cn);
      if (!set) { set = new Set(); cmap.set(cn, set); }
      set.add(pid);
    }

    let graph = branchGraphs.get(branchId);
    if (!graph) { graph = new Map(); branchGraphs.set(branchId, graph); }
    const relays = Array.isArray(p.relayLibraries) ? p.relayLibraries : [];
    const nodes = [];
    for (const r of relays) {
      const node = relayNodeId(r);
      if (node) nodes.push(node);
    }
    for (let i = 0; i + 1 < nodes.length; i++) {
      const a = nodes[i];
      const b = nodes[i + 1];
      if (!graph.has(a)) graph.set(a, new Set());
      graph.get(a).add(b);
      if (!graph.has(b)) graph.set(b, new Set());
    }
  });

  const duplicate_callnos = [];
  for (const [branchId, cmap] of callGroups) {
    for (const [callNumber, pidSet] of cmap) {
      if (pidSet.size >= 2) {
        duplicate_callnos.push({ branchId, callNumber, policies: [...pidSet].sort() });
      }
    }
  }
  duplicate_callnos.sort((x, y) => compareStringArrays([x.branchId, x.callNumber], [y.branchId, y.callNumber]));

  const routing_cycles = [];
  for (const [branchId, graph] of branchGraphs) {
    const cycles = enumerateSimpleCycles([...graph.keys()], (n) => [...(graph.get(n) || [])]);
    for (const cycle of cycles) routing_cycles.push({ branchId, cycle });
  }
  routing_cycles.sort((x, y) => compareStringArrays([x.branchId, ...x.cycle], [y.branchId, ...y.cycle]));
  return { duplicate_callnos, routing_cycles };
}

export function cleanPolicies(val) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0, tiers: 0 };
  const config = cleanNode(val, removed);
  const topology = buildTopology(isPlainObject(config) ? config.policies : undefined);
  return {
    ok: true,
    config,
    removed,
    duplicate_callnos: topology.duplicate_callnos,
    routing_cycles: topology.routing_cycles,
  };
}

/* ------------------------------------------------------------------ */
/* Static OPAC dist audit                                              */
/* ------------------------------------------------------------------ */

const B64_STD_RE = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=|[A-Za-z0-9+/]{4})$/;
const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const CRED_RE = /LIB_API_[A-Z0-9]{16,}/g;
const SOURCE_MAP_URL_RE = /\/\/[#@]\s*sourceMappingURL\s*=\s*([^\s*'"]+)/gi;

function walkFiles(root) {
  const out = [];
  const stack = [''];
  while (stack.length) {
    const relDir = stack.pop();
    const absDir = relDir ? join(root, relDir) : root;
    let entries;
    try {
      entries = readdirSync(absDir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const ent of entries) {
      const rel = relDir ? posix.join(relDir, ent.name) : ent.name;
      if (ent.isDirectory()) stack.push(rel);
      else if (ent.isFile()) out.push(rel);
    }
  }
  return out.sort();
}

/** Validate a manifest-relative path: posix, no NUL/control, no absolute
 *  form, no drive prefix, no backslash, and no `..` escaping the root. */
function resolveRefPath(root, p) {
  if (typeof p !== 'string' || p.length === 0) return { ok: false, rel: null };
  if (/[\x00-\x1F]/.test(p)) return { ok: false, rel: null };
  if (p.charAt(0) === '/' || /^[A-Za-z]:[\\/]/.test(p) || p.includes('\\')) {
    return { ok: false, rel: null };
  }
  const stack = [];
  for (const part of p.split('/')) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (stack.length === 0) return { ok: false, rel: null };
      stack.pop();
    } else {
      stack.push(part);
    }
  }
  return { ok: true, rel: stack.join('/') };
}

function verifyIntegrity(buf, integrity) {
  const raw = Array.isArray(integrity) ? integrity.join(' ') : integrity;
  if (raw == null || String(raw).trim() === '') return 'missing';
  const tokens = String(raw).trim().split(/\s+/).filter(Boolean);
  let strongMalformed = false;
  let strongWellFormed = false;
  let weak = false;
  let unparseable = false;
  for (const tok of tokens) {
    const dash = tok.indexOf('-');
    if (dash <= 0) { unparseable = true; continue; }
    const alg = tok.slice(0, dash).toLowerCase();
    const b64 = tok.slice(dash + 1);
    const expectedLen = STRONG_SRI.get(alg);
    if (expectedLen == null) { weak = true; continue; }
    if (!B64_STD_RE.test(b64)) { strongMalformed = true; continue; }
    let digest;
    try {
      digest = Buffer.from(b64, 'base64');
    } catch {
      strongMalformed = true;
      continue;
    }
    if (digest.length !== expectedLen) { strongMalformed = true; continue; }
    strongWellFormed = true;
    const actual = createHash(alg).update(buf).digest();
    if (actual.length === digest.length && timingSafeEqual(digest, actual)) return 'ok';
  }
  if (strongMalformed || unparseable) return 'malformed';
  if (strongWellFormed) return 'mismatch';
  if (weak) return 'weak_algorithm';
  return 'malformed';
}

function buildModuleCycles(chunks, root, fileToChunk) {
  const ids = Object.keys(chunks);
  const resolveTarget = (imp, fromId) => {
    const s = String(imp);
    if (Object.prototype.hasOwnProperty.call(chunks, s)) return s;
    const r = resolveRefPath(root, s);
    if (r.ok && fileToChunk.has(r.rel)) return fileToChunk.get(r.rel);
    const fromSpec = chunks[fromId];
    if (isPlainObject(fromSpec) && typeof fromSpec.file === 'string') {
      const fr = resolveRefPath(root, fromSpec.file);
      if (fr.ok) {
        const joined = posix.normalize(posix.join(posix.dirname(fr.rel), s));
        if (fileToChunk.has(joined)) return fileToChunk.get(joined);
      }
    }
    const base = posix.basename(s);
    for (const [rel, id] of fileToChunk) {
      if (posix.basename(rel) === base) return id;
    }
    return null;
  };
  return enumerateSimpleCycles(ids, (id) => {
    const spec = chunks[id];
    const imports = isPlainObject(spec) && Array.isArray(spec.imports) ? spec.imports : [];
    const targets = [];
    for (const imp of imports) {
      const t = resolveTarget(imp, id);
      if (t != null && chunks[t]) targets.push(t);
    }
    return targets;
  });
}

/* ---------------- SourceMap v3 reverse mapping ---------------- */

function decodeVLQAt(str, pos) {
  let result = 0;
  let shift = 0;
  let digit;
  do {
    if (pos >= str.length) return null;
    digit = VLQ_ALPHABET.indexOf(str[pos++]);
    if (digit < 0) return null;
    const continuation = digit & 32;
    result |= (digit & 31) << shift;
    shift += 5;
    if (shift > 35) return null;
    if (!continuation) break;
  } while (true);
  const negative = result & 1;
  result >>= 1;
  return [negative ? -result : result, pos];
}

/** Decode mappings into floor-lookup bindings. Malformed lines/segments are
 *  isolated so partial damage cannot abort the whole map. */
function decodeMappings(mappings) {
  const records = [];
  if (typeof mappings !== 'string' || mappings.length === 0) return records;
  let srcIdx = 0;
  let origLine = 0;
  let origCol = 0;
  let nameIdx = 0;
  const lines = mappings.split(/[;\r\n]/);
  for (let lineIdx = 0; lineIdx < lines.length; lineIdx++) {
    const line = lines[lineIdx];
    if (!line) continue;
    let genCol = 0;
    const segments = line.split(',');
    for (const seg of segments) {
      if (!seg) continue;
      try {
        let p = 0;
        const c0 = decodeVLQAt(seg, p);
        if (!c0) continue;
        genCol += c0[0];
        p = c0[1];
        const rec = { genLine: lineIdx, genCol, src: -1, origLine, origCol, name: -1 };
        if (p < seg.length) {
          const c1 = decodeVLQAt(seg, p);
          if (!c1) continue;
          srcIdx += c1[0]; p = c1[1]; rec.src = srcIdx;
          const c2 = decodeVLQAt(seg, p);
          if (!c2) continue;
          origLine += c2[0]; p = c2[1]; rec.origLine = origLine;
          const c3 = decodeVLQAt(seg, p);
          if (!c3) continue;
          origCol += c3[0]; p = c3[1]; rec.origCol = origCol;
          if (p < seg.length) {
            const c4 = decodeVLQAt(seg, p);
            if (c4) { nameIdx += c4[0]; rec.name = nameIdx; }
          }
        }
        records.push(rec);
      } catch {
        // isolate the bad segment
      }
    }
  }
  return records;
}

function parseInlineMapUrl(url) {
  const comma = url.indexOf(',');
  if (comma < 0) return null;
  const meta = url.slice(5, comma);
  const payload = url.slice(comma + 1);
  const isBase64 = meta.split(';').some((part) => part.trim().toLowerCase() === 'base64');
  const text = isBase64 ? Buffer.from(payload, 'base64').toString('utf8') : safePercentDecode(payload);
  return JSON.parse(text);
}

function resolveSourcePath(sourceRoot, source) {
  let s = String(source);
  s = s.replace(/^webpack:\/\/[^/]*\//, '');
  if (sourceRoot && !/^[a-z][a-z0-9+.-]*:/i.test(s) && !s.startsWith('/')) {
    s = String(sourceRoot).replace(/\/+$/, '') + '/' + s;
  }
  const absolute = s.startsWith('/');
  const stack = [];
  for (const part of s.split('/')) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (stack.length > 0 && stack[stack.length - 1] !== '..') stack.pop();
      else if (!absolute) stack.push('..');
    } else {
      stack.push(part);
    }
  }
  return (absolute ? '/' : '') + stack.join('/');
}

function collectBindings(map, baseDir, acc, visited, offLine, offCol) {
  if (!isPlainObject(map)) return;
  if (Array.isArray(map.sections) && map.sections.length > 0) {
    for (const sec of map.sections) {
      if (!isPlainObject(sec)) continue;
      const off = isPlainObject(sec.offset) ? sec.offset : { line: 0, column: 0 };
      let child = isPlainObject(sec.map) ? sec.map : null;
      let childBase = baseDir;
      if (!child && typeof sec.url === 'string') {
        try {
          const cleanUrl = sec.url.split(/[?#]/)[0];
          const abs = resolve(baseDir, safePercentDecode(cleanUrl));
          if (visited.has(abs)) continue; // cyclic external map link guard
          visited.add(abs);
          child = JSON.parse(readFileSync(abs, 'utf8'));
          childBase = dirname(abs);
        } catch {
          continue; // damaged / missing section isolated
        }
      }
      if (child) {
        collectBindings(child, childBase, acc, visited,
          offLine + (Number(off.line) || 0), offCol + (Number(off.column) || 0));
      }
    }
    return;
  }
  const records = decodeMappings(map.mappings);
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : null;
  const sourceRoot = typeof map.sourceRoot === 'string' ? map.sourceRoot : '';
  for (const r of records) {
    if (r.src < 0 || r.src >= sources.length) continue;
    acc.push({
      genLine: offLine + r.genLine,
      genCol: r.genCol + (r.genLine === 0 ? offCol : 0),
      source: resolveSourcePath(sourceRoot, sources[r.src]),
      sourceContent: contents ? (contents[r.src] ?? null) : null,
      origLine: r.origLine,
      origCol: r.origCol,
    });
  }
}

/** Resolve the LAST valid sourceMappingURL directive of a script into mapped
 *  bindings (inline base64 / charset data URI, external .map, mixed sections). */
function resolveScriptBindings(root, rel, text) {
  const directives = [];
  SOURCE_MAP_URL_RE.lastIndex = 0;
  let dm;
  while ((dm = SOURCE_MAP_URL_RE.exec(text)) !== null) directives.push(dm[1]);
  const scriptDir = dirname(join(root, rel));
  for (let i = directives.length - 1; i >= 0; i--) {
    const url = directives[i];
    try {
      let topMap;
      let baseDir = scriptDir;
      const visited = new Set();
      if (url.startsWith('data:')) {
        topMap = parseInlineMapUrl(url);
      } else {
        const cleanUrl = url.split(/[?#]/)[0];
        const abs = resolve(scriptDir, safePercentDecode(cleanUrl));
        visited.add(abs);
        topMap = JSON.parse(readFileSync(abs, 'utf8'));
        baseDir = dirname(abs);
      }
      if (!isPlainObject(topMap)) continue;
      const bindings = [];
      collectBindings(topMap, baseDir, bindings, visited, 0, 0);
      return bindings;
    } catch {
      // This directive is unusable (corrupt / missing / cyclic): try earlier one.
    }
  }
  return [];
}

function findBinding(bindings, line0, col0) {
  let best = null;
  for (const b of bindings) {
    if (b.genLine < line0 || (b.genLine === line0 && b.genCol <= col0)) {
      if (!best || b.genLine > best.genLine || (b.genLine === best.genLine && b.genCol > best.genCol)) {
        best = b;
      }
    }
  }
  return best;
}

function lineColumnAt(text, index) {
  let line = 1;
  let lastNewline = -1;
  for (let i = 0; i < index; i++) {
    if (text.charCodeAt(i) === 10) { line++; lastNewline = i; }
  }
  return { line, column: index - lastNewline };
}

function scanCredentialScript(root, rel, text) {
  const out = [];
  let bindings = [];
  try {
    bindings = resolveScriptBindings(root, rel, text);
  } catch {
    bindings = []; // Map resolution failure must not hide credential hits.
  }
  CRED_RE.lastIndex = 0;
  let match;
  while ((match = CRED_RE.exec(text)) !== null) {
    const cred = match[0];
    const { line, column } = lineColumnAt(text, match.index);
    const entry = {
      file: rel, line, column,
      source: null, source_line: null, source_column: null, confirmed: false,
    };
    const b = findBinding(bindings, line - 1, column - 1);
    if (b) {
      entry.source = b.source;
      entry.source_line = b.origLine + 1;
      entry.source_column = b.origCol + 1;
      if (b.sourceContent != null && b.sourceContent.includes(cred)) {
        const srcLines = b.sourceContent.split('\n');
        const mappedLine = srcLines[b.origLine] || '';
        entry.confirmed = mappedLine.includes(cred);
      }
    }
    out.push(entry);
  }
  return out;
}

export function auditOpacDist(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'opac-client-manifest.json'), 'utf8'));
  const allFiles = walkFiles(root);
  const diskSet = new Set(allFiles);
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set(['opac-client-manifest.json']);
  const scriptPaths = new Set();
  const fileToChunk = new Map();
  const chunks = isPlainObject(manifest.chunks) ? manifest.chunks : {};

  for (const [id, specRaw] of Object.entries(chunks)) {
    const spec = isPlainObject(specRaw) ? specRaw : {};
    const refs = [];
    if (typeof spec.file === 'string') refs.push(spec.file);
    if (typeof spec.assets === 'string') refs.push(spec.assets);
    else if (Array.isArray(spec.assets)) {
      for (const a of spec.assets) if (typeof a === 'string') refs.push(a);
    }
    for (const refPath of refs) {
      const r = resolveRefPath(root, refPath);
      if (!r.ok) { broken_refs.push({ chunk: id, path: refPath }); continue; }
      referenced.add(r.rel);
      if (!diskSet.has(r.rel)) { broken_refs.push({ chunk: id, path: refPath }); continue; }
      if (refPath === spec.file) {
        fileToChunk.set(r.rel, id);
        scriptPaths.add(r.rel);
      } else if (/\.(?:m?js|cjs)$/i.test(r.rel)) {
        scriptPaths.add(r.rel);
      }
    }
  }

  for (const [id, specRaw] of Object.entries(chunks)) {
    const spec = isPlainObject(specRaw) ? specRaw : {};
    if (typeof spec.file !== 'string') continue;
    const r = resolveRefPath(root, spec.file);
    if (!r.ok || !diskSet.has(r.rel)) continue; // illegal/missing already in broken_refs
    let buf;
    try { buf = readFileSync(join(root, r.rel)); } catch { continue; }
    const reason = verifyIntegrity(buf, spec.integrity);
    if (reason !== 'ok') sri_issues.push({ chunk: id, path: spec.file, reason });
  }

  const orphan_assets = allFiles.filter((rel) => {
    if (rel === 'opac-client-manifest.json') return false;
    if (rel.endsWith('.map')) return false; // companion source maps are not orphans
    return !referenced.has(rel);
  });

  const module_cycles = buildModuleCycles(chunks, root, fileToChunk);

  const credential_locations = [];
  for (const rel of [...scriptPaths].sort()) {
    let text;
    try { text = readFileSync(join(root, rel), 'utf8'); } catch { continue; }
    credential_locations.push(...scanCredentialScript(root, rel, text));
  }

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanPolicies(src);
  const a = auditOpacDist(dir);
  return {
    ok: true, policies: (c.config.policies || []).length, removed: c.removed,
    duplicate_callnos: c.duplicate_callnos.length, routing_cycles: c.routing_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanPolicies(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditOpacDist(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node libguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
