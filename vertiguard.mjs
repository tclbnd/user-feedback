import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, existsSync } from 'node:fs';
import { join, resolve, relative, dirname, sep, isAbsolute } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ============================ generic helpers ============================ */

function cmpStr(a, b) {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
}

function bytesEqual(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

const PROTO_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

/* ====================== endpoint / IP safety validation ====================== */

const C0_CONTROL_RE = /[\x00-\x1f\x7f]/;
const ZERO_WIDTH_RE = /[​-‏‪-‮⁠﻿]/;
const WHITESPACE_RE = /\s/;

// Repeatedly decode percent-encoded bytes (Latin-1 view) until fixed point.
// Byte-wise decoding exposes %2e / %2f / %5c disguises without UTF-8 errors.
function deepPercentDecode(s) {
  let cur = String(s);
  for (let round = 0; round < 16; round++) {
    const next = cur.replace(/%[0-9a-fA-F]{2}/g, (m) => String.fromCharCode(parseInt(m.slice(1), 16)));
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function pathHasTraversal(p) {
  const decoded = deepPercentDecode(p);
  const parts = decoded.split(/[/\\]/);
  for (const seg of parts) {
    if (seg === '.' || seg === '..') return true;
  }
  return false;
}

// Parse an IPv4-like host using inet_aton style numeric forms.
// Returns null when the host is a DNS name; { canonical, bytes } otherwise.
function parseIPv4Host(host) {
  if (!/^[0-9a-fA-FxX.]+$/.test(host)) return null;
  if (!/\d/.test(host) && !/^0[xX]/.test(host)) return null;
  const parts = host.split('.');
  const nums = [];
  let canonical = parts.length === 4;
  for (const p of parts) {
    if (p === '') return { canonical: false, bytes: null };
    let val;
    if (/^0[xX][0-9a-fA-F]+$/.test(p)) {
      val = parseInt(p, 16);
      canonical = false;
    } else if (/^0[0-7]+$/.test(p) && p.length > 1) {
      val = parseInt(p, 8);
      canonical = false;
    } else if (/^\d+$/.test(p)) {
      val = parseInt(p, 10);
      if (p.length > 1 && p[0] === '0') canonical = false;
    } else if (/^[0-9a-fA-F]+$/.test(p) && /[a-fA-F]/.test(p)) {
      val = parseInt(p, 16);
      canonical = false;
    } else {
      return null;
    }
    if (!Number.isSafeInteger(val) || val < 0 || val > 0xffffffff) return { canonical: false, bytes: null };
    nums.push(val >>> 0);
  }
  let addr32;
  if (nums.length === 4) {
    if (nums.some((n) => n > 255)) return { canonical: false, bytes: null };
    addr32 = ((nums[0] << 24) >>> 0) + ((nums[1] << 16) >>> 0) + ((nums[2] << 8) >>> 0) + nums[3];
  } else if (nums.length === 3) {
    if (nums[0] > 255 || nums[1] > 255 || nums[2] > 0xffffff) return { canonical: false, bytes: null };
    addr32 = ((nums[0] << 24) >>> 0) | ((nums[1] << 16) | nums[2]);
    canonical = false;
  } else if (nums.length === 2) {
    if (nums[0] > 255 || nums[1] > 0xffffff) return { canonical: false, bytes: null };
    addr32 = ((nums[0] << 24) >>> 0) | nums[1];
    canonical = false;
  } else if (nums.length === 1) {
    addr32 = nums[0];
    canonical = false;
  } else {
    return { canonical: false, bytes: null };
  }
  return {
    canonical,
    bytes: [(addr32 >>> 24) & 255, (addr32 >>> 16) & 255, (addr32 >>> 8) & 255, addr32 & 255],
  };
}

function isBlockedIPv4Bytes(b) {
  const a = b[0], c = b[1], d = b[2];
  if (a === 0) return true; // 0.0.0.0/8 zero network
  if (a === 10) return true; // RFC1918
  if (a === 127) return true; // loopback
  if (a === 169 && c === 254) return true; // link-local / cloud metadata
  if (a === 172 && c >= 16 && c <= 31) return true; // RFC1918
  if (a === 192 && c === 168) return true; // RFC1918
  if (a === 100 && c >= 64 && c <= 127) return true; // CGNAT shared space
  if (a >= 224) return true; // multicast + reserved + limited broadcast
  if (a === 192 && c === 0 && (d === 0 || d === 2)) return true; // IETF assignments / TEST-NET-1
  if (a === 192 && c === 88 && d === 99) return true; // 6to4 relay anycast
  if (a === 198 && c === 51 && d === 100) return true; // TEST-NET-2
  if (a === 203 && c === 0 && d === 113) return true; // TEST-NET-3
  if (a === 198 && (c === 18 || c === 19)) return true; // benchmarking 198.18/15
  return false;
}

function parseIPv6Groups(host) {
  let h = host;
  const pct = h.indexOf('%');
  if (pct !== -1) h = h.slice(0, pct); // strip zone id (link-local anyway)
  if (h.includes('.')) {
    const lastColon = h.lastIndexOf(':');
    const v4 = parseIPv4Host(h.slice(lastColon + 1));
    if (!v4 || !v4.canonical || !v4.bytes) return null;
    const [b0, b1, b2, b3] = v4.bytes;
    h = h.slice(0, lastColon + 1) + ((b0 << 8) | b1).toString(16) + ':' + ((b2 << 8) | b3).toString(16);
  }
  let raw;
  if (h.includes('::')) {
    const idx = h.indexOf('::');
    if (h.indexOf('::', idx + 2) !== -1) return null;
    const left = h.slice(0, idx);
    const right = h.slice(idx + 2);
    const l = left ? left.split(':') : [];
    const r = right ? right.split(':') : [];
    const missing = 8 - l.length - r.length;
    if (missing < 0) return null;
    raw = [...l, ...new Array(missing).fill('0'), ...r];
  } else {
    raw = h.split(':');
  }
  if (raw.length !== 8) return null;
  const g = [];
  for (const part of raw) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(part)) return null;
    g.push(parseInt(part, 16));
  }
  return g;
}

function ipv4FromGroups(g, i) {
  const hi = g[i], lo = g[i + 1];
  return [(hi >> 8) & 255, hi & 255, (lo >> 8) & 255, lo & 255];
}

// Returns true only for globally reachable public IPv6 targets.
function isPublicIPv6(host) {
  const g = parseIPv6Groups(host);
  if (!g) return false; // malformed IPv6 is rejected
  if (g.every((x) => x === 0)) return false; // unspecified ::
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0 && g[6] === 0 && g[7] === 1) return false; // ::1
  if ((g[0] & 0xfe00) === 0xfc00) return false; // ULA fc00::/7
  if ((g[0] & 0xffc0) === 0xfe80) return false; // link-local fe80::/10
  if (g[0] === 0x0100 && g[1] === 0 && g[2] === 0 && g[3] === 0) return false; // discard 100::/64
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false; // documentation 2001:db8::/32
  // IPv4-mapped ::ffff:a.b.c.d
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
    return !isBlockedIPv4Bytes(ipv4FromGroups(g, 6));
  }
  // IPv4-compatible ::a.b.c.d
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return !isBlockedIPv4Bytes(ipv4FromGroups(g, 6));
  }
  // Well-known NAT64 64:ff9b::/96 carrying an IPv4 tail
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return !isBlockedIPv4Bytes(ipv4FromGroups(g, 6));
  }
  // Local/network-specific NAT64 64:ff9b:1::/48
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0001) return false;
  // 6to4 2002::/16 with encapsulated IPv4 in groups 1-2
  if (g[0] === 0x2002) {
    return !isBlockedIPv4Bytes([(g[1] >> 8) & 255, g[1] & 255, (g[2] >> 8) & 255, g[2] & 255]);
  }
  // Teredo 2001:0000::/32 with client IPv4 in the final two groups
  if (g[0] === 0x2001 && g[1] === 0x0000) {
    return !isBlockedIPv4Bytes(ipv4FromGroups(g, 6));
  }
  return true;
}

