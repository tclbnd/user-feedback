import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, resolve, relative, sep } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';

const MANIFEST_NAME = 'cockpit-app-manifest.json';
const CAP_ALLOWED = new Set(['NAV', 'MEDIA', 'CLIMATE', 'VOICE', 'PARKING']);
const ALG_ALLOWED = new Set(['ed25519', 'es256', 'rsa-pss-sha256']);
const DANGER_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const HTTP_TOKEN_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const CONTROL_RE = /[\x00-\x1f\x7f]/;

const shaStrength = { sha256: 1, sha384: 2, sha512: 3 };

function cmpStringArray(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return a.length - b.length;
}

function deepDecodePercent(s, rounds = 12) {
  let cur = s;
  for (let i = 0; i < rounds; i++) {
    if (!/%[0-9a-fA-F]{2}/.test(cur)) break;
    const prev = cur;
    try {
      cur = decodeURIComponent(cur);
    } catch {
      cur = cur.replace(/%([0-9a-fA-F]{2})/g, (_m, h) => String.fromCharCode(parseInt(h, 16)));
    }
    if (cur === prev) break;
  }
  return cur;
}

// ---------- IP literal classification (offline, no DNS) ----------

function parseIpv4Label(text) {
  if (/^0x[0-9a-fA-F]+$/.test(text)) return parseInt(text.slice(2), 16);
  if (/^0[0-7]+$/.test(text) && text.length > 1) return parseInt(text, 8);
  if (/^[0-9]+$/.test(text)) return parseInt(text, 10);
  return null;
}

function parseIpv4Literal(host) {
  const labels = host.split('.');
  const canonicalQuad = labels.length === 4 && labels.every((l) => /^(0|[1-9][0-9]*)$/.test(l) && Number(l) <= 255);
  let value = 0;
  let obfuscated = !canonicalQuad;
  if (labels.length === 4) {
    const nums = labels.map(parseIpv4Label);
    if (nums.some((n) => n === null || n < 0 || n > 255)) return null;
    value = (nums[0] * 16777216 + nums[1] * 65536 + nums[2] * 256 + nums[3]) >>> 0;
  } else if (labels.length === 3) {
    const a = parseIpv4Label(labels[0]); const b = parseIpv4Label(labels[1]); const c = parseIpv4Label(labels[2]);
    if (a === null || b === null || c === null || a > 255 || b > 255 || c > 65535) return null;
    value = (a * 16777216 + b * 65536 + c) >>> 0;
  } else if (labels.length === 2) {
    const a = parseIpv4Label(labels[0]); const b = parseIpv4Label(labels[1]);
    if (a === null || b === null || a > 255 || b > 16777215) return null;
    value = (a * 16777216 + b) >>> 0;
  } else if (labels.length === 1) {
    const n = parseIpv4Label(labels[0]);
    if (n === null || n > 0xffffffff) return null;
    value = n >>> 0;
  } else {
    return null;
  }
  return { value, obfuscated };
}

function isPublicIpv4(v) {
  if (v < 0x01000000) return false; // 0.0.0.0/8
  if (v >= 0x0a000000 && v <= 0x0affffff) return false; // 10/8
  if (v >= 0x64400000 && v <= 0x647fffff) return false; // 100.64/10 CGNAT
  if (v >= 0x7f000000 && v <= 0x7fffffff) return false; // 127/8 loopback
  if (v >= 0xa9fe0000 && v <= 0xa9feffff) return false; // 169.254/16 link-local
  if (v >= 0xac100000 && v <= 0xac1fffff) return false; // 172.16/12
  if (v >= 0xc0000000 && v <= 0xc00000ff) return false; // 192.0.0/24
  if (v >= 0xc0020000 && v <= 0xc002ffff) return false; // 192.0.2/24 TEST-NET-1
  if (v >= 0xc0586300 && v <= 0xc05863ff) return false; // 192.88.99/24 6to4 relay
  if (v >= 0xc0a80000 && v <= 0xc0a8ffff) return false; // 192.168/16
  if (v >= 0xc6120000 && v <= 0xc613ffff) return false; // 198.18/15 benchmark
  if (v >= 0xc6336400 && v <= 0xc63364ff) return false; // 198.51.100/24
  if (v >= 0xcb007100 && v <= 0xcb0071ff) return false; // 203.0.113/24
  if (v >= 0xe0000000 && v <= 0xefffffff) return false; // 224/4 multicast
  if (v >= 0xf0000000) return false; // 240/4 reserved + broadcast
  return true;
}

function expandIpv6(raw) {
  let s = raw;
  const v4tail = /^(.*:)(\d{1,3}(?:\.\d{1,3}){3})$/.exec(s);
  if (v4tail) {
    const v4 = parseIpv4Literal(v4tail[2]);
    if (!v4) return null;
    const hi = (v4.value >>> 16) & 0xffff;
    const lo = v4.value & 0xffff;
    s = v4tail[1] + hi.toString(16) + ':' + lo.toString(16);
  }
  let groups;
  const dbl = s.split('::');
  if (dbl.length === 2) {
    const left = dbl[0] ? dbl[0].split(':') : [];
    const right = dbl[1] ? dbl[1].split(':') : [];
    const missing = 8 - left.length - right.length;
    if (missing < 0) return null;
    groups = [...left, ...new Array(missing).fill('0'), ...right];
  } else if (dbl.length === 1) {
    groups = s ? s.split(':') : [];
  } else {
    return null;
  }
  if (groups.length !== 8) return null;
  const nums = [];
  for (const g of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
    nums.push(parseInt(g, 16));
  }
  return nums;
}

