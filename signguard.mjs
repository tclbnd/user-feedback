import { createHash } from 'node:crypto';
import { lstatSync, readFileSync, readdirSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ============================== shared helpers ============================== */

const CONTROL_RE = /[\x00-\x1f\x7f]/;
const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const KEY_SEP = '\u0001';

function isPlainObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v);
}

function pctDecodeOnce(s) {
  return s.replace(/%([0-9a-fA-F]{2})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
}

function pctDecodeFull(s) {
  let cur = s;
  for (let i = 0; i < 10; i += 1) {
    const next = pctDecodeOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

/* ============================== address checks ============================== */

function isPublicIPv4(parts) {
  const [a, b, c] = parts;
  if (a === 0) return false; // 0.0.0.0/8 "this network"
  if (a === 10) return false; // 10.0.0.0/8 private
  if (a === 127) return false; // loopback
  if (a === 169 && b === 254) return false; // link-local
  if (a === 172 && b >= 16 && b <= 31) return false; // 172.16.0.0/12 private
  if (a === 192 && b === 168) return false; // 192.168.0.0/16 private
  if (a === 100 && b >= 64 && b <= 127) return false; // 100.64.0.0/10 CGNAT
  if (a === 192 && b === 0 && c === 0) return false; // 192.0.0.0/24 protocol assignments
  if (a === 192 && b === 0 && c === 2) return false; // TEST-NET-1
  if (a === 198 && (b === 18 || b === 19)) return false; // benchmarking
  if (a === 198 && b === 51 && c === 100) return false; // TEST-NET-2
  if (a === 203 && b === 0 && c === 113) return false; // TEST-NET-3
  if (a >= 224) return false; // multicast + reserved
  return true;
}

function parseIPv4Number(host) {
  // WHATWG-style IPv4: 1-4 numeric parts, decimal/octal/hex, last part may widen
  const parts = host.split('.');
  if (parts.length > 4) return null;
  const nums = [];
  for (const part of parts) {
    if (part === '') return null;
    let n;
    if (/^0[xX][0-9a-fA-F]+$/.test(part)) n = parseInt(part, 16);
    else if (/^0[0-7]+$/.test(part)) n = parseInt(part, 8);
    else if (/^\d+$/.test(part)) n = parseInt(part, 10);
    else return null;
    nums.push(n);
  }
  for (let i = 0; i < nums.length - 1; i += 1) {
    if (nums[i] > 255) return null;
  }
  if (nums[nums.length - 1] >= 256 ** (5 - nums.length)) return null;
  const out = nums.slice(0, -1);
  let rem = nums[nums.length - 1];
  const tail = [];
  for (let i = 0; i < 5 - nums.length; i += 1) {
    tail.unshift(rem % 256);
    rem = Math.floor(rem / 256);
  }
  return out.concat(tail);
}

function parseIPv6(s) {
  let str = s.toLowerCase();
  if (str.includes('.')) {
    const idx = str.lastIndexOf(':');
    if (idx === -1) return null;
    const v4 = str.slice(idx + 1).split('.');
    if (v4.length !== 4) return null;
    const nums = [];
    for (const part of v4) {
      if (!/^\d{1,3}$/.test(part)) return null;
      const num = Number(part);
      if (num > 255) return null;
      nums.push(num);
    }
    const hi = ((nums[0] << 8) | nums[1]).toString(16);
    const lo = ((nums[2] << 8) | nums[3]).toString(16);
    str = str.slice(0, idx + 1) + hi + ':' + lo;
  }
  const halves = str.split('::');
  if (halves.length > 2) return null;
  const left = halves[0] === '' ? [] : halves[0].split(':');
  const right = halves.length === 2 ? (halves[1] === '' ? [] : halves[1].split(':')) : [];
  if (halves.length === 1 && left.length !== 8) return null;
  const missing = 8 - left.length - right.length;
  if (missing < 0) return null;
  if (halves.length === 2 && missing < 1) return null;
  const groups = [...left, ...new Array(missing).fill('0'), ...right];
  for (const g of groups) {
    if (!/^[0-9a-f]{1,4}$/.test(g)) return null;
  }
  return groups.map((g) => parseInt(g, 16));
}

function isPublicIPv6(g) {
  if (g.every((x) => x === 0)) return false; // :: unspecified
  if (g[7] === 1 && g.slice(0, 7).every((x) => x === 0)) return false; // ::1 loopback
  const embedded = [g[6] >> 8, g[6] & 255, g[7] >> 8, g[7] & 255];
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
    return isPublicIPv4(embedded); // ::ffff:0:0/96 IPv4-mapped
  }
  if (g[0] === 0x64 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return isPublicIPv4(embedded); // 64:ff9b::/96 NAT64
  }
  if (g[0] === 0x2002) return false; // 6to4
  if (g[0] === 0x2001 && g[1] === 0x0) return false; // Teredo
  if (g[0] === 0x2001 && g[1] === 0x2) return false; // benchmarking
  if (g[0] === 0x2001 && g[1] === 0xdb8) return false; // documentation
  if ((g[0] & 0xfe00) === 0xfc00) return false; // ULA fc00::/7
  if ((g[0] & 0xffc0) === 0xfe80) return false; // link-local fe80::/10
  if ((g[0] & 0xff00) === 0xff00) return false; // multicast ff00::/8
  return true;
}

const RESERVED_DOMAIN_SUFFIXES = [
  'localhost', 'local', 'internal', 'corp', 'lan', 'home',
  'intranet', 'invalid', 'onion', 'test', 'example',
];

function isReservedDomain(host) {
  for (const suffix of RESERVED_DOMAIN_SUFFIXES) {
    if (host === suffix || host.endsWith('.' + suffix)) return true;
  }
  return false;
}

function isValidAddress(value) {
  if (typeof value !== 'string' || value.length === 0) return false;
  if (CONTROL_RE.test(value)) return false;
  if (value.startsWith('/')) {
    if (value.includes('//')) return false;
    if (value.includes('\\')) return false;
    const dec = pctDecodeFull(value);
    if (CONTROL_RE.test(dec)) return false;
    if (dec.includes('\\') || dec.includes('..')) return false;
    if (dec.startsWith('//')) return false;
    return true;
  }
  if (!/^https:\/\//i.test(value)) return false;
  if (/\s/.test(value)) return false;
  const rest = value.slice(value.indexOf('://') + 3);
  const authEnd = rest.search(/[/?#]/);
  const authority = authEnd === -1 ? rest : rest.slice(0, authEnd);
  if (authority.includes('@')) return false; // any userinfo, including empty
  if (authority.startsWith('[')) {
    const close = authority.indexOf(']');
    if (close === -1) return false;
    const after = authority.slice(close + 1);
    if (after !== '' && !/^:\d{1,5}$/.test(after)) return false;
    if (after !== '' && Number(after.slice(1)) > 65535) return false;
    const groups = parseIPv6(authority.slice(1, close));
    if (!groups || !isPublicIPv6(groups)) return false;
  } else {
    let host = authority;
    const ci = host.lastIndexOf(':');
    if (ci !== -1) {
      if (!/^\d{1,5}$/.test(host.slice(ci + 1))) return false;
      if (Number(host.slice(ci + 1)) > 65535) return false;
      host = host.slice(0, ci);
    }
    const norm = pctDecodeFull(host).toLowerCase().replace(/\.+$/, '');
    if (!norm) return false;
    const v4 = parseIPv4Number(norm);
    if (v4) {
      if (!isPublicIPv4(v4)) return false;
    } else if (isReservedDomain(norm)) {
      return false;
    }
  }
  const pathPart = authEnd === -1 ? '' : rest.slice(authEnd);
  const pathOnly = pathPart.split(/[?#]/, 1)[0];
  const decPath = pctDecodeFull(pathOnly);
  if (decPath.includes('..') || decPath.includes('\\')) return false;
  if (CONTROL_RE.test(pctDecodeFull(value))) return false;
  return true;
}

/* ============================== entity decoding ============================== */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00a0',
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#(?:x[0-9a-fA-F]+|\d+)|[a-zA-Z][a-zA-Z0-9]*);?/g, (m, body) => {
    if (body[0] === '#') {
      const hex = body[1] === 'x' || body[1] === 'X';
      const num = parseInt(body.slice(hex ? 2 : 1), hex ? 16 : 10);
      if (!Number.isFinite(num) || num <= 0 || num > 0x10ffff) return m;
      try {
        return String.fromCodePoint(num);
      } catch {
        return m;
      }
    }
    const named = NAMED_ENTITIES[body.toLowerCase()];
    return named === undefined ? m : named;
  });
}

function decodeEntitiesFull(s) {
  let cur = s;
  for (let i = 0; i < 10; i += 1) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

/* ============================== HTML sanitizer ============================== */

const ALLOWED_TAGS = new Set([
  'a', 'b', 'br', 'code', 'div', 'em', 'i', 'img', 'li', 'ol',
  'p', 'small', 'span', 'strong', 'sub', 'sup', 'ul',
]);
const VOID_TAGS = new Set(['br', 'img']);
const BANNED_TAGS = new Set([
  'script', 'style', 'textarea', 'title', 'xmp', 'noembed', 'noframes',
  'plaintext', 'applet', 'audio', 'button', 'canvas', 'form', 'foreignobject',
  'frame', 'frameset', 'iframe', 'math', 'noscript', 'object', 'select',
  'svg', 'template', 'video',
]);
const GLOBAL_ATTRS = new Set(['class', 'lang', 'title']);
const TAG_ATTRS = {
  a: new Set(['href']),
  img: new Set(['src', 'alt']),
};

function escapeText(s) {
  return s.replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeAttr(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function parseTag(s, lt) {
  const n = s.length;
  const c1 = s[lt + 1];
  if (c1 === undefined) return null;
  if (c1 === '!') {
    if (s.startsWith('<!--', lt)) {
      const e1 = s.indexOf('-->', lt + 4);
      const e2 = s.indexOf('--!>', lt + 4);
      if (e1 === -1 && e2 === -1) return { token: { type: 'drop' }, end: n };
      if (e1 !== -1 && (e2 === -1 || e1 <= e2)) return { token: { type: 'drop' }, end: e1 + 3 };
      return { token: { type: 'drop' }, end: e2 + 4 };
    }
    const gt = s.indexOf('>', lt + 2);
    if (gt === -1) return { token: { type: 'drop' }, end: n };
    return { token: { type: 'drop' }, end: gt + 1 };
  }
  if (c1 === '?') {
    const e = s.indexOf('?>', lt + 2);
    if (e === -1) return { token: { type: 'drop' }, end: n };
    return { token: { type: 'drop' }, end: e + 2 };
  }
  if (c1 === '/') {
    const m = /^<\/\s*([A-Za-z][^\s/>]*)/.exec(s.slice(lt));
    if (!m) return null;
    const gt = s.indexOf('>', lt + m[0].length);
    if (gt === -1) return { token: { type: 'drop' }, end: n };
    return { token: { type: 'close', name: m[1].toLowerCase() }, end: gt + 1 };
  }
  if (/[A-Za-z]/.test(c1)) {
    const m = /^<([A-Za-z][^\s/>]*)/.exec(s.slice(lt));
    const name = m[1].toLowerCase();
    let p = lt + m[0].length;
    const attrs = [];
    let selfClosing = false;
    let closed = false;
    while (p < n) {
      while (p < n && /\s/.test(s[p])) p += 1;
      if (p >= n) break;
      if (s[p] === '>') { closed = true; p += 1; break; }
      if (s[p] === '/' && s[p + 1] === '>') { closed = true; selfClosing = true; p += 2; break; }
      if (s[p] === '/') { p += 1; continue; }
      const nm = /^[^\s=/>]+/.exec(s.slice(p));
      if (!nm) { p += 1; continue; }
      const aname = nm[0];
      p += aname.length;
      while (p < n && /\s/.test(s[p])) p += 1;
      let aval = '';
      if (s[p] === '=') {
        p += 1;
        while (p < n && /\s/.test(s[p])) p += 1;
        const q = s[p];
        if (q === '"' || q === "'") {
          const e = s.indexOf(q, p + 1);
          if (e === -1) { aval = s.slice(p + 1); p = n; }
          else { aval = s.slice(p + 1, e); p = e + 1; }
        } else {
          const um = /^[^\s>]*/.exec(s.slice(p));
          aval = um[0];
          p += um[0].length;
        }
      }
      attrs.push([aname, aval]);
    }
    if (!closed) return null; // unterminated tag: treat '<' as literal text
    return { token: { type: 'open', name, attrs, selfClosing }, end: p };
  }
  return null;
}

function skipBannedSubtree(s, pos, name) {
  const re = new RegExp('<(/?)' + name + '(?=[\\s/>])', 'gi');
  re.lastIndex = pos;
  let depth = 1;
  let m;
  while ((m = re.exec(s)) !== null) {
    const gt = s.indexOf('>', re.lastIndex);
    if (gt === -1) return s.length;
    if (m[1] === '/') {
      depth -= 1;
      if (depth === 0) return gt + 1;
    } else {
      let j = gt - 1;
      while (j > m.index && /\s/.test(s[j])) j -= 1;
      if (s[j] !== '/') depth += 1;
    }
    re.lastIndex = gt + 1;
  }
  return s.length;
}

function buildAttrs(name, attrs) {
  if (attrs.length === 0) return '';
  const counts = new Map();
  for (const [aname] of attrs) {
    const key = aname.toLowerCase();
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  const tagAttrs = TAG_ATTRS[name] || null;
  let out = '';
  for (const [aname, aval] of attrs) {
    const key = aname.toLowerCase();
    if (counts.get(key) > 1) continue; // case-folded duplicates dropped entirely
    if (!GLOBAL_ATTRS.has(key) && !(tagAttrs && tagAttrs.has(key))) continue;
    const dec = decodeEntitiesFull(aval);
    if (key === 'href' || key === 'src') {
      const stripped = dec.replace(/[\x00-\x20]+/g, '');
      if (!(/^#[\w.-]+$/.test(stripped) || isValidAddress(stripped))) continue;
      out += ' ' + key + '="' + escapeAttr(stripped) + '"';
    } else {
      out += ' ' + key + '="' + escapeAttr(dec) + '"';
    }
  }
  return out;
}

function sanitizeHtml(input) {
  const out = [];
  const stack = [];
  const n = input.length;
  let i = 0;
  while (i < n) {
    const lt = input.indexOf('<', i);
    if (lt === -1) {
      out.push(escapeText(input.slice(i)));
      break;
    }
    if (lt > i) out.push(escapeText(input.slice(i, lt)));
    const parsed = parseTag(input, lt);
    if (!parsed) {
      out.push('&lt;');
      i = lt + 1;
      continue;
    }
    i = parsed.end;
    const t = parsed.token;
    if (t.type === 'drop') continue;
    if (t.type === 'close') {
      const name = t.name;
      if (!ALLOWED_TAGS.has(name) || VOID_TAGS.has(name)) continue; // banned/unknown/extra close
      const idx = stack.lastIndexOf(name);
      if (idx === -1) continue;
      while (stack.length > idx) out.push('</' + stack.pop() + '>');
      continue;
    }
    const name = t.name;
    if (BANNED_TAGS.has(name)) {
      if (!t.selfClosing) i = skipBannedSubtree(input, i, name);
      continue;
    }
    if (!ALLOWED_TAGS.has(name)) continue; // unknown tag: drop shell, keep inner text
    const attrStr = buildAttrs(name, t.attrs);
    if (VOID_TAGS.has(name)) {
      out.push('<' + name + attrStr + '>');
      continue;
    }
    if (t.selfClosing) {
      out.push('<' + name + attrStr + '></' + name + '>');
      continue;
    }
    out.push('<' + name + attrStr + '>');
    stack.push(name);
  }
  while (stack.length > 0) out.push('</' + stack.pop() + '>');
  return out.join('');
}

/* ============================== CSS sanitizer ============================== */

const CSS_COLOR_RE = /^#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})$/i;
const CSS_COLOR_WORDS = new Set([
  'black', 'white', 'red', 'blue', 'green', 'gold', 'navy', 'teal', 'gray', 'transparent',
]);
const CSS_VALIDATORS = {
  color: (v) => CSS_COLOR_RE.test(v) || CSS_COLOR_WORDS.has(v.toLowerCase()),
  'background-color': (v) => CSS_COLOR_RE.test(v) || CSS_COLOR_WORDS.has(v.toLowerCase()),
  'border-color': (v) => CSS_COLOR_RE.test(v) || CSS_COLOR_WORDS.has(v.toLowerCase()),
  'font-weight': (v) => /^(?:normal|bold|[1-9]00)$/.test(v.toLowerCase()),
  opacity: (v) => /^(?:0|1|0?\.\d{1,2})$/.test(v),
  'text-align': (v) => /^(?:left|center|right|justify)$/.test(v.toLowerCase()),
};

function stripCssComments(s) {
  let out = '';
  let i = 0;
  while (i < s.length) {
    const j = s.indexOf('/*', i);
    if (j === -1) {
      out += s.slice(i);
      break;
    }
    out += s.slice(i, j);
    const k = s.indexOf('*/', j + 2);
    if (k === -1) break; // unterminated comment swallows the rest
    i = k + 2;
  }
  return out;
}

function decodeCssEscapes(s) {
  return s.replace(/\\([0-9a-fA-F]{1,6})\s?|\\([\s\S])/g, (m, hex, ch) => {
    if (hex !== undefined) {
      const cp = parseInt(hex, 16);
      if (cp === 0 || cp > 0x10ffff) return '\ufffd';
      return String.fromCodePoint(cp);
    }
    if (ch === '\n' || ch === '\r' || ch === '\f') return '';
    return ch;
  });
}

function sanitizeCss(input) {
  let cur = input;
  for (let round = 0; round < 4; round += 1) {
    const next = decodeCssEscapes(stripCssComments(cur));
    if (next === cur) break;
    cur = next;
  }
  const kept = new Map(); // name -> { value, order }
  let order = 0;
  for (const decl of cur.split(';')) {
    const colon = decl.indexOf(':');
    if (colon === -1) continue;
    const name = decl.slice(0, colon).trim().toLowerCase();
    const value = decl.slice(colon + 1).trim();
    if (!name || !value) continue;
    const validator = CSS_VALIDATORS[name];
    if (!validator || !validator(value)) continue;
    if (kept.has(name)) {
      kept.get(name).value = value; // later declaration wins
    } else {
      order += 1;
      kept.set(name, { value, order });
    }
  }
  return [...kept.entries()]
    .sort((a, b) => a[1].order - b[1].order)
    .map(([name, entry]) => name + ':' + entry.value + ';')
    .join('');
}

/* ============================== graph cycles ============================== */

function compareCycles(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i += 1) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return a.length - b.length;
}

function findCycles(nodes, edges) {
  const adj = new Map();
  const rev = new Map();
  const ensure = (map, id) => {
    if (!map.has(id)) map.set(id, new Set());
    return map.get(id);
  };
  for (const id of nodes) { ensure(adj, id); ensure(rev, id); }
  for (const [from, tos] of edges) {
    for (const to of tos) {
      ensure(adj, from).add(to);
      ensure(adj, to);
      ensure(rev, to).add(from);
      ensure(rev, from);
    }
  }
  const sorted = [...adj.keys()].sort();
  const rank = new Map(sorted.map((id, i) => [id, i]));
  const cycles = [];
  const seen = new Set();
  for (const s of sorted) {
    const sRank = rank.get(s);
    // nodes ranked above s that can still reach s: anything else is a dead end
    const canReach = new Set();
    const queue = [s];
    const seenRev = new Set([s]);
    while (queue.length > 0) {
      const cur = queue.pop();
      for (const prev of rev.get(cur)) {
        if (rank.get(prev) > sRank && !seenRev.has(prev)) {
          seenRev.add(prev);
          canReach.add(prev);
          queue.push(prev);
        }
      }
    }
    const path = [s];
    const inPath = new Set([s]);
    const dfs = (cur) => {
      for (const nb of adj.get(cur)) {
        if (nb === s) {
          const cyc = [...path, s];
          const key = cyc.join(KEY_SEP);
          if (!seen.has(key)) {
            seen.add(key);
            cycles.push(cyc);
          }
        } else if (canReach.has(nb) && !inPath.has(nb)) {
          inPath.add(nb);
          path.push(nb);
          dfs(nb);
          path.pop();
          inPath.delete(nb);
        }
      }
    };
    dfs(s);
  }
  cycles.sort(compareCycles);
  return cycles;
}

/* ============================== template cleaning ============================== */

function cleanNode(value, removed, inHeaders) {
  if (Array.isArray(value)) return value.map((v) => cleanNode(v, removed, false));
  if (!isPlainObject(value)) return value;
  const kept = [];
  for (const k of Object.keys(value)) {
    if (RESERVED_KEYS.has(k)) {
      removed.keys += 1;
      continue;
    }
    kept.push(k);
  }
  let droppedNames = null;
  if (inHeaders) {
    const counts = new Map();
    for (const k of kept) {
      const folded = k.toLowerCase();
      counts.set(folded, (counts.get(folded) || 0) + 1);
    }
    droppedNames = new Set();
    for (const [folded, count] of counts) {
      if (count > 1) droppedNames.add(folded);
    }
  }
  const out = {};
  for (const k of kept) {
    if (droppedNames && droppedNames.has(k.toLowerCase())) {
      removed.headers += 1;
      continue;
    }
    const v = value[k];
    if (k === 'callbackUrl' || k === 'archiveUrl') {
      if (isValidAddress(v)) out[k] = v;
      else removed.addresses += 1;
      continue;
    }
    if (k === 'hashAlgorithm') {
      if (typeof v === 'string') {
        const norm = v.replace(/\s+/g, '').toLowerCase();
        if (norm === 'sha256' || norm === 'sha384' || norm === 'sha512') out[k] = norm;
        else removed.policies += 1;
      } else {
        out[k] = cleanNode(v, removed, false);
      }
      continue;
    }
    if (k === 'annotationHtml' || k === 'summaryHtml') {
      out[k] = typeof v === 'string' ? sanitizeHtml(v) : cleanNode(v, removed, false);
      continue;
    }
    if (k === 'sealStyle') {
      out[k] = typeof v === 'string' ? sanitizeCss(v) : cleanNode(v, removed, false);
      continue;
    }
    if (k === 'callbackHeaders' && isPlainObject(v)) {
      out[k] = cleanNode(v, removed, true);
      continue;
    }
    out[k] = cleanNode(v, removed, false);
  }
  return out;
}

function normalizeFieldCode(code) {
  return code.trim().replace(/[\s-]+/g, '-').toUpperCase();
}

function analyzeTemplates(config) {
  const duplicates = [];
  const cycles = [];
  const templates = isPlainObject(config) && Array.isArray(config.templates) ? config.templates : [];
  const byTenant = new Map();
  for (const t of templates) {
    if (!isPlainObject(t) || typeof t.tenant !== 'string') continue;
    if (!byTenant.has(t.tenant)) byTenant.set(t.tenant, []);
    byTenant.get(t.tenant).push(t);
  }
  for (const [tenant, list] of byTenant) {
    const codeMap = new Map();
    const ids = [];
    const edges = new Map();
    for (const t of list) {
      if (typeof t.id !== 'string') continue;
      ids.push(t.id);
      if (Array.isArray(t.fields)) {
        for (const f of t.fields) {
          if (!isPlainObject(f) || typeof f.code !== 'string') continue;
          const code = normalizeFieldCode(f.code);
          if (!code) continue;
          if (!codeMap.has(code)) codeMap.set(code, []);
          codeMap.get(code).push(t.id);
        }
      }
      if (Array.isArray(t.blocks)) {
        for (const b of t.blocks) {
          if (typeof b !== 'string') continue;
          if (!edges.has(t.id)) edges.set(t.id, []);
          edges.get(t.id).push(b);
        }
      }
    }
    for (const [code, owners] of codeMap) {
      if (owners.length >= 2) {
        duplicates.push({ tenant, code, templates: [...owners].sort() });
      }
    }
    cycles.push(...findCycles(ids, edges));
  }
  duplicates.sort((a, b) => {
    if (a.tenant !== b.tenant) return a.tenant < b.tenant ? -1 : 1;
    if (a.code !== b.code) return a.code < b.code ? -1 : 1;
    return 0;
  });
  const seenCycles = new Set();
  const uniqCycles = [];
  for (const cyc of cycles) {
    const key = cyc.join(KEY_SEP);
    if (!seenCycles.has(key)) {
      seenCycles.add(key);
      uniqCycles.push(cyc);
    }
  }
  uniqCycles.sort(compareCycles);
  return { duplicates, cycles: uniqCycles };
}

export function cleanTemplates(value) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanNode(value, removed, false);
  const { duplicates, cycles } = analyzeTemplates(config);
  return {
    ok: true,
    config,
    removed,
    duplicate_fields: duplicates,
    approval_cycles: cycles,
  };
}

/* ============================== package audit ============================== */

function isValidRefPath(p) {
  if (typeof p !== 'string' || p.length === 0) return false;
  if (CONTROL_RE.test(p)) return false;
  if (p.startsWith('/') || p.includes('\\')) return false;
  if (/^[a-zA-Z]:/.test(p)) return false;
  for (const seg of p.split('/')) {
    if (seg === '' || seg === '.' || seg === '..') return false;
  }
  return true;
}

function walkFiles(root) {
  const out = [];
  const rec = (rel) => {
    let ents;
    try {
      ents = readdirSync(rel ? join(root, rel) : root, { withFileTypes: true });
    } catch {
      return;
    }
    for (const ent of ents) {
      const r = rel ? rel + '/' + ent.name : ent.name;
      if (ent.isDirectory()) rec(r);
      else if (ent.isFile()) out.push(r);
    }
  };
  rec('');
  out.sort();
  return out;
}

const SRI_BYTES = { sha256: 32, sha384: 48, sha512: 64 };
const WEAK_ALGOS = new Set(['md2', 'md5', 'sha1']);

function classifyIntegrity(integrity, content) {
  const tokens = String(integrity).split(/\s+/).filter(Boolean);
  const strong = [];
  let weak = 0;
  for (const token of tokens) {
    const m = /^([A-Za-z0-9]+)-(.+)$/.exec(token);
    if (!m) return 'malformed';
    const algo = m[1].toLowerCase();
    if (SRI_BYTES[algo]) strong.push([algo, m[2]]);
    else if (WEAK_ALGOS.has(algo)) weak += 1;
    else return 'malformed';
  }
  if (strong.length === 0) return weak > 0 ? 'weak' : 'malformed';
  const digests = new Map();
  let sawMismatch = false;
  for (const [algo, b64] of strong) {
    const buf = Buffer.from(b64, 'base64');
    if (buf.length !== SRI_BYTES[algo] || buf.toString('base64') !== b64) return 'malformed';
    if (!digests.has(algo)) digests.set(algo, createHash(algo).update(content).digest());
    if (buf.equals(digests.get(algo))) return null; // one matching strong digest is enough
    sawMismatch = true;
  }
  return sawMismatch ? 'mismatch' : 'malformed';
}

const CREDENTIAL_RE = /SIGN_DEMO_[A-Z0-9]{16,}/g;

function findSourceMapUrl(content) {
  const re = /\/\/#[ \t]*sourceMappingURL=([^\s]+)|\/\*#[ \t]*sourceMappingURL=([\s\S]*?)\*\//g;
  let m;
  let last = null;
  while ((m = re.exec(content)) !== null) {
    last = m[1] !== undefined ? m[1] : m[2].trim();
  }
  return last;
}

function loadSourceMap(root, rel, url) {
  try {
    if (url.startsWith('data:')) {
      const comma = url.indexOf(',');
      if (comma === -1) return null;
      const meta = url.slice(5, comma);
      const data = url.slice(comma + 1);
      const text = /;base64/i.test(meta)
        ? Buffer.from(data, 'base64').toString('utf8')
        : pctDecodeFull(data);
      return JSON.parse(text);
    }
    const clean = pctDecodeFull(url.split('#')[0].split('?')[0]);
    if (!clean) return null;
    const abs = resolve(dirname(join(root, rel)), clean);
    return JSON.parse(readFileSync(abs, 'utf8'));
  } catch {
    return null;
  }
}

const B64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_VALUES = new Map([...B64_CHARS].map((c, i) => [c, i]));

function decodeVlq(str, pos) {
  let result = 0;
  let shift = 0;
  let p = pos;
  while (p < str.length) {
    const digit = B64_VALUES.get(str[p]);
    if (digit === undefined) return null;
    p += 1;
    result += (digit & 31) << shift;
    if ((digit & 32) === 0) break;
    shift += 5;
    if (shift > 35) return null;
  }
  const negative = (result & 1) === 1;
  const value = result >> 1;
  return { value: negative ? -value : value, pos: p };
}

function parseMappings(mappings) {
  const lines = [];
  if (typeof mappings !== 'string') return lines;
  let src = 0;
  let srcLine = 0;
  let srcCol = 0;
  for (const lineStr of mappings.split(';')) {
    const segs = [];
    let genCol = 0;
    let pos = 0;
    while (pos < lineStr.length) {
      const fields = [];
      let ok = true;
      while (pos < lineStr.length && lineStr[pos] !== ',') {
        const r = decodeVlq(lineStr, pos);
        if (!r) { ok = false; break; }
        fields.push(r.value);
        pos = r.pos;
      }
      if (pos < lineStr.length && lineStr[pos] === ',') pos += 1;
      if (!ok) break; // corrupted line: skip it, keep parsing later lines
      if (fields.length === 0) continue;
      if (fields.length === 1) {
        genCol += fields[0];
        segs.push({ col: genCol, src: -1, srcLine: 0, srcCol: 0 });
        continue;
      }
      if (fields.length < 4) break; // corrupted segment: skip rest of the line
      genCol += fields[0];
      src += fields[1];
      srcLine += fields[2];
      srcCol += fields[3];
      segs.push({ col: genCol, src, srcLine, srcCol });
    }
    lines.push(segs);
  }
  return lines;
}

const mappingsCache = new WeakMap();

function lookupMap(map, line0, col0) {
  if (!isPlainObject(map)) return null;
  if (Array.isArray(map.sections)) {
    let best = null;
    for (const sec of map.sections) {
      if (!isPlainObject(sec) || !isPlainObject(sec.offset)) continue;
      const ol = Number(sec.offset.line) || 0;
      const oc = Number(sec.offset.column) || 0;
      if (ol > line0 || (ol === line0 && oc > col0)) continue;
      if (!best || ol > best.ol || (ol === best.ol && oc > best.oc)) best = { sec, ol, oc };
    }
    if (!best) return null;
    const relLine = line0 - best.ol;
    const relCol = relLine === 0 ? col0 - best.oc : col0;
    return lookupMap(best.sec.map, relLine, relCol);
  }
  let lines = mappingsCache.get(map);
  if (!lines) {
    lines = parseMappings(map.mappings);
    mappingsCache.set(map, lines);
  }
  if (line0 >= lines.length) return null;
  const segs = lines[line0];
  let lo = 0;
  let hi = segs.length - 1;
  let ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (segs[mid].col <= col0) { ans = mid; lo = mid + 1; }
    else hi = mid - 1;
  }
  if (ans === -1 || segs[ans].src < 0) return null;
  return { map, src: segs[ans].src, line: segs[ans].srcLine, column: segs[ans].srcCol };
}

function computeLineStarts(content) {
  const starts = [0];
  for (let i = 0; i < content.length; i += 1) {
    if (content[i] === '\n') starts.push(i + 1);
  }
  return starts;
}

function lineOfPosition(starts, idx) {
  let lo = 0;
  let hi = starts.length - 1;
  let ans = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (starts[mid] <= idx) { ans = mid; lo = mid + 1; }
    else hi = mid - 1;
  }
  return ans;
}

function joinSourceRoot(root, src) {
  return root.endsWith('/') ? root + src : root + '/' + src;
}

export function auditPackage(directory) {
  const root = resolve(directory);
  const manifest = JSON.parse(readFileSync(join(root, 'signing-package.json'), 'utf8'));
  const entries = isPlainObject(manifest.entries) ? manifest.entries : {};
  const modules = isPlainObject(manifest.modules) ? manifest.modules : {};
  const flows = isPlainObject(manifest.flows) ? manifest.flows : {};
  const hasOwn = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);

  const fileStatus = (rel) => {
    try {
      return lstatSync(join(root, rel)).isFile() ? 'ok' : 'missing';
    } catch {
      return 'missing';
    }
  };

  const broken = [];
  const brokenSeen = new Set();
  const addBroken = (kind, location, ref) => {
    const key = kind + KEY_SEP + location + KEY_SEP + ref;
    if (brokenSeen.has(key)) return;
    brokenSeen.add(key);
    broken.push({ kind, location, ref });
  };
  const checkPath = (p, location) => {
    if (!isValidRefPath(p)) {
      addBroken('invalid_path', location, String(p));
      return false;
    }
    if (fileStatus(p) !== 'ok') {
      addBroken('missing_file', location, p);
      return false;
    }
    return true;
  };

  const entryFiles = [];
  const moduleFiles = [];
  for (const [name, rec] of Object.entries(entries)) {
    if (!isPlainObject(rec)) continue;
    if (typeof rec.file === 'string' && checkPath(rec.file, 'entries.' + name + '.file')) {
      entryFiles.push(rec.file);
    }
    if (Array.isArray(rec.imports)) {
      rec.imports.forEach((mod, i) => {
        if (typeof mod === 'string' && !hasOwn(modules, mod)) {
          addBroken('unknown_module', 'entries.' + name + '.imports[' + i + ']', mod);
        }
      });
    }
  }
  for (const [name, rec] of Object.entries(modules)) {
    if (!isPlainObject(rec)) continue;
    if (typeof rec.file === 'string' && checkPath(rec.file, 'modules.' + name + '.file')) {
      moduleFiles.push(rec.file);
    }
    if (Array.isArray(rec.imports)) {
      rec.imports.forEach((mod, i) => {
        if (typeof mod === 'string' && !hasOwn(modules, mod)) {
          addBroken('unknown_module', 'modules.' + name + '.imports[' + i + ']', mod);
        }
      });
    }
  }
  for (const [name, rec] of Object.entries(flows)) {
    if (!isPlainObject(rec)) continue;
    if (typeof rec.entry === 'string' && !hasOwn(entries, rec.entry)) {
      addBroken('unknown_entry', 'flows.' + name + '.entry', rec.entry);
    }
    if (isPlainObject(rec.components)) {
      for (const [cname, mod] of Object.entries(rec.components)) {
        if (typeof mod === 'string' && !hasOwn(modules, mod)) {
          addBroken('unknown_module', 'flows.' + name + '.components.' + cname, mod);
        }
      }
    }
    if (Array.isArray(rec.assets)) {
      rec.assets.forEach((asset, i) => {
        if (typeof asset === 'string') checkPath(asset, 'flows.' + name + '.assets[' + i + ']');
      });
    }
  }
  broken.sort((a, b) => {
    if (a.kind !== b.kind) return a.kind < b.kind ? -1 : 1;
    if (a.location !== b.location) return a.location < b.location ? -1 : 1;
    if (a.ref !== b.ref) return a.ref < b.ref ? -1 : 1;
    return 0;
  });

  // orphan assets
  const used = new Set();
  for (const rec of Object.values(entries)) {
    if (isPlainObject(rec) && typeof rec.file === 'string') used.add(rec.file);
  }
  for (const rec of Object.values(modules)) {
    if (isPlainObject(rec) && typeof rec.file === 'string') used.add(rec.file);
  }
  for (const rec of Object.values(flows)) {
    if (isPlainObject(rec) && Array.isArray(rec.assets)) {
      for (const asset of rec.assets) if (typeof asset === 'string') used.add(asset);
    }
  }
  const orphans = [];
  for (const f of walkFiles(root)) {
    if (f === 'signing-package.json') continue;
    if (/\.map$/i.test(f)) continue;
    if (!used.has(f)) orphans.push(f);
  }

  // SRI checks
  const sri = [];
  const sriSeen = new Set();
  const addSri = (file, kind) => {
    const key = file + KEY_SEP + kind;
    if (sriSeen.has(key)) return;
    sriSeen.add(key);
    sri.push({ file, kind });
  };
  const checkSri = (file, integrity, required) => {
    if (!isValidRefPath(file) || fileStatus(file) !== 'ok') return; // broken refs already cover these
    if (integrity === undefined || integrity === null
        || (typeof integrity === 'string' && integrity.trim() === '')) {
      if (required) addSri(file, 'missing');
      return;
    }
    if (typeof integrity !== 'string') {
      addSri(file, 'malformed');
      return;
    }
    let content;
    try {
      content = readFileSync(join(root, file));
    } catch {
      return;
    }
    const issue = classifyIntegrity(integrity, content);
    if (issue) addSri(file, issue);
  };
  for (const rec of Object.values(entries)) {
    if (isPlainObject(rec) && typeof rec.file === 'string') checkSri(rec.file, rec.integrity, true);
  }
  for (const rec of Object.values(modules)) {
    if (isPlainObject(rec) && typeof rec.file === 'string') checkSri(rec.file, rec.integrity, false);
  }
  sri.sort((a, b) => {
    if (a.file !== b.file) return a.file < b.file ? -1 : 1;
    return a.kind < b.kind ? -1 : a.kind > b.kind ? 1 : 0;
  });

  // module dependency cycles
  const modEdges = new Map();
  for (const [name, rec] of Object.entries(modules)) {
    if (!isPlainObject(rec) || !Array.isArray(rec.imports)) continue;
    for (const im of rec.imports) {
      if (typeof im !== 'string') continue;
      if (!modEdges.has(name)) modEdges.set(name, []);
      modEdges.get(name).push(im);
    }
  }
  const moduleCycles = findCycles(Object.keys(modules), modEdges);

  // credential locations with sourcemap traceback
  const creds = [];
  const scriptFiles = new Set([...entryFiles, ...moduleFiles]);
  for (const rel of scriptFiles) {
    if (!/\.(?:js|mjs|cjs)$/i.test(rel)) continue;
    let content;
    try {
      content = readFileSync(join(root, rel), 'utf8');
    } catch {
      continue;
    }
    const mapUrl = findSourceMapUrl(content);
    const map = mapUrl ? loadSourceMap(root, rel, mapUrl) : null;
    const starts = computeLineStarts(content);
    const re = new RegExp(CREDENTIAL_RE.source, 'g');
    let m;
    while ((m = re.exec(content)) !== null) {
      const line0 = lineOfPosition(starts, m.index);
      const col0 = m.index - starts[line0];
      let source = null;
      let sourceLine = null;
      let sourceColumn = null;
      let confirmed = false;
      if (map) {
        const hit = lookupMap(map, line0, col0);
        if (hit) {
          const sources = Array.isArray(hit.map.sources) ? hit.map.sources : [];
          const srcName = typeof sources[hit.src] === 'string' ? sources[hit.src] : null;
          if (srcName !== null) {
            source = typeof hit.map.sourceRoot === 'string' && hit.map.sourceRoot
              ? joinSourceRoot(hit.map.sourceRoot, srcName)
              : srcName;
            sourceLine = hit.line + 1;
            sourceColumn = hit.column;
            const sc = Array.isArray(hit.map.sourcesContent) ? hit.map.sourcesContent[hit.src] : null;
            if (typeof sc === 'string') {
              const row = sc.split(/\r\n|\r|\n/)[hit.line];
              if (typeof row === 'string' && row.substr(hit.column, m[0].length) === m[0]) {
                confirmed = true;
              }
            }
          }
        }
      }
      creds.push({
        file: rel,
        line: line0 + 1,
        column: col0,
        source,
        source_line: sourceLine,
        source_column: sourceColumn,
        confirmed,
      });
    }
  }
  creds.sort((a, b) => {
    if (a.file !== b.file) return a.file < b.file ? -1 : 1;
    if (a.line !== b.line) return a.line - b.line;
    return a.column - b.column;
  });

  return {
    ok: true,
    orphan_assets: orphans,
    broken_refs: broken,
    sri_issues: sri,
    module_cycles: moduleCycles,
    credential_locations: creds,
  };
}

export function benchmark(configPath, directory) {
  const t0 = process.hrtime.bigint();
  const c = cleanTemplates(JSON.parse(readFileSync(configPath, 'utf8')));
  const a = auditPackage(directory);
  const sec = Number(process.hrtime.bigint() - t0) / 1e9;
  return {
    ok: true,
    templates: Array.isArray(c.config.templates) ? c.config.templates.length : 0,
    removed: c.removed,
    duplicate_fields: c.duplicate_fields.length,
    approval_cycles: c.approval_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Math.round(sec * 1e6) / 1e6,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean' && a) return cleanTemplates(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit' && a) return auditPackage(a);
  if (cmd === 'bench' && a && b) return benchmark(a, b);
  throw new Error('usage: node signguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (err) {
    console.error(err.message);
    process.exit(1);
  }
}