function hostIsBlockedName(host) {
  const h = host.toLowerCase().replace(/\.$/, '');
  if (h === 'localhost' || h.endsWith('.localhost')) return true;
  if (h === 'local' || h.endsWith('.local')) return true;
  if (h.endsWith('.internal')) return true;
  if (h === 'home.arpa' || h.endsWith('.home.arpa')) return true;
  return false;
}

// mode 'https-only': utmClearanceUrl (public secure https only)
// mode 'permissive': corridorMapUrl / padNoticeUrl / img[src] / a[href]
function validateEndpointValue(raw, mode) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  const s = raw;
  if (C0_CONTROL_RE.test(s) || ZERO_WIDTH_RE.test(s) || WHITESPACE_RE.test(s)) return false;

  // Safe station-internal relative path: single leading slash, no protocol-relative
  // double slash, no backslash, no encoded/raw traversal segments.
  if (s.charAt(0) === '/') {
    if (mode !== 'permissive') return false;
    if (s.charAt(1) === '/') return false;
    if (s.includes('//') || s.includes('\\')) return false;
    if (pathHasTraversal(s)) return false;
    if (deepPercentDecode(s).includes('\\')) return false;
    return true;
  }

  const schemeMatch = /^([A-Za-z][A-Za-z0-9+.-]*):/.exec(s);
  if (!schemeMatch) return false;
  if (schemeMatch[1].toLowerCase() !== 'https') return false;

  let rest = s.slice(schemeMatch[0].length);
  if (!rest.startsWith('//')) return false; // hierarchical https URL requires an authority
  rest = rest.slice(2);
  const authMatch = /^([^/?#]*)([/?#][\s\S]*)?$/.exec(rest);
  if (!authMatch || !authMatch[1]) return false;
  const authority = authMatch[1];
  const tail = authMatch[2] || '';

  // Embedded credentials (literal or percent-encoded userinfo).
  if (authority.includes('@') || deepPercentDecode(authority).includes('@')) return false;

  let hostPort = authority;
  let host;
  if (hostPort.charAt(0) === '[') {
    const close = hostPort.indexOf(']');
    if (close === -1) return false;
    host = hostPort.slice(1, close);
    const after = hostPort.slice(close + 1);
    if (after !== '' && !/^:\d{1,5}$/.test(after)) return false;
    if (after) {
      const p = Number(after.slice(1));
      if (p < 1 || p > 65535) return false;
    }
  } else {
    const colon = hostPort.indexOf(':');
    if (colon !== -1) {
      host = hostPort.slice(0, colon);
      const port = hostPort.slice(colon + 1);
      if (!/^\d{0,5}$/.test(port)) return false;
      if (port !== '') {
        const p = Number(port);
        if (p < 1 || p > 65535) return false;
      }
    } else {
      host = hostPort;
    }
  }
  if (!host || host.includes('*')) return false;

  if (host.includes(':')) {
    if (!isPublicIPv6(host)) return false;
  } else {
    const ip4 = parseIPv4Host(host);
    if (ip4) {
      if (!ip4.canonical || !ip4.bytes || isBlockedIPv4Bytes(ip4.bytes)) return false;
    } else if (hostIsBlockedName(host)) {
      return false;
    }
  }

  const pathPart = tail.split(/[?#]/)[0];
  if (pathHasTraversal(pathPart)) return false;
  if (deepPercentDecode(pathPart).includes('\\')) return false;
  return true;
}

/* ====================== HTML rich-text purification ====================== */

const HTML_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', ensp: ' ', emsp: ' ',
  thinsp: ' ', copy: '©', reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”', laquo: '«', raquo: '»',
  middot: '·', bull: '•', deg: '°', plusmn: '±', times: '×', divide: '÷',
  micro: 'µ', para: '¶', sect: '§', dagger: '†', Dagger: '‡', nbsp: ' ',
  frac12: '½', frac14: '¼', frac34: '¾', radic: '√', inf: '∞', ne: '≠',
  le: '≤', ge: '≥', alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', pi: 'π',
  sigma: 'σ', omega: 'ω', ArrowRight: '→', rarr: '→', larr: '←', uarr: '↑',
  darr: '↓', nbsp: ' ', shy: '­', fnof: 'ƒ', ideographicspace: '　',
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#x[0-9a-fA-F]+|#\d+|[a-zA-Z][a-zA-Z0-9]{0,31});?/g, (m, e) => {
    if (e.charAt(0) === '#') {
      let cp;
      if (e.charAt(1) === 'x' || e.charAt(1) === 'X') cp = parseInt(e.slice(2), 16);
      else cp = parseInt(e.slice(1), 10);
      if (Number.isInteger(cp) && cp >= 0 && cp <= 0x10ffff) {
        try { return String.fromCodePoint(cp); } catch { return m; }
      }
      return m;
    }
    const named = HTML_ENTITIES[e.toLowerCase()];
    return named === undefined ? m : named;
  });
}