function classifyIpv6(rawInsideBrackets) {
  const nums = expandIpv6(rawInsideBrackets);
  if (!nums) return { public: false, obfuscated: false };
  const low32 = (nums[6] * 65536 + nums[7]) >>> 0;
  if (nums.every((n) => n === 0)) return { public: false }; // ::
  if (nums.slice(0, 7).every((n) => n === 0) && nums[7] === 1) return { public: false }; // ::1
  if ((nums[0] & 0xffc0) === 0xfe80) return { public: false }; // fe80::/10
  if ((nums[0] & 0xfe00) === 0xfc00) return { public: false }; // fc00::/7
  // IPv4-mapped ::ffff:a.b.c.d
  if (nums[0] === 0 && nums[1] === 0 && nums[2] === 0 && nums[3] === 0 && nums[4] === 0 && nums[5] === 0xffff) {
    return { public: isPublicIpv4(low32) };
  }
  // IPv4-translated ::ffff:0:a.b.c.d
  if (nums[0] === 0 && nums[1] === 0 && nums[2] === 0 && nums[3] === 0 && nums[4] === 0xffff && nums[5] === 0) {
    return { public: isPublicIpv4(low32) };
  }
  // NAT64 well-known 64:ff9b::/96
  if (nums[0] === 0x0064 && nums[1] === 0xff9b) return { public: isPublicIpv4(low32) };
  // 6to4 2002::/16, embedded IPv4 in groups 2-3
  if (nums[0] === 0x2002) return { public: isPublicIpv4((nums[1] * 65536 + nums[2]) >>> 0) };
  // Teredo 2001:0000::/32
  if (nums[0] === 0x2001 && nums[1] === 0x0000) {
    const server = (nums[2] * 65536 + nums[3]) >>> 0;
    const client = ((nums[6] * 65536 + nums[7]) ^ 0xffffffff) >>> 0;
    return { public: isPublicIpv4(server) && isPublicIpv4(client) };
  }
  return { public: true };
}

function classifyHostRaw(hostRaw) {
  if (hostRaw.startsWith('[')) {
    const inner = hostRaw.slice(1, hostRaw.indexOf(']'));
    return classifyIpv6(inner);
  }
  if (/^[0-9a-fA-FxX.:]+$/.test(hostRaw) && /[0-9]/.test(hostRaw)) {
    const v4 = parseIpv4Literal(hostRaw);
    if (v4) return { public: isPublicIpv4(v4.value), obfuscated: v4.obfuscated };
    return { public: false }; // numeric-ish but unparseable literal
  }
  const h = hostRaw.toLowerCase().replace(/\.$/, '');
  if (h === 'localhost' || h.endsWith('.localhost')) return { public: false };
  return { public: true };
}

function pathHasTraversal(rawPath) {
  const decoded = deepDecodePercent(rawPath);
  if (decoded.includes('\\')) return true;
  return decoded.split('/').some((seg) => seg === '..');
}

// mode: 'realtime' -> https/wss only; 'card' -> https or single-slash site path
export function isSafeAddress(raw, mode) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (CONTROL_RE.test(raw) || raw.includes('\\')) return false;
  if (raw.startsWith('/')) {
    if (raw.startsWith('//')) return false; // protocol-relative pseudo path
    if (mode === 'realtime') return false;
    const cut = raw.search(/[?#]/);
    const p = cut === -1 ? raw : raw.slice(0, cut);
    return !pathHasTraversal(p);
  }
  const schemeMatch = /^([a-zA-Z][a-zA-Z0-9+.-]*):/.exec(raw);
  if (!schemeMatch) return false;
  const scheme = schemeMatch[1].toLowerCase();
  const allowed = mode === 'realtime' ? new Set(['https', 'wss']) : new Set(['https']);
  if (!allowed.has(scheme)) return false;
  let u;
  try {
    u = new URL(raw);
  } catch {
    return false;
  }
  if (u.protocol !== `${scheme}:` || !u.host) return false;
  if (u.username !== '' || u.password !== '') return false;
  const rest = raw.slice(schemeMatch[0].length);
  let authority = '';
  let rawPath = '';
  if (rest.startsWith('//')) {
    const body = rest.slice(2);
    const authEnd = body.search(/[/?#]/);
    authority = authEnd === -1 ? body : body.slice(0, authEnd);
    const slash = body.indexOf('/');
    if (slash !== -1) {
      const afterSlash = body.slice(slash);
      const qf = afterSlash.search(/[?#]/);
      rawPath = qf === -1 ? afterSlash : afterSlash.slice(0, qf);
    }
  } else {
    authority = u.host;
    rawPath = u.pathname;
  }
  if (authority.includes('@')) return false; // any userinfo marker
  let hostPart = authority;
  if (hostPart.startsWith('[')) {
    const close = hostPart.indexOf(']');
    if (close === -1) return false;
    hostPart = hostPart.slice(0, close + 1);
  } else {
    hostPart = hostPart.split(':')[0];
  }
  const hostInfo = classifyHostRaw(hostPart);
  if (!hostInfo.public || hostInfo.obfuscated) return false;
  if (pathHasTraversal(rawPath)) return false;
  return true;
}

// ---------- entity / CSS-escape decoding ----------

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©', reg: '®',
  trade: '™', hellip: '…', mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’', ldquo: '“',
  rdquo: '”', laquo: '«', raquo: '»', middot: '·', deg: '°', plusmn: '±', times: '×',
  divide: '÷', sect: '§', para: '¶', micro: 'µ', frac12: '½', frac14: '¼', frac34: '¾',
  euro: '€', pound: '£', yen: '¥', cent: '¢', dagger: '†', Dagger: '‡', bull: '•',
  ensp: ' ', emsp: ' ', thinsp: ' ', zwnj: '‌', zwj: '‍', lrm: '‎', rlm: '‏',
  colon: ':', sol: '/', equals: '=', semicolon: ';', excl: '!', quest: '?', hash: '#',
  at: '@', bsol: '\\', lcurly: '{', rcurly: '}', lparen: '(', rparen: ')',
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#[0-9]+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]{1,31})(;?)/g, (m, body, semi) => {
    if (body[0] === '#') {
      const hex = body[1] === 'x' || body[1] === 'X';
      const cp = parseInt(hex ? body.slice(2) : body.slice(1), hex ? 16 : 10);
      if (Number.isFinite(cp) && cp >= 0 && cp <= 0x10ffff) {
        try { return String.fromCodePoint(cp); } catch { return m; }
      }
      return m;
    }
    if (semi === ';' && Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, body)) return NAMED_ENTITIES[body];
    return m;
  });
}

function decodeEntitiesDeep(s) {
  let cur = typeof s === 'string' ? s : '';
  for (let i = 0; i < 8; i++) {
    if (!/&(?:#|[a-zA-Z])/.test(cur)) break;
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function cssUnescape(s) {
  return s.replace(/\\([0-9a-fA-F]{1,6})(?:[ \t\r\n\f]?)|\\([\s\S])/g, (m, hex, plain) => {
    if (hex !== undefined) {
      const cp = parseInt(hex, 16);
      try { return String.fromCodePoint(cp); } catch { return m; }
    }
    return plain;
  });
}

function escapeText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeAttr(s) {
  return escapeText(s).replace(/"/g, '&quot;');
}

// ---------- HTML fragment sanitizer ----------

const HTML_WHITELIST = new Set(['a', 'b', 'br', 'code', 'div', 'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'i', 'img', 'li', 'ol', 'p', 'small', 'span', 'strong', 'u', 'ul']);
const HTML_VOID = new Set(['br', 'img']);
const HTML_GLOBAL_ATTRS = new Set(['class', 'title', 'aria-label']);
const HTML_DROP_TAGS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'link', 'meta', 'base', 'title',
  'head', 'body', 'html', 'svg', 'math', 'template', 'noscript', 'noframes', 'noembed',
  'frame', 'frameset', 'form', 'input', 'button', 'textarea', 'select', 'option', 'optgroup',
  'label', 'fieldset', 'legend', 'details', 'dialog', 'portal', 'slot', 'audio', 'video', 'source', 'track',
]);

function parseTagAttributes(s) {
  const attrs = [];
  let i = 0;
  while (i < s.length) {
    while (i < s.length && /\s/.test(s[i])) i++;
    if (i >= s.length) break;
    let name = '';
    while (i < s.length && !/[\s=/>]/.test(s[i])) { name += s[i]; i++; }
    if (!name) { i++; continue; }
    let value = null;
    while (i < s.length && /\s/.test(s[i])) i++;
    if (s[i] === '=') {
      i++;
      while (i < s.length && /\s/.test(s[i])) i++;
      if (s[i] === '"' || s[i] === "'") {
        const q = s[i]; i++;
        let v = '';
        while (i < s.length && s[i] !== q) { v += s[i]; i++; }
        if (s[i] === q) i++;
        value = v;
      } else {
        let v = '';
        while (i < s.length && !/[\s>]/.test(s[i])) { v += s[i]; i++; }
        value = v;
      }
    }
    attrs.push({ name: name.toLowerCase(), value });
  }
  return attrs;
}

function safeHtmlLink(raw) {
  const v = decodeEntitiesDeep(raw == null ? '' : raw).trim();
  if (!v) return null;
  if (v.startsWith('#')) return v; // safe in-page anchor
  return isSafeAddress(v, 'card') ? v : null;
}

function renderSafeTag(name, attrs) {
  let out = `<${name}`;
  for (const a of attrs) {
    if (HTML_GLOBAL_ATTRS.has(a.name)) {
      out += ` ${a.name}="${escapeAttr(decodeEntitiesDeep(a.value == null ? '' : a.value))}"`;
    } else if (name === 'a' && a.name === 'href') {
      const v = safeHtmlLink(a.value);
      if (v !== null) out += ` href="${escapeAttr(v)}"`;
    } else if (name === 'img' && a.name === 'src') {
      const v = decodeEntitiesDeep(a.value == null ? '' : a.value).trim();
      if (isSafeAddress(v, 'card')) out += ` src="${escapeAttr(v)}"`;
    } else if (name === 'img' && a.name === 'alt') {
      out += ` alt="${escapeAttr(decodeEntitiesDeep(a.value == null ? '' : a.value))}"`;
    }
    // style, event handlers and any non-whitelisted attribute are dropped
  }
  return out + '>';
}

export function sanitizeHtml(input) {
  if (typeof input !== 'string') return '';
  let out = '';
  let i = 0;
  const skipStack = [];
  const emitText = (t) => { if (skipStack.length === 0) out += escapeText(decodeEntitiesDeep(t)); };

  while (i < input.length) {
    const lt = input.indexOf('<', i);
    if (lt === -1) { emitText(input.slice(i)); break; }
    if (lt > i) emitText(input.slice(i, lt));

    if (input.startsWith('<!--', lt)) {
      const end = input.indexOf('-->', lt + 4);
      i = end === -1 ? input.length : end + 3;
      continue;
    }
    if (input.startsWith('<![CDATA[', lt)) {
      const end = input.indexOf(']]>', lt + 9);
      i = end === -1 ? input.length : end + 3;
      continue;
    }
    if (input[lt + 1] === '!' || input[lt + 1] === '?') {
      const gt = input.indexOf('>', lt + 2);
      i = gt === -1 ? input.length : gt + 1;
      continue;
    }
    // A real tag must start with a letter or "</letter>"; otherwise the '<'
    // is literal text (e.g. "a < b").
    const c1 = input[lt + 1];
    const tagStartOk = c1 === '/' ? /^\/[a-zA-Z]/.test(input.slice(lt + 1, lt + 3)) : /[a-zA-Z]/.test(c1);
    if (!tagStartOk) {
      emitText('<');
      i = lt + 1;
      continue;
    }

    let j = lt + 1;
    let quote = null;
    while (j < input.length) {
      const c = input[j];
      if (quote !== null) { if (c === quote) quote = null; }
      else if (c === '"' || c === "'") quote = c;
      else if (c === '>') break;
      j++;
    }
    if (j >= input.length) { emitText(input.slice(lt)); break; }

    const rawTag = input.slice(lt + 1, j);
    i = j + 1;
    const closing = rawTag.startsWith('/');
    const body = closing ? rawTag.slice(1) : rawTag;
    const nm = /^([a-zA-Z][a-zA-Z0-9-]*)/.exec(body.trimStart());
    if (!nm) { emitText('<'); continue; }
    const name = nm[1].toLowerCase();
    const attrStr = body.slice(nm[0].length);
    const selfClose = /\/\s*$/.test(attrStr);
    const attrs = parseTagAttributes(attrStr);

    if (skipStack.length > 0) {
      if (closing) {
        if (skipStack[skipStack.length - 1] === name) skipStack.pop();
        else { const idx = skipStack.lastIndexOf(name); if (idx >= 0) skipStack.length = idx; }
      } else if (!selfClose) {
        skipStack.push(name);
      }
      continue;
    }
    if (HTML_DROP_TAGS.has(name)) {
      if (!closing && !selfClose) skipStack.push(name);
      continue;
    }
    if (closing) {
      if (HTML_WHITELIST.has(name)) out += `</${name}>`;
      continue;
    }
    if (HTML_WHITELIST.has(name)) out += renderSafeTag(name, attrs);
    // unknown non-dangerous tags are unwrapped: their children/text are kept
  }
  return out;
}

// ---------- HUD declaration-list sanitizer ----------

const SAFE_CSS_PROPS = new Set([
  'color', 'background-color', 'background', 'color-scheme', 'opacity', 'visibility',
  'font', 'font-family', 'font-size', 'font-weight', 'font-style', 'font-variant',
  'font-stretch', 'line-height', 'letter-spacing', 'word-spacing',
  'text-align', 'text-decoration', 'text-decoration-line', 'text-decoration-color',
  'text-decoration-style', 'text-transform', 'text-indent', 'text-overflow',
  'white-space', 'word-break', 'overflow-wrap', 'word-wrap', 'vertical-align',
  'direction', 'writing-mode', 'line-clamp',
  'width', 'min-width', 'max-width', 'height', 'min-height', 'max-height',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'border', 'border-width', 'border-style', 'border-color',
  'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
  'border-top-color', 'border-right-color', 'border-bottom-color', 'border-left-color',
  'border-radius', 'border-top-left-radius', 'border-top-right-radius',
  'border-bottom-left-radius', 'border-bottom-right-radius',
  'outline', 'outline-width', 'outline-style', 'outline-color',
  'gap', 'row-gap', 'column-gap',
  'display', 'position', 'top', 'right', 'bottom', 'left', 'inset',
  'box-sizing', 'flex', 'flex-grow', 'flex-shrink', 'flex-basis', 'flex-direction',
  'align-items', 'justify-content', 'align-self', 'align-content', 'flex-wrap',
  'z-index', 'transform', 'transition', 'overflow', 'overflow-x', 'overflow-y',
]);

export function sanitizeHudCss(input) {
  if (typeof input !== 'string') return '';
  let s = input.replace(/\/\*[\s\S]*?\*\//g, '');
  s = s.replace(/\/\*[\s\S]*$/, '');
  const decls = [];
  for (const segment of s.split(';')) {
    const seg = segment.trim();
    if (!seg || /[{}@]/.test(seg)) continue;
    const colon = seg.indexOf(':');
    if (colon <= 0) continue;
    const name = cssUnescape(seg.slice(0, colon).trim()).trim().toLowerCase();
    if (!SAFE_CSS_PROPS.has(name)) continue;
    const rawValue = seg.slice(colon + 1).trim();
    const decoded = cssUnescape(rawValue).toLowerCase();
    if (CONTROL_RE.test(decoded)) continue;
    if (/url\s*\(/.test(decoded) || /@/.test(decoded)) continue;
    if (/expression\s*\(/.test(decoded)) continue;
    if (/javascript:|vbscript:|data:|behavior\s*:|-moz-binding|binding\s*:/.test(decoded)) continue;
    const value = rawValue.replace(/\s+/g, ' ').trim();
    decls.push(`${name}: ${value}`);
  }
  return decls.join('; ');
}

// ---------- graph cycles ----------

// Enumerate every directed simple cycle once. Each cycle is emitted as
// [minId, ..., minId] (first/last repeated, starts at the lexicographically
// smallest node of the cycle).
export function enumerateSimpleCycles(ids, adjacency) {
  const sorted = [...new Set(ids.filter((id) => typeof id === 'string'))].sort();
  const rank = new Map(sorted.map((id, idx) => [id, idx]));
  const found = new Map();
  for (let s = 0; s < sorted.length; s++) {
    const start = sorted[s];
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (u) => {
      const neighbors = adjacency.get(u) || [];
      for (const v of neighbors) {
        if (!rank.has(v)) continue; // unknown dependencies ignored
        if (v === start) {
          const cycle = [...path, start];
          found.set(cycle.join('\u0000'), cycle);
          continue;
        }
        if (rank.get(v) < s || onPath.has(v)) continue;
        path.push(v);
        onPath.add(v);
        dfs(v);
        path.pop();
        onPath.delete(v);
      }
    };
    dfs(start);
  }
  return [...found.values()].sort(cmpStringArray);
}

function normalizeIntentKey(v) {
  return String(v).trim().toLowerCase().replace(/[\s-]+/g, '-');
}

function buildDuplicateIntents(apps) {
  const groups = new Map();
  for (const app of apps) {
    const series = app.vehicleSeries;
    if (!groups.has(series)) groups.set(series, []);
    groups.get(series).push(app);
  }
  const reports = [];
  for (const [series, list] of groups) {
    const byKey = new Map();
    for (const app of list) {
      if (typeof app.intentKey !== 'string') continue;
      const key = normalizeIntentKey(app.intentKey);
      if (!key) continue;
      if (!byKey.has(key)) byKey.set(key, new Set());
      byKey.get(key).add(app.appId);
    }
    for (const [intentKey, appIds] of byKey) {
      if (appIds.size >= 2) {
        reports.push({ vehicleSeries: series, intentKey, appIds: [...appIds].sort() });
      }
    }
  }
  reports.sort((a, b) => {
    const sv = String(a.vehicleSeries ?? '');
    const tv = String(b.vehicleSeries ?? '');
    if (sv < tv) return -1;
    if (sv > tv) return 1;
    return a.intentKey < b.intentKey ? -1 : a.intentKey > b.intentKey ? 1 : 0;
  });
  return reports;
}

function buildServiceCycles(apps) {
  const groups = new Map();
  for (const app of apps) {
    const series = app.vehicleSeries;
    if (!groups.has(series)) groups.set(series, []);
    groups.get(series).push(app);
  }
  const reports = [];
  for (const [series, list] of groups) {
    const ids = list.map((a) => a.appId).filter((id) => typeof id === 'string');
    const idSet = new Set(ids);
    const adjacency = new Map(ids.map((id) => [id, new Set()]));
    for (const app of list) {
      const set = adjacency.get(app.appId);
      if (!set || !Array.isArray(app.serviceDeps)) continue;
      for (const dep of app.serviceDeps) {
        if (typeof dep === 'string' && idSet.has(dep)) set.add(dep);
      }
    }
    const adjArr = new Map([...adjacency].map(([id, set]) => [id, [...set]]));
    for (const cycle of enumerateSimpleCycles(ids, adjArr)) {
      reports.push({ vehicleSeries: series, cycle });
    }
  }
  reports.sort((a, b) => {
    const sv = String(a.vehicleSeries ?? '');
    const tv = String(b.vehicleSeries ?? '');
    if (sv < tv) return -1;
    if (sv > tv) return 1;
    return cmpStringArray(a.cycle, b.cycle);
  });
  return reports;
}

function stripDangerKeys(node, removed) {
  if (Array.isArray(node)) {
    for (const item of node) stripDangerKeys(item, removed);
    return;
  }
  if (node && typeof node === 'object') {
    for (const key of Object.keys(node)) {
      if (DANGER_KEYS.has(key)) {
        delete node[key];
        removed.keys++;
      } else {
        stripDangerKeys(node[key], removed);
      }
    }
  }
}

const HEADER_BAD_CHAR_RE = /[\r\n\0]/;

function cleanCockpitObject(config) {
  if (!config || typeof config !== 'object') config = {};
  const removed = { addresses: 0, capabilities: 0, policies: 0, keys: 0, headers: 0 };
  const apps = Array.isArray(config.cockpitApps) ? config.cockpitApps : [];

  for (const app of apps) {
    if (!app || typeof app !== 'object') continue;

    if (typeof app.intentKey === 'string') {
      app.intentKey = normalizeIntentKey(app.intentKey);
    }

    const addressModes = [
      ['telematicsUrl', 'realtime'],
      ['cardActionUrl', 'card'],
      ['mediaPosterUrl', 'card'],
    ];
    for (const [field, mode] of addressModes) {
      if (Object.prototype.hasOwnProperty.call(app, field)) {
        if (isSafeAddress(app[field], mode)) {
          // valid: keep the literal original string
        } else {
          removed.addresses++;
          delete app[field];
        }
      }
    }

    if (Object.prototype.hasOwnProperty.call(app, 'grantedCaps')) {
      const rawCaps = app.grantedCaps;
      if (!Array.isArray(rawCaps)) {
        removed.capabilities++;
        delete app.grantedCaps;
      } else {
        const kept = [];
        const seen = new Set();
        for (const item of rawCaps) {
          if (typeof item !== 'string') { removed.capabilities++; continue; }
          const norm = item.trim().toUpperCase();
          if (!CAP_ALLOWED.has(norm)) { removed.capabilities++; continue; }
          if (seen.has(norm)) continue; // legal duplicate: dedup not counted
          seen.add(norm);
          kept.push(norm);
        }
        app.grantedCaps = kept;
      }
    }

    if (Object.prototype.hasOwnProperty.call(app, 'signAlg')) {
      const alg = app.signAlg;
      if (typeof alg === 'string') {
        const norm = alg.trim().toLowerCase();
        if (ALG_ALLOWED.has(norm)) app.signAlg = norm;
        else { delete app.signAlg; removed.policies++; }
      } else {
        delete app.signAlg;
        removed.policies++;
      }
    }

    if (Object.prototype.hasOwnProperty.call(app, 'busHeaders')) {
      const headers = app.busHeaders;
      if (!headers || typeof headers !== 'object' || Array.isArray(headers)) {
        removed.headers++;
        delete app.busHeaders;
      } else {
        const names = Object.keys(headers);
        const groups = new Map();
        for (const name of names) {
          const key = name.toLowerCase();
          if (!groups.has(key)) groups.set(key, []);
          groups.get(key).push(name);
        }
        const ambiguous = new Set();
        for (const group of groups.values()) {
          if (group.length > 1) for (const n of group) ambiguous.add(n);
        }
        for (const name of names) {
          const value = headers[name];
          let bad = ambiguous.has(name);
          if (!bad) {
            if (!HTTP_TOKEN_RE.test(name)) bad = true;
            else if (typeof value !== 'string') bad = true;
            else if (HEADER_BAD_CHAR_RE.test(name) || HEADER_BAD_CHAR_RE.test(value)) bad = true;
          }
          if (bad) {
            delete headers[name];
            removed.headers++;
          }
        }
      }
    }

    if (typeof app.voiceCardHtml === 'string') app.voiceCardHtml = sanitizeHtml(app.voiceCardHtml);
    if (typeof app.alertSheetHtml === 'string') app.alertSheetHtml = sanitizeHtml(app.alertSheetHtml);
    if (typeof app.hudCss === 'string') app.hudCss = sanitizeHudCss(app.hudCss);
  }

  stripDangerKeys(config, removed);

  return {
    ok: true,
    config,
    removed,
    duplicate_intents: buildDuplicateIntents(apps),
    service_cycles: buildServiceCycles(apps),
  };
}

export function cleanCockpit(input) {
  return cleanCockpitObject(structuredClone(input == null ? {} : input));
}

// ---------- release directory audit ----------

function readJsonFile(path) {
  return JSON.parse(readFileSync(path, 'utf8'));
}

function resolveManifestPath(root, literal) {
  const abs = resolve(root, literal);
  const inside = abs === root || abs.startsWith(root + sep);
  let file = false;
  try { file = statSync(abs).isFile(); } catch { file = false; }
  return { abs, inside, file };
}

function isJsFileRef(p) {
  return typeof p === 'string' && /\.(?:js|mjs|cjs)$/i.test(p);
}

const SRI_DIGEST_BYTES = { sha256: 32, sha384: 48, sha512: 64 };

function parseSriToken(token) {
  if (typeof token !== 'string') return { error: 'malformed' };
  const t = token.trim();
  const dash = t.indexOf('-');
  if (dash <= 0) return { error: 'malformed' };
  const alg = t.slice(0, dash).toLowerCase();
  const b64 = t.slice(dash + 1);
  if (!Object.prototype.hasOwnProperty.call(SRI_DIGEST_BYTES, alg)) return { error: 'weak_algorithm' };
  if (!/^[A-Za-z0-9+\/]+={0,2}$/.test(b64)) return { error: 'malformed' };
  const bytes = SRI_DIGEST_BYTES[alg];
  const canonicalLen = Math.ceil(bytes / 3) * 4;
  if (b64.length !== canonicalLen) return { error: 'malformed' };
  const rem = bytes % 3;
  const expectedPad = rem === 0 ? 0 : 3 - rem; // 32B->1 pad, 64B->2 pads, 48B->0
  const pad = (b64.match(/=+$/) || [''])[0].length;
  if (pad !== expectedPad) return { error: 'malformed' };
  let digest;
  try { digest = Buffer.from(b64, 'base64'); } catch { return { error: 'malformed' }; }
  if (digest.length !== bytes || digest.toString('base64') !== b64) return { error: 'malformed' };
  return { alg, digestB64: b64 };
}

function collectSriTokens(entrySri) {
  const tokens = [];
  if (typeof entrySri === 'string') {
    tokens.push(...entrySri.trim().split(/\s+/).filter(Boolean));
  } else if (Array.isArray(entrySri)) {
    for (const el of entrySri) {
      if (typeof el === 'string') tokens.push(...el.trim().split(/\s+/).filter(Boolean));
      else tokens.push(el);
    }
  } else if (entrySri != null) {
    tokens.push(entrySri);
  }
  return tokens;
}

function checkEntrySri(subId, entryLiteral, resolved, spec, sriIssues) {
  if (!Object.prototype.hasOwnProperty.call(spec, 'entrySri') || spec.entrySri == null) return;
  if (!resolved.inside) return; // illegal/out-of-root entry is reported as broken only
  if (!resolved.file) {
    sriIssues.push({ subpackage: subId, path: entryLiteral, reason: 'missing' });
    return;
  }
  const tokens = collectSriTokens(spec.entrySri);
  if (tokens.length === 0) {
    sriIssues.push({ subpackage: subId, path: entryLiteral, reason: 'malformed' });
    return;
  }
  let fatal = null;
  const parsed = [];
  for (const token of tokens) {
    const r = parseSriToken(token);
    if (r.error === 'weak_algorithm') fatal = fatal || 'weak_algorithm';
    else if (r.error === 'malformed') fatal = fatal || 'malformed';
    else parsed.push(r);
  }
  if (fatal) {
    sriIssues.push({ subpackage: subId, path: entryLiteral, reason: fatal });
    return;
  }
  parsed.sort((a, b) => shaStrength[b.alg] - shaStrength[a.alg]);
  const strongest = parsed[0];
  let actual;
  try {
    actual = createHash(strongest.alg).update(readFileSync(resolved.abs)).digest('base64');
  } catch {
    sriIssues.push({ subpackage: subId, path: entryLiteral, reason: 'missing' });
    return;
  }
  if (actual !== strongest.digestB64) {
    sriIssues.push({ subpackage: subId, path: entryLiteral, reason: 'mismatch' });
  }
}

function walkRegularFiles(dir) {
  const files = [];
  const walk = (d, prefix) => {
    let entries;
    try {
      entries = readdirSync(d, { withFileTypes: true });
    } catch {
      return;
    }
    for (const ent of entries) {
      const rel = prefix ? `${prefix}/${ent.name}` : ent.name;
      if (ent.isSymbolicLink()) continue; // symlinks excluded from orphan inventory
      if (ent.isDirectory()) walk(join(d, ent.name), rel);
      else if (ent.isFile()) files.push({ abs: join(d, ent.name), rel });
    }
  };
  walk(dir, '');
  return files;
}

export function auditCockpit(dir) {
  const root = resolve(dir);
  const manifest = readJsonFile(join(root, MANIFEST_NAME));
  const subpackages = manifest && typeof manifest.subpackages === 'object' && manifest.subpackages ? manifest.subpackages : {};
  const subIds = Object.keys(subpackages);

  const brokenRefs = [];
  const sriIssues = [];
  const brokenSeen = new Set();
  const addBroken = (subpackage, path) => {
    const key = `${subpackage}\u0000${path}`;
    if (!brokenSeen.has(key)) {
      brokenSeen.add(key);
      brokenRefs.push({ subpackage, path });
    }
  };

  const referencedAbs = new Set();
  const scanJobs = [];
  const moduleAdj = new Map(subIds.map((id) => [id, new Set()]));

  const considerRef = (subId, literal) => {
    if (typeof literal !== 'string' || literal === '') {
      addBroken(subId, typeof literal === 'string' ? literal : '');
      return null;
    }
    const r = resolveManifestPath(root, literal);
    if (!r.inside || !r.file) {
      addBroken(subId, literal);
    } else {
      referencedAbs.add(r.abs);
      if (isJsFileRef(literal)) scanJobs.push({ subpackage: subId, literal, abs: r.abs });
    }
    return r;
  };

  for (const subId of subIds) {
    const spec = subpackages[subId] && typeof subpackages[subId] === 'object' ? subpackages[subId] : {};
    if (!Object.prototype.hasOwnProperty.call(spec, 'entry') || typeof spec.entry !== 'string' || spec.entry === '') {
      addBroken(subId, '');
    } else {
      const r = considerRef(subId, spec.entry);
      if (r) checkEntrySri(subId, spec.entry, r, spec, sriIssues);
    }
    if (Array.isArray(spec.resources)) {
      for (const res of spec.resources) considerRef(subId, res);
    }
    if (Array.isArray(spec.requires)) {
      const set = moduleAdj.get(subId);
      for (const req of spec.requires) {
        if (typeof req === 'string' && Object.prototype.hasOwnProperty.call(subpackages, req)) set.add(req);
      }
    }
  }

  const jobsByAbs = new Map();
  for (const job of scanJobs) if (!jobsByAbs.has(job.abs)) jobsByAbs.set(job.abs, job);
  const credentialLocations = scanCredentialLocations([...jobsByAbs.values()]);

  const orphanAssets = [];
  for (const f of walkRegularFiles(root)) {
    if (f.rel === MANIFEST_NAME) continue; // the manifest itself
    if (f.rel.toLowerCase().endsWith('.map')) continue; // source maps excluded
    if (referencedAbs.has(f.abs)) continue;
    orphanAssets.push(f.rel);
  }
  orphanAssets.sort();

  brokenRefs.sort((a, b) =>
    a.subpackage === b.subpackage
      ? (a.path < b.path ? -1 : a.path > b.path ? 1 : 0)
      : (a.subpackage < b.subpackage ? -1 : 1));
  sriIssues.sort((a, b) =>
    (a.subpackage < b.subpackage ? -1 : a.subpackage > b.subpackage ? 1 : 0) ||
    (a.path < b.path ? -1 : a.path > b.path ? 1 : 0) ||
    (a.reason < b.reason ? -1 : a.reason > b.reason ? 1 : 0));
  const moduleCycles = enumerateSimpleCycles(subIds, new Map([...moduleAdj].map(([id, set]) => [id, [...set]])));

  return {
    ok: true,
    broken_refs: brokenRefs,
    sri_issues: sriIssues,
    orphan_assets: orphanAssets,
    module_cycles: moduleCycles,
    credential_locations: credentialLocations,
  };
}

// ---------- credential scan + sourcemap tracing ----------

const CRED_TOKEN_RE = /\bCAR_TOKEN_[A-Z\d]{16,}\b/g;
const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map([...VLQ_ALPHABET].map((c, i) => [c, i]));

function dirOf(p) {
  const i = p.lastIndexOf('/');
  return i <= 0 ? '/' : p.slice(0, i);
}

function dataUrlToText(url) {
  const m = /^data:([^,]*),([\s\S]*)$/.exec(url);
  if (!m) throw new Error('bad data url');
  const meta = m[1];
  const payload = m[2];
  if (/;base64/i.test(meta)) return Buffer.from(payload, 'base64').toString('utf8');
  return decodeURIComponent(payload);
}

function findLastSourceMappingUrl(content) {
  let last = null;
  const lineRe = /\/\/[#@]\s*sourceMappingURL=([^\s\r\n]+)/g;
  let m;
  while ((m = lineRe.exec(content)) !== null) last = { index: m.index, url: m[1].trim() };
  const blockRe = /\/\*[#@]\s*sourceMappingURL=([\s\S]*?)\*\//g;
  while ((m = blockRe.exec(content)) !== null) {
    const url = m[1].trim();
    if (!last || m.index > last.index) last = { index: m.index, url };
  }
  return last ? last.url : null;
}

function loadMapRef(ref, baseDir) {
  try {
    let text;
    let mapDir = baseDir;
    if (/^data:/i.test(ref)) {
      text = dataUrlToText(ref);
    } else {
      let p = ref;
      if (p.startsWith('file://')) p = decodeURIComponent(p.slice('file://'.length));
      p = p.split('?')[0].split('#')[0];
      const abs = resolve(baseDir, p);
      text = readFileSync(abs, 'utf8');
      mapDir = dirOf(abs);
    }
    return { map: JSON.parse(text), mapDir };
  } catch {
    return null;
  }
}

function decodeVlqAt(str, pos) {
  let acc = 0;
  let shift = 0;
  for (;;) {
    if (pos >= str.length) throw new Error('vlq eof');
    const digit = VLQ_VALUE.get(str[pos++]);
    if (digit === undefined) throw new Error('bad vlq char');
    acc += (digit & 31) << shift;
    shift += 5;
    if (!(digit & 32)) break;
    if (shift > 40) throw new Error('vlq too long');
  }
  const value = (acc & 1) ? -(acc >> 1) : acc >> 1;
  return { value, pos };
}

// Per-line decoding with cumulative source/name state. A malformed line
// rolls back every increment it contributed ("bad line commits nothing").
function decodeMappings(mappings) {
  const lines = mappings.split(';');
  const result = [];
  const state = { src: 0, sline: 0, scol: 0, name: 0 };
  for (const line of lines) {
    const snapshot = { ...state };
    const segments = [];
    let genCol = 0;
    let pos = 0;
    try {
      while (pos < line.length) {
        if (line[pos] === ',') { pos++; continue; }
        const gen = decodeVlqAt(line, pos);
        pos = gen.pos;
        genCol += gen.value;
        const seg = { genCol, mapped: false };
        if (pos < line.length && line[pos] !== ',') {
          const si = decodeVlqAt(line, pos); pos = si.pos; state.src += si.value;
          const sl = decodeVlqAt(line, pos); pos = sl.pos; state.sline += sl.value;
          const sc = decodeVlqAt(line, pos); pos = sc.pos; state.scol += sc.value;
          seg.mapped = true;
          seg.srcIdx = state.src;
          seg.srcLine = state.sline;
          seg.srcCol = state.scol;
          if (pos < line.length && line[pos] !== ',') {
            const ni = decodeVlqAt(line, pos); pos = ni.pos; state.name += ni.value;
            seg.nameIdx = state.name;
          }
        }
        segments.push(seg);
      }
      result.push(segments);
    } catch {
      Object.assign(state, snapshot);
      result.push(null);
    }
  }
  return result;
}

// Flatten flat / v3-index / nested-index maps and local external sections
// into absolute generated-coordinate segments. Bad partitions are isolated.
function buildSegmentIndex(mapObj, mapDir, acc, baseLine = 0, baseCol = 0, depth = 0) {
  if (!mapObj || typeof mapObj !== 'object' || depth > 8) return;
  if (Array.isArray(mapObj.sections)) {
    for (const section of mapObj.sections) {
      try {
        let subMap = section.map;
        let subDir = mapDir;
        const offLine = (section.offset && section.offset.line) || 0;
        const offCol = (section.offset && section.offset.column) || 0;
        if ((!subMap || typeof subMap !== 'object') && typeof section.url === 'string') {
          const loaded = loadMapRef(section.url, mapDir);
          if (!loaded) continue;
          subMap = loaded.map;
          subDir = loaded.mapDir;
        }
        if (!subMap || typeof subMap !== 'object') continue;
        buildSegmentIndex(subMap, subDir, acc, baseLine + offLine, baseCol + offCol, depth + 1);
      } catch {
        // isolate this partition
      }
    }
    return;
  }
  const decoded = decodeMappings(typeof mapObj.mappings === 'string' ? mapObj.mappings : '');
  decoded.forEach((segments, li) => {
    if (!segments) return;
    for (const sg of segments) {
      acc.push({
        genLine: li + baseLine,
        genColAbs: sg.genCol + (li === 0 ? baseCol : 0),
        mapped: sg.mapped,
        srcIdx: sg.srcIdx,
        srcLine: sg.srcLine,
        srcCol: sg.srcCol,
        leaf: mapObj,
        mapDir,
      });
    }
  });
}

function resolveSourceText(leaf, mapDir, srcIdx) {
  const sources = Array.isArray(leaf.sources) ? leaf.sources : [];
  const srcName = typeof sources[srcIdx] === 'string' ? sources[srcIdx] : null;
  const embedded = Array.isArray(leaf.sourcesContent) ? leaf.sourcesContent[srcIdx] : null;
  if (srcName === null) return { text: typeof embedded === 'string' ? embedded : null, name: null };
  let candidate = srcName;
  if (typeof leaf.sourceRoot === 'string' && leaf.sourceRoot) candidate = leaf.sourceRoot + candidate;
  let text = null;
  try {
    if (/^data:/i.test(candidate)) {
      text = dataUrlToText(candidate);
    } else if (candidate.startsWith('file://')) {
      text = readFileSync(decodeURIComponent(candidate.slice('file://'.length)), 'utf8');
    } else {
      const abs = resolve(mapDir, candidate.split('?')[0].split('#')[0]);
      text = readFileSync(abs, 'utf8');
    }
  } catch {
    text = typeof embedded === 'string' ? embedded : null;
  }
  if (text === null && typeof embedded === 'string') text = embedded;
  return { text, name: srcName };
}

export function scanCredentialLocations(jobs) {
  const records = [];
  for (const job of jobs) {
    let content;
    try {
      content = readFileSync(job.abs, 'utf8');
    } catch {
      continue;
    }
    const lines = content.split('\n');

    let segmentIndex = null;
    const directive = findLastSourceMappingUrl(content);
    if (directive) {
      const loaded = loadMapRef(directive, dirOf(job.abs));
      if (loaded) {
        segmentIndex = [];
        buildSegmentIndex(loaded.map, loaded.mapDir, segmentIndex);
      }
    }

    for (let li = 0; li < lines.length; li++) {
      const line = lines[li];
      CRED_TOKEN_RE.lastIndex = 0;
      let match;
      while ((match = CRED_TOKEN_RE.exec(line)) !== null) {
        const token = match[0];
        const record = {
          file: job.literal,
          line: li + 1,
          column: match.index + 1,
          source: null,
          source_line: null,
          source_column: null,
          confirmed: false,
        };

        if (segmentIndex) {
          const targetLine = li;
          const targetCol = match.index;
          let best = null;
          for (const sg of segmentIndex) {
            if (sg.genLine !== targetLine || sg.genColAbs > targetCol) continue;
            if (!best || sg.genColAbs > best.genColAbs) best = sg;
          }
          // No segment at or before the target, or the nearest segment is
          // unmapped: tracing is blocked -> original fields stay null.
          if (best && best.mapped) {
            const located = resolveSourceText(best.leaf, best.mapDir, best.srcIdx);
            record.source = located.name;
            record.source_line = best.srcLine + 1; // 1-based UTF-16
            record.source_column = best.srcCol + 1;
            if (typeof located.text === 'string') {
              const origLines = located.text.split('\n').map((l) => (l.endsWith('\r') ? l.slice(0, -1) : l));
              const originalLine = origLines[best.srcLine];
              if (typeof originalLine === 'string' && originalLine.startsWith(token, best.srcCol)) {
                record.confirmed = true;
              }
            }
          }
        }
        records.push(record);
      }
    }
  }

  records.sort((a, b) =>
    a.file < b.file ? -1 : a.file > b.file ? 1 :
      a.line - b.line || a.column - b.column);
  return records;
}

export function benchmark(file, dir) {
  const start = performance.now();
  const clean = cleanCockpitObject(readJsonFile(file));
  const audit = auditCockpit(dir);
  const counts = {};
  for (const [key, value] of Object.entries(clean)) {
    if (Array.isArray(value)) counts[key] = value.length;
  }
  for (const [key, value] of Object.entries(audit)) {
    if (Array.isArray(value)) counts[key] = value.length;
  }
  const { credential_locations: credentials, ...detailCounts } = counts;
  return {
    ok: true,
    apps: clean.config.cockpitApps.length,
    removed: clean.removed,
    ...detailCounts,
    credentials,
    seconds: (performance.now() - start) / 1000,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [cmd, a, b] = process.argv.slice(2);
  let result;
  if (cmd === 'clean') {
    result = cleanCockpit(readJsonFile(a));
  } else if (cmd === 'audit') {
    result = auditCockpit(a);
  } else {
    result = benchmark(a, b);
  }
  process.stdout.write(JSON.stringify(result) + '\n');
}