// Multi-round recursive entity decoding until the fixed point (bounded safety).
function decodeEntitiesDeep(s) {
  let cur = String(s);
  for (let round = 0; round < 32; round++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const DANGEROUS_HTML_TAGS = new Set([
  'script', 'style', 'svg', 'iframe', 'template', 'math', 'object', 'embed', 'applet',
  'link', 'meta', 'base', 'basefont', 'frame', 'frameset', 'frame', 'form', 'input',
  'button', 'select', 'textarea', 'option', 'optgroup', 'label', 'noscript',
  'noembed', 'noframes', 'plaintext', 'xml', 'html', 'head', 'body', 'title',
]);

const SAFE_HTML_TAGS = new Set([
  'p', 'br', 'hr', 'b', 'i', 'em', 'strong', 'u', 's', 'del', 'ins', 'mark', 'small',
  'big', 'sub', 'sup', 'tt', 'code', 'pre', 'blockquote', 'q', 'cite', 'abbr', 'abbr',
  'acronym', 'time', 'span', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol',
  'li', 'dl', 'dt', 'dd', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th',
  'caption', 'colgroup', 'col', 'a', 'img', 'figure', 'figcaption', 'address',
  'article', 'section', 'header', 'footer', 'main', 'nav', 'details', 'summary',
]);

const VOID_HTML_TAGS = new Set(['img', 'br', 'hr', 'col', 'area', 'wbr', 'source', 'track']);

function tokenizeHtml(s) {
  const tokens = [];
  const n = s.length;
  let i = 0;
  while (i < n) {
    if (s.charAt(i) !== '<') {
      let j = s.indexOf('<', i + 1);
      if (j === -1) j = n;
      tokens.push({ t: 'text', v: s.slice(i, j) });
      i = j;
      continue;
    }
    if (s.startsWith('<!--', i)) {
      let j = s.indexOf('-->', i + 4);
      j = j === -1 ? n : j + 3;
      tokens.push({ t: 'drop' });
      i = j;
      continue;
    }
    if (s.startsWith('<![CDATA[', i)) {
      let j = s.indexOf(']]>', i + 9);
      j = j === -1 ? n : j + 3;
      tokens.push({ t: 'drop' });
      i = j;
      continue;
    }
    if (s.startsWith('<!', i) || s.startsWith('<?', i)) {
      let j = s.indexOf('>', i + 2);
      j = j === -1 ? n : j + 1;
      tokens.push({ t: 'drop' });
      i = j;
      continue;
    }
    let j = i + 1;
    let closing = false;
    if (s.charAt(j) === '/') { closing = true; j++; }
    const nameStart = j;
    while (j < n && /[A-Za-z0-9:_-]/.test(s.charAt(j))) j++;
    if (j === nameStart) {
      let k = s.indexOf('<', i + 1);
      if (k === -1) k = n;
      tokens.push({ t: 'text', v: s.slice(i, k) });
      i = k;
      continue;
    }
    const name = s.slice(nameStart, j).toLowerCase();
    const attrs = [];
    let selfClose = false;
    while (j < n) {
      while (j < n && /\s/.test(s.charAt(j))) j++;
      if (s.charAt(j) === '>') { j++; break; }
      if (s.charAt(j) === '/') { selfClose = true; j++; continue; }
      const anStart = j;
      while (j < n && !/[\s=<>/]/.test(s.charAt(j))) j++;
      const an = s.slice(anStart, j);
      let av = '';
      while (j < n && /\s/.test(s.charAt(j))) j++;
      if (s.charAt(j) === '=') {
        j++;
        while (j < n && /\s/.test(s.charAt(j))) j++;
        const q = s.charAt(j);
        if (q === '"' || q === "'") {
          j++;
          const vStart = j;
          while (j < n && s.charAt(j) !== q) j++;
          av = s.slice(vStart, j);
          if (s.charAt(j) === q) j++;
        } else {
          const vStart = j;
          while (j < n && !/[\s>]/.test(s.charAt(j))) j++;
          av = s.slice(vStart, j);
        }
      }
      if (an) attrs.push({ n: an, v: av });
    }
    tokens.push({ t: closing ? 'close' : 'open', name, attrs, selfClose });
    i = j;
  }
  return tokens;
}

function buildHtmlTree(tokens) {
  const root = { name: '#root', attrs: [], children: [] };
  const stack = [root];
  for (const tok of tokens) {
    const top = stack[stack.length - 1];
    if (tok.t === 'text') {
      top.children.push({ name: '#text', v: tok.v, children: [] });
    } else if (tok.t === 'drop') {
      continue;
    } else if (tok.t === 'open') {
      const node = { name: tok.name, attrs: tok.attrs, children: [] };
      top.children.push(node);
      if (!tok.selfClose && !VOID_HTML_TAGS.has(tok.name)) stack.push(node);
    } else if (tok.t === 'close') {
      for (let k = stack.length - 1; k >= 1; k--) {
        if (stack[k].name === tok.name) {
          stack.length = k;
          break;
        }
      }
    }
  }
  return root;
}

function escapeHtmlText(t) {
  return String(t).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttr(v) {
  return escapeHtmlText(v).replace(/"/g, '&quot;');
}

function isSafeAnchorHref(v) {
  if (/^#[\w.-]+$/.test(v)) return true;
  return validateEndpointValue(v, 'permissive');
}

function filterHtmlAttrs(name, attrs) {
  const kept = [];
  for (const a of attrs) {
    const an = a.n.toLowerCase();
    if (an.charAt(0) === 'o' && an.charAt(1) === 'n') continue; // all on* event handlers
    if (an === 'style') continue; // inline style injection
    if (an === 'class' || an === 'lang' || an === 'title') {
      kept.push([an, a.v]);
    } else if (name === 'img' && an === 'alt') {
      kept.push(['alt', a.v]);
    } else if (name === 'a' && an === 'href') {
      if (isSafeAnchorHref(a.v)) kept.push(['href', a.v]);
    } else if (name === 'img' && an === 'src') {
      if (validateEndpointValue(a.v, 'permissive')) kept.push(['src', a.v]);
    }
  }
  return kept;
}

function renderHtmlNode(node) {
  if (node.name === '#root') return node.children.map(renderHtmlNode).join('');
  if (node.name === '#text') return escapeHtmlText(node.v);
  if (DANGEROUS_HTML_TAGS.has(node.name)) return ''; // whole hostile subtree
  if (!SAFE_HTML_TAGS.has(node.name)) {
    return node.children.map(renderHtmlNode).join(''); // unknown tag: unwrap, keep text
  }
  const attrs = filterHtmlAttrs(node.name, node.attrs);
  if (node.name === 'img') {
    if (!attrs.some(([k]) => k === 'src')) return ''; // img without valid endpoint is dropped
    const attrStr = attrs.map(([k, v]) => ` ${k}="${escapeHtmlAttr(v)}"`).join('');
    return `<img${attrStr}>`;
  }
  const attrStr = attrs.map(([k, v]) => ` ${k}="${escapeHtmlAttr(v)}"`).join('');
  const inner = node.children.map(renderHtmlNode).join('');
  return `<${node.name}${attrStr}>${inner}</${node.name}>`;
}

function cleanHtml(s) {
  const decoded = decodeEntitiesDeep(String(s));
  const tokens = tokenizeHtml(decoded);
  const tree = buildHtmlTree(tokens);
  return renderHtmlNode(tree);
}

/* ====================== panel CSS purification ====================== */

const SAFE_CSS_PROPS = new Set([
  'color', 'background-color', 'border-color', 'font-size', 'font-weight',
  'text-align', 'padding', 'margin', 'border-radius', 'line-height', 'opacity',
]);

const CSS_DANGER_RE = /(url\s*\(|image-set\s*\(|expression\s*\(|behavior|binding|@import|javascript\s*:|vbscript\s*:|data\s*:|file\s*:|https?\s*:|[\\<>{}@!`])/i;
const CSS_SAFE_VALUE_RE = /^[A-Za-z0-9\s#%.,()+\-*/_]+$/;

function unescapeCss(s) {
  return s
    .replace(/\\([0-9a-fA-F]{1,6})[ \t\n\r\f]?/g, (m, hex) => {
      try { return String.fromCodePoint(parseInt(hex, 16)); } catch { return m; }
    })
    .replace(/\\([\s\S])/g, '$1');
}

function cleanPadCss(raw) {
  let s = String(raw);
  s = s.replace(/\/\*[\s\S]*?\*\//g, ''); // strip balanced comments
  s = s.replace(/\/\*[\s\S]*$/g, ''); // unterminated comment to EOF
  s = unescapeCss(s); // restore backslash hex escapes before keyword filtering
  const kept = [];
  for (const chunk of s.split(';')) {
    const colon = chunk.indexOf(':');
    if (colon === -1) continue; // at-rules and rule wrappers have no declaration colon
    const prop = chunk.slice(0, colon).trim().toLowerCase();
    const val = chunk.slice(colon + 1).trim();
    if (!SAFE_CSS_PROPS.has(prop)) continue;
    if (!val || CSS_DANGER_RE.test(val) || !CSS_SAFE_VALUE_RE.test(val)) continue;
    kept.push(`${prop}: ${val}`);
  }
  return kept.join('; ');
}

/* ====================== policy field normalization ====================== */

const PAD_CLASS_WHITELIST = new Set(['ROOFTOP', 'HUB_CARGO', 'MEDICAL_PAD', 'EMERGENCY', 'SUBURBAN']);
const LINK_PROTO_WHITELIST = new Set(['5g-a-utm', 'v2x-direct', 'sat-backup']);

function cleanPadClasses(val, rem) {
  if (!Array.isArray(val)) return cleanNode(val, rem);
  const kept = [];
  const seen = new Set();
  for (const item of val) {
    if (typeof item !== 'string') { rem.classes++; continue; }
    const norm = item.trim().toUpperCase();
    if (!PAD_CLASS_WHITELIST.has(norm)) { rem.classes++; continue; }
    if (seen.has(norm)) continue; // 保序去重，重复合法项不记异常
    seen.add(norm);
    kept.push(norm);
  }
  return kept;
}

function cleanLinkProto(val, rem) {
  if (typeof val !== 'string') { rem.policies++; return undefined; }
  const norm = val.trim().toLowerCase();
  if (!LINK_PROTO_WHITELIST.has(norm)) { rem.policies++; return undefined; }
  return norm;
}

function cleanTowerHeaders(val, rem) {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return cleanNode(val, rem);
  const groups = new Map(); // lower-case name -> [[originalKey, value], ...]
  for (const [k, v] of Object.entries(val)) {
    if (PROTO_KEYS.has(k)) { rem.keys++; continue; } // 原型链保留键
    if (typeof v !== 'string' || /[\r\n\0]/.test(k) || /[\r\n\0]/.test(v)) {
      rem.headers++;
      continue;
    }
    const lk = k.toLowerCase();
    let list = groups.get(lk);
    if (!list) { list = []; groups.set(lk, list); }
    list.push([k, v]);
  }
  const out = {};
  for (const list of groups.values()) {
    if (list.length > 1) {
      rem.headers += list.length; // 大小写冲突：重名键全部剔除
      continue;
    }
    out[list[0][0]] = list[0][1];
  }
  return out;
}

function cleanNode(v, rem) {
  if (Array.isArray(v)) {
    const out = new Array(v.length);
    for (let i = 0; i < v.length; i++) out[i] = cleanNode(v[i], rem);
    return out;
  }
  if (v === null || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (PROTO_KEYS.has(k)) { rem.keys++; continue; }
    if (k === 'utmClearanceUrl') {
      if (validateEndpointValue(val, 'https-only')) out[k] = val;
      else rem.addresses++;
      continue;
    }
    if (k === 'corridorMapUrl' || k === 'padNoticeUrl') {
      if (validateEndpointValue(val, 'permissive')) out[k] = val;
      else rem.addresses++;
      continue;
    }
    if (k === 'padClasses') { out[k] = cleanPadClasses(val, rem); continue; }
    if (k === 'linkProto') {
      const normalized = cleanLinkProto(val, rem);
      if (normalized !== undefined) out[k] = normalized;
      continue;
    }
    if (k === 'towerHeaders') { out[k] = cleanTowerHeaders(val, rem); continue; }
    if (k === 'airspaceTipHtml' || k === 'padRuleHtml') {
      out[k] = typeof val === 'string' ? cleanHtml(val) : cleanNode(val, rem);
      continue;
    }
    if (k === 'padPanelCss') {
      out[k] = typeof val === 'string' ? cleanPadCss(val) : cleanNode(val, rem);
      continue;
    }
    out[k] = cleanNode(val, rem);
  }
  return out;
}

/* ====================== city sector topology ====================== */

function normalizePadCode(v) {
  if (typeof v !== 'string') return '';
  return v.trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function parseEdgeString(s) {
  const m = /^\s*(.+?)\s*(?:->|=>|→|⇒|—|–|>)\s*(.+?)\s*$/.exec(s);
  if (!m) return null;
  const a = normalizePadCode(m[1]);
  const b = normalizePadCode(m[2]);
  return a && b ? [a, b] : null;
}

const EDGE_FROM_KEYS = ['from', 'source', 'src', 'fromPad', 'fromPadCode', 'origin', 'start', 'a', 'padCode', 'code'];
const EDGE_TO_KEYS = ['to', 'target', 'dst', 'toPad', 'toPadCode', 'destination', 'end', 'b', 'handoffTo', 'handoff'];
const EDGE_TARGET_CONTAINERS = ['handoffPads', 'targets', 'handoffs', 'toPads', 'padHandoffs'];

function edgesFromHandoffObject(o) {
  const edges = [];
  if (!o || typeof o !== 'object') return edges;
  const fromKey = EDGE_FROM_KEYS.find((k) => typeof o[k] === 'string');
  const toKey = EDGE_TO_KEYS.find((k) => typeof o[k] === 'string');
  if (fromKey && toKey) {
    const a = normalizePadCode(o[fromKey]);
    const b = normalizePadCode(o[toKey]);
    if (a && b) edges.push([a, b]);
  }
  const containerKey = EDGE_TARGET_CONTAINERS.find((k) => o[k] != null);
  if (fromKey && containerKey) {
    const tv = o[containerKey];
    for (const t of Array.isArray(tv) ? tv : [tv]) {
      if (typeof t === 'string') {
        const pair = parseEdgeString(t);
        if (pair) edges.push([normalizePadCode(o[fromKey]), pair[1]]);
        else {
          const b = normalizePadCode(t);
          if (b) edges.push([normalizePadCode(o[fromKey]), b]);
        }
      } else if (t && typeof t === 'object') {
        for (const [a, b] of edgesFromHandoffObject(t)) {
          edges.push([normalizePadCode(o[fromKey]), b]);
        }
      }
    }
  }
  // A bare pad-reference object such as { padCode: 'PAD-A' } acts as a target.
  if (edges.length === 0) {
    const codeKey = ['padCode', 'code', 'id', 'name'].find((k) => typeof o[k] === 'string');
    if (codeKey) {
      const c = normalizePadCode(o[codeKey]);
      if (c) edges.push([null, c]); // null source => caller supplies default source
    }
  }
  return edges;
}

function addGraphEdge(adj, a, b) {
  const na = normalizePadCode(a);
  const nb = normalizePadCode(b);
  if (!na || !nb) return;
  if (!adj.has(na)) adj.set(na, new Set());
  adj.get(na).add(nb);
}

function collectHandoffContainer(container, defaultSources, adj) {
  if (container == null) return;
  if (typeof container === 'string') {
    const pair = parseEdgeString(container);
    if (pair) addGraphEdge(adj, pair[0], pair[1]);
    else for (const s of defaultSources) addGraphEdge(adj, s, container);
    return;
  }
  if (Array.isArray(container)) {
    for (const item of container) {
      if (typeof item === 'string') {
        const pair = parseEdgeString(item);
        if (pair) addGraphEdge(adj, pair[0], pair[1]);
        else for (const s of defaultSources) addGraphEdge(adj, s, item);
      } else if (item && typeof item === 'object') {
        const edges = edgesFromHandoffObject(item);
        for (const [a, b] of edges) {
          if (a) addGraphEdge(adj, a, b);
          else for (const s of defaultSources) addGraphEdge(adj, s, b);
        }
      }
    }
    return;
  }
  if (typeof container === 'object') {
    for (const [k, v] of Object.entries(container)) {
      const sources = [normalizePadCode(k)];
      for (const t of Array.isArray(v) ? v : [v]) {
        if (typeof t === 'string') {
          const pair = parseEdgeString(t);
          if (pair) addGraphEdge(adj, pair[0], pair[1]);
          else for (const s of sources) addGraphEdge(adj, s, t);
        } else if (t && typeof t === 'object') {
          for (const [a, b] of edgesFromHandoffObject(t)) {
            if (a) addGraphEdge(adj, a, b);
            else for (const s of sources) addGraphEdge(adj, s, b);
          }
        }
      }
    }
  }
}

// Enumerate every canonical simple directed cycle; each cycle is rotated so the
// lexicographically smallest node leads and carries the closing tail.
function enumerateSimpleCycles(nodeSet, adj) {
  const nodes = [...nodeSet].sort(cmpStr);
  const emitted = new Set();
  const cycles = [];
  for (const start of nodes) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (cur) => {
      const nbrs = adj.get(cur);
      if (!nbrs) return;
      const sortedNbrs = [...nbrs].sort(cmpStr);
      for (const nb of sortedNbrs) {
        if (nb === start) {
          const cycle = [...path, start];
          const key = cycle.join('\u0000');
          if (!emitted.has(key)) { emitted.add(key); cycles.push(cycle); }
        } else if (!onPath.has(nb) && cmpStr(nb, start) >= 0) {
          onPath.add(nb);
          path.push(nb);
          dfs(nb);
          path.pop();
          onPath.delete(nb);
        }
      }
    };
    dfs(start);
  }
  cycles.sort((x, y) => {
    const len = Math.max(x.length, y.length);
    for (let i = 0; i < len; i++) {
      const c = cmpStr(x[i] ?? '', y[i] ?? '');
      if (c !== 0) return c;
    }
    return x.length - y.length;
  });
  return cycles;
}

function buildTopology(config) {
  const sectors = new Map();
  const vertiports = config && Array.isArray(config.vertiports) ? config.vertiports : [];
  vertiports.forEach((vp, idx) => {
    if (!vp || typeof vp !== 'object') return;
    const sector = typeof vp.citySector === 'string' ? vp.citySector : (vp.citySector === undefined || vp.citySector === null ? '' : String(vp.citySector));
    let sec = sectors.get(sector);
    if (!sec) {
      sec = { pads: new Map(), adj: new Map() };
      sectors.set(sector, sec);
    }
    const vpId = typeof vp.id === 'string' && vp.id.trim() !== '' ? vp.id : `#${idx}`;
    const pads = Array.isArray(vp.pads) ? vp.pads : [];
    const ownCodes = [];
    const ownSet = new Set();
    for (const p of pads) {
      const rawCode = p && typeof p === 'object' ? p.padCode : p;
      const code = normalizePadCode(rawCode);
      if (!code) continue;
      if (!ownSet.has(code)) { ownSet.add(code); ownCodes.push(code); }
      let rec = sec.pads.get(code);
      if (!rec) { rec = { count: 0, vertiports: new Set() }; sec.pads.set(code, rec); }
      rec.count++;
      rec.vertiports.add(vpId);
      // pad-level handoff relations
      if (p && typeof p === 'object' && p.handoffPads != null) {
        collectHandoffContainer(p.handoffPads, [code], sec.adj);
      }
    }
    if (vp.handoffPads != null) {
      collectHandoffContainer(vp.handoffPads, ownCodes, sec.adj);
    }
  });

  const duplicate_pads = [];
  for (const sector of [...sectors.keys()].sort(cmpStr)) {
    const sec = sectors.get(sector);
    for (const [code, rec] of sec.pads) {
      if (rec.count >= 2) {
        duplicate_pads.push({ citySector: sector, padCode: code, vertiports: [...rec.vertiports].sort(cmpStr) });
      }
    }
  }
  duplicate_pads.sort((a, b) => cmpStr(a.citySector, b.citySector) || cmpStr(a.padCode, b.padCode));

  const corridor_cycles = [];
  for (const sector of [...sectors.keys()].sort(cmpStr)) {
    const sec = sectors.get(sector);
    const nodeSet = new Set(sec.pads.keys());
    for (const [a, nbrs] of sec.adj) {
      nodeSet.add(a);
      for (const b of nbrs) nodeSet.add(b);
    }
    const cycles = enumerateSimpleCycles(nodeSet, sec.adj);
    for (const cycle of cycles) corridor_cycles.push({ citySector: sector, cycle });
  }
  corridor_cycles.sort((x, y) => {
    const tx = [x.citySector, ...x.cycle];
    const ty = [y.citySector, ...y.cycle];
    const len = Math.max(tx.length, ty.length);
    for (let i = 0; i < len; i++) {
      const c = cmpStr(tx[i] ?? '', ty[i] ?? '');
      if (c !== 0) return c;
    }
    return tx.length - ty.length;
  });
  return { duplicate_pads, corridor_cycles };
}

export function cleanVertiports(val) {
  const removed = { addresses: 0, classes: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanNode(val, removed);
  const { duplicate_pads, corridor_cycles } = buildTopology(config);
  return { ok: true, config, removed, duplicate_pads, corridor_cycles };
}

/* ====================== dist package audit ====================== */

function walkFiles(root) {
  const out = [];
  const walk = (dir) => {
    let ents;
    try {
      ents = readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const ent of ents) {
      const full = join(dir, ent.name);
      if (ent.isDirectory()) {
        walk(full);
      } else if (ent.isFile() || ent.isSymbolicLink()) {
        out.push(relative(root, full).split(sep).join('/'));
      }
    }
  };
  walk(root);
  return out;
}

function resolveRootPath(root, p) {
  const abs = isAbsolute(p) ? resolve(p) : resolve(root, p);
  const rel = relative(root, abs);
  const inside = rel === '' || (!rel.startsWith('..' + sep) && rel !== '..' && !isAbsolute(rel));
  return { abs, rel: rel.split(sep).join('/'), inside };
}

const SUPPORTED_SRI = new Set(['sha256', 'sha384', 'sha512']);
const SRI_DIGEST_LEN = { sha256: 32, sha384: 48, sha512: 64 };
const STANDARD_B64_RE = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;

function isStandardBase64(s) {
  if (!STANDARD_B64_RE.test(s)) return false;
  const dec = Buffer.from(s, 'base64');
  return dec.toString('base64') === s;
}

function checkIntegrity(chunk, path, abs, integrity, issues) {
  if (integrity === null || integrity === undefined || integrity === '') {
    issues.push({ chunk, path, reason: 'missing' });
    return;
  }
  const decls = Array.isArray(integrity) ? integrity.map(String) : String(integrity).split(/\s+/).filter(Boolean);
  let buf;
  try {
    buf = readFileSync(abs);
  } catch {
    return; // caller already confirmed existence; never double report as SRI
  }
  for (const decl of decls) {
    const dash = decl.indexOf('-');
    if (dash <= 0) {
      issues.push({ chunk, path, reason: 'malformed' });
      continue;
    }
    const alg = decl.slice(0, dash).toLowerCase();
    const b64 = decl.slice(dash + 1);
    if (!SUPPORTED_SRI.has(alg)) {
      issues.push({ chunk, path, reason: 'weak_algorithm' });
      continue;
    }
    if (!isStandardBase64(b64)) {
      issues.push({ chunk, path, reason: 'malformed' });
      continue;
    }
    let digest;
    try {
      digest = Buffer.from(b64, 'base64');
    } catch {
      issues.push({ chunk, path, reason: 'malformed' });
      continue;
    }
    if (digest.length !== SRI_DIGEST_LEN[alg]) {
      issues.push({ chunk, path, reason: 'malformed' });
      continue;
    }
    const actual = createHash(alg).update(buf).digest();
    if (!bytesEqual(actual, digest)) issues.push({ chunk, path, reason: 'mismatch' });
  }
}

function buildModuleCycles(manifest, root) {
  const chunks = manifest && manifest.chunks && typeof manifest.chunks === 'object' ? manifest.chunks : {};
  const ids = Object.keys(chunks);
  const byFileRel = new Map();
  const byBase = new Map();
  for (const id of ids) {
    const spec = chunks[id];
    if (spec && typeof spec.file === 'string') {
      const r = resolveRootPath(root, spec.file);
      if (r.inside) {
        byFileRel.set(r.rel, id);
        const base = r.rel.split('/').pop().replace(/\.(mjs|cjs|js)$/i, '');
        byBase.set(base, id);
      }
    }
  }
  const adj = new Map(ids.map((id) => [id, new Set()]));
  const extraNodes = new Set();
  const resolveImportTarget = (id, raw) => {
    if (Object.prototype.hasOwnProperty.call(chunks, raw)) return raw;
    let r = resolveRootPath(root, raw);
    if (r.inside && byFileRel.has(r.rel)) return byFileRel.get(r.rel);
    const spec = chunks[id];
    if (spec && typeof spec.file === 'string') {
      const cf = resolveRootPath(root, spec.file);
      if (cf.inside) {
        const abs = resolve(dirname(cf.abs), raw);
        const rel = relative(root, abs).split(sep).join('/');
        if (byFileRel.has(rel)) return byFileRel.get(rel);
      }
    }
    const base = raw.split('/').pop().replace(/\.(mjs|cjs|js)$/i, '');
    if (byBase.has(base)) return byBase.get(base);
    return null;
  };
  for (const id of ids) {
    const spec = chunks[id] || {};
    let imps = spec.imports;
    if (imps === null || imps === undefined) continue;
    if (typeof imps === 'string') imps = [imps];
    if (!Array.isArray(imps)) continue;
    for (const rawItem of imps) {
      if (typeof rawItem !== 'string') continue;
      const ref = rawItem.trim();
      if (!ref) continue;
      const target = resolveImportTarget(id, ref);
      if (target) {
        adj.get(id).add(target);
      } else {
        extraNodes.add(ref);
        if (!adj.has(ref)) adj.set(ref, new Set());
        adj.get(id).add(ref);
      }
    }
  }
  const nodeSet = new Set([...ids, ...extraNodes]);
  return enumerateSimpleCycles(nodeSet, adj);
}

/* ---------------- SourceMap v3 engine ---------------- */

const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map([...VLQ_ALPHABET].map((c, i) => [c, i]));

function decodeVlqAt(str, pos) {
  let result = 0;
  let shift = 0;
  let digit;
  let continuation;
  do {
    if (pos >= str.length) throw new Error('vlq end');
    digit = VLQ_VALUE.get(str.charAt(pos++));
    if (digit === undefined) throw new Error('vlq char');
    continuation = digit & 32;
    result += (digit & 31) << shift;
    shift += 5;
  } while (continuation);
  const negative = result & 1;
  result >>= 1;
  return { value: negative ? -result : result, pos };
}

// Decode mappings into per generated-line segment lists with standard delta
// accumulation (generated column resets per line; source/original deltas persist).
function decodeMappings(mappings) {
  const lines = String(mappings == null ? '' : mappings).split(';');
  const byLine = new Map();
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  let nameIndex = 0;
  lines.forEach((line, li) => {
    const genLine = li + 1;
    const segs = [];
    let genCol = 0;
    if (line.length > 0) {
      for (const segStr of line.split(',')) {
        if (!segStr) continue;
        try {
          let p = 0;
          const g = decodeVlqAt(segStr, p);
          p = g.pos;
          genCol += g.value;
          const seg = { gc: genCol };
          if (p < segStr.length) {
            const s = decodeVlqAt(segStr, p); p = s.pos; sourceIndex += s.value; seg.si = sourceIndex;
            const ol = decodeVlqAt(segStr, p); p = ol.pos; originalLine += ol.value; seg.ol = originalLine;
            const oc = decodeVlqAt(segStr, p); p = oc.pos; originalColumn += oc.value; seg.oc = originalColumn;
            if (p < segStr.length) {
              const ni = decodeVlqAt(segStr, p); p = ni.pos; nameIndex += ni.value; seg.ni = nameIndex;
            }
          }
          segs.push(seg);
        } catch {
          // isolate a corrupt segment / line
        }
      }
    }
    byLine.set(genLine, segs);
  });
  return byLine;
}

function querySegments(byLine, genLine1, genCol0) {
  const segs = byLine.get(genLine1);
  if (!segs) return null;
  let best = null;
  for (const s of segs) {
    if (s.gc <= genCol0 && (!best || s.gc > best.gc)) best = s;
  }
  return best;
}

function normalizeLogicalSource(sourceRoot, source) {
  if (source === null || source === undefined) return null;
  const src = String(source);
  if (/^[a-z][a-z0-9+.-]*:/i.test(src)) return src; // absolute URI (webpack:// etc.)
  const root = typeof sourceRoot === 'string' ? sourceRoot : '';
  if (!root) return src.split('/').filter((part, i, arr) => i === 0 || part !== '').join('/').replace(/\/{2,}/g, '/');
  const combined = root.replace(/\/+$/, '') + '/' + src;
  const leading = combined.startsWith('/') ? '/' : '';
  const parts = combined.split('/');
  const out = [];
  for (const part of parts) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (out.length && out[out.length - 1] !== '..') out.pop();
      else if (!leading) out.push('..');
    } else {
      out.push(part);
    }
  }
  return leading + out.join('/');
}

function parseDataUriMap(url) {
  const m = /^data:([\s\S]*?),([\s\S]*)$/.exec(url);
  if (!m) return null;
  const meta = m[1] || '';
  const payload = m[2];
  let text;
  if (/;base64/i.test(meta)) {
    try { text = Buffer.from(payload, 'base64').toString('utf8'); } catch { return null; }
  } else {
    try { text = decodeURIComponent(payload); } catch { text = payload; }
  }
  try { return JSON.parse(text); } catch { return null; }
}

function createSourceMapResolver() {
  const cache = new Map();

  function compileMapObject(obj, baseDir, stack) {
    if (!obj || typeof obj !== 'object') return null;
    if (Array.isArray(obj.sections) && obj.sections.length > 0) {
      const sections = [];
      for (const sec of obj.sections) {
        try {
          if (!sec || typeof sec !== 'object') continue;
          let sub = null;
          if (sec.map && typeof sec.map === 'object') {
            sub = compileMapObject(sec.map, baseDir, stack);
          } else if (typeof sec.url === 'string' && sec.url) {
            sub = loadExternalMap(sec.url, baseDir, stack);
          }
          if (sub) {
            sections.push({
              offLine: sec.offset && Number.isInteger(sec.offset.line) ? sec.offset.line : 0,
              offCol: sec.offset && Number.isInteger(sec.offset.column) ? sec.offset.column : 0,
              map: sub,
            });
          }
        } catch {
          // isolate a corrupt section
        }
      }
      return { kind: 'sections', sections };
    }
    if (obj.mappings === undefined && obj.version !== 3) return null;
    return {
      kind: 'full',
      sources: Array.isArray(obj.sources) ? obj.sources : [],
      sourcesContent: Array.isArray(obj.sourcesContent) ? obj.sourcesContent : null,
      sourceRoot: typeof obj.sourceRoot === 'string' ? obj.sourceRoot : '',
      lines: decodeMappings(obj.mappings),
    };
  }

  function loadExternalMap(url, baseDir, stack) {
    let u = url;
    if (u.startsWith('file://')) {
      try { u = decodeURIComponent(u.slice(7)); } catch { u = u.slice(7); }
    }
    const abs = isAbsolute(u) ? resolve(u) : resolve(baseDir, u);
    if (stack.has(abs)) return null; // cyclic external link guard
    if (cache.has(abs)) return cache.get(abs);
    stack.add(abs);
    let text;
    try {
      text = readFileSync(abs, 'utf8');
    } catch {
      stack.delete(abs);
      return null;
    }
    let obj;
    try {
      obj = JSON.parse(text);
    } catch {
      stack.delete(abs);
      return null;
    }
    const compiled = compileMapObject(obj, dirname(abs), stack);
    stack.delete(abs);
    cache.set(abs, compiled);
    return compiled;
  }

  function queryCompiled(compiled, genLine1, genCol0) {
    if (!compiled) return null;
    if (compiled.kind === 'full') {
      const seg = querySegments(compiled.lines, genLine1, genCol0);
      if (!seg || seg.si === undefined || seg.si < 0) return null;
      return { map: compiled, seg };
    }
    const gl0 = genLine1 - 1;
    let chosen = null;
    for (const sec of compiled.sections) {
      const ge = sec.offLine < gl0 || (sec.offLine === gl0 && sec.offCol <= genCol0);
      if (ge && (!chosen || sec.offLine > chosen.offLine || (sec.offLine === chosen.offLine && sec.offCol > chosen.offCol))) {
        chosen = sec;
      }
    }
    if (!chosen) return null;
    const subLine1 = genLine1 - chosen.offLine;
    const subCol0 = chosen.offLine === gl0 ? genCol0 - chosen.offCol : genCol0;
    return queryCompiled(chosen.map, subLine1, subCol0);
  }

  function resolveDirective(directiveUrl, scriptAbs) {
    if (!directiveUrl) return null;
    if (directiveUrl.startsWith('data:')) {
      const obj = parseDataUriMap(directiveUrl);
      return obj ? compileMapObject(obj, dirname(scriptAbs), new Set()) : null;
    }
    return loadExternalMap(directiveUrl, dirname(scriptAbs), new Set());
  }

  return { resolveDirective, queryCompiled };
}

const SOURCEMAP_LINE_RE = /\/\/[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\r\n]*)/g;
const SOURCEMAP_BLOCK_RE = /\/\*[ \t]*[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^*]*?)\*\//g;

function findSourceMapDirectives(text) {
  const urls = [];
  let m;
  SOURCEMAP_LINE_RE.lastIndex = 0;
  while ((m = SOURCEMAP_LINE_RE.exec(text))) {
    const u = m[1].trim().replace(/\*\/\s*$/, '').trim();
    if (u) urls.push({ url: u, index: m.index });
  }
  SOURCEMAP_BLOCK_RE.lastIndex = 0;
  while ((m = SOURCEMAP_BLOCK_RE.exec(text))) {
    const u = m[1].trim();
    if (u) urls.push({ url: u, index: m.index });
  }
  urls.sort((a, b) => a.index - b.index);
  return urls;
}

function offsetToLineColumn(text, index) {
  let line = 1;
  let lastNewline = -1;
  for (let i = 0; i < index; i++) {
    if (text.charCodeAt(i) === 10) { line++; lastNewline = i; }
  }
  return { line, column: index - lastNewline }; // 1-based column
}

const SECRET_PATTERN = '\\bVERT_SEC_[A-Z\\d]{16,}\\b';

function scanScriptCredentials(refPath, absPath, text, resolver) {
  const records = [];
  const directives = findSourceMapDirectives(text);
  let compiled = null;
  // Last VALID directive wins; a corrupt later directive falls back to earlier ones.
  for (let i = directives.length - 1; i >= 0; i--) {
    try {
      const c = resolver.resolveDirective(directives[i].url, absPath);
      if (c) { compiled = c; break; }
    } catch {
      // local map damage: try the previous directive
    }
  }
  const secretRe = new RegExp(SECRET_PATTERN, 'g');
  let match;
  while ((match = secretRe.exec(text)) !== null) {
    const secret = match[0];
    const { line, column } = offsetToLineColumn(text, match.index);
    let source = null;
    let sourceLine = null;
    let sourceColumn = null;
    let confirmed = false;
    if (compiled) {
      try {
        const hit = resolver.queryCompiled(compiled, line, column - 1);
        if (hit) {
          const { map, seg } = hit;
          const srcName = map.sources[seg.si] !== undefined ? map.sources[seg.si] : null;
          source = normalizeLogicalSource(map.sourceRoot, srcName);
          sourceLine = seg.ol + 1;
          sourceColumn = seg.oc + 1;
          if (map.sourcesContent && typeof map.sourcesContent[seg.si] === 'string') {
            const contentLines = map.sourcesContent[seg.si].split(/\r\n|\n|\r/);
            const originalLineText = contentLines[sourceLine - 1];
            if (typeof originalLineText === 'string' && originalLineText.includes(secret)) confirmed = true;
          }
        }
      } catch {
        // mapping failure leaves coordinates null and confirmed false
      }
    }
    records.push({ file: refPath, line, column, source, source_line: sourceLine, source_column: sourceColumn, confirmed });
  }
  return records;
}

export function auditVertiportDist(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'vertiport-ui-manifest.json'), 'utf8'));
  const chunks = manifest && manifest.chunks && typeof manifest.chunks === 'object' ? manifest.chunks : {};

  const allFiles = walkFiles(root).sort(cmpStr);
  const referenced = new Set(['vertiport-ui-manifest.json']);
  const brokenMap = new Map();
  const sriIssues = [];
  const scriptScans = [];
  const resolver = createSourceMapResolver();

  const addBroken = (chunk, path) => {
    const key = chunk + '\u0000' + path;
    if (!brokenMap.has(key)) brokenMap.set(key, { chunk, path });
  };

  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || typeof spec !== 'object') continue;
    const refs = [];
    if (typeof spec.file === 'string') refs.push({ role: 'file', path: spec.file });
    if (spec.assets !== undefined && spec.assets !== null) {
      let assets;
      if (Array.isArray(spec.assets)) assets = spec.assets;
      else if (typeof spec.assets === 'string') assets = [spec.assets];
      else if (typeof spec.assets === 'object') assets = Object.values(spec.assets);
      else assets = [];
      for (const a of assets) if (typeof a === 'string') refs.push({ role: 'asset', path: a });
    }
    for (const ref of refs) {
      const r = resolveRootPath(root, ref.path);
      if (!r.inside) { addBroken(id, ref.path); continue; }
      let exists = false;
      try { exists = existsSync(r.abs); } catch { exists = false; }
      if (!exists) { addBroken(id, ref.path); continue; } // missing -> broken only
      referenced.add(r.rel);
      if (ref.role === 'file') {
        checkIntegrity(id, ref.path, r.abs, spec.integrity, sriIssues);
      }
      if (/\.(mjs|cjs|js)$/i.test(r.rel)) {
        scriptScans.push({ refPath: ref.path, abs: r.abs, rel: r.rel });
      }
    }
  }

  const broken_refs = [...brokenMap.values()].sort(
    (a, b) => cmpStr(a.path, b.path) || cmpStr(a.chunk, b.chunk),
  );
  const orphan_assets = allFiles
    .filter((rel) => rel !== 'vertiport-ui-manifest.json' && !rel.endsWith('.map') && !referenced.has(rel))
    .sort(cmpStr);
  const module_cycles = buildModuleCycles(manifest, root);

  scriptScans.sort((a, b) => cmpStr(a.rel, b.rel));
  const credential_locations = [];
  for (const sc of scriptScans) {
    let text;
    try { text = readFileSync(sc.abs, 'utf8'); } catch { continue; }
    if (!new RegExp(SECRET_PATTERN).test(text)) continue;
    const records = scanScriptCredentials(sc.refPath, sc.abs, text, resolver);
    credential_locations.push(...records);
  }

  return { ok: true, orphan_assets, broken_refs, sri_issues: sriIssues, module_cycles, credential_locations };
}

export function benchmark(cfgPath, distDir) {
  const src = JSON.parse(readFileSync(cfgPath, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanVertiports(src);
  const a = auditVertiportDist(distDir);
  const seconds = Number(process.hrtime.bigint() - t0) / 1e9;
  const maxRss = process.resourceUsage().maxRSS;
  // macOS rusage.ru_maxrss is in bytes; Linux reports kilobytes.
  const rssBytes = process.platform === 'darwin' ? maxRss : maxRss * 1024;
  return {
    ok: true,
    vertiports: (c.config.vertiports || []).length,
    removed: c.removed,
    duplicate_pads: c.duplicate_pads.length,
    corridor_cycles: c.corridor_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds,
    rss_bytes: rssBytes,
  };
}

function main(argv) {
  const [cmd, a, b] = argv;
  if (cmd === 'clean') return cleanVertiports(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditVertiportDist(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node vertiguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

const invokedDirectly = process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href;
if (invokedDirectly) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
