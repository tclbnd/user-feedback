import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ============================================================
 * Part 1 - microgrid storage dispatch policy purification
 * ========================================================== */

const ch = String.fromCharCode;
const BS = ch(92);          // backslash
const NL = ch(10);          // line feed
const CR = ch(13);          // carriage return
const NUL = ch(0);          // NUL

const MODES = new Set(['PEAK_SHAVE', 'FREQ_REG', 'ISLAND', 'BLACK_START', 'STANDBY']);
const SIG_ALGS = new Set(['ed25519', 'es256', 'sm2-sm3']);
const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const BLOCKED_TLDS = new Set([
  'localhost', 'local', 'internal', 'intranet', 'lan', 'home', 'corp',
  'test', 'example', 'invalid', 'private',
]);

// control / zero-width character classes built without literal escapes
const CTRL_RE = new RegExp('[' + ch(0) + '-' + ch(0x1f) + ch(0x7f) + '-' + ch(0x9f) + ']');
const ZERO_WIDTH_RE = new RegExp('[' + ch(0x200b) + '-' + ch(0x200f) + ch(0x2060) + ch(0xfeff) + ']');
const WS_RE = /\s/;
const HEADER_BAD_RE = new RegExp('[' + CR + NL + NUL + ']');

function hasBadChar(s) {
  return CTRL_RE.test(s) || ZERO_WIDTH_RE.test(s) || WS_RE.test(s) || s.includes(BS);
}

/** Repeatedly percent-decode until a fixed point; null on malformed encoding. */
function decodeAll(s) {
  let cur = s;
  for (let i = 0; i < 8; i++) {
    let next;
    try { next = decodeURIComponent(cur); } catch { return null; }
    if (next === cur) return next;
    cur = next;
  }
  return cur;
}

function hasTraversal(decoded) {
  const pathPart = decoded.split(/[?#]/)[0];
  if (pathPart.includes('//')) return true;
  const segs = pathPart.split('/');
  for (const seg of segs) if (seg === '.' || seg === '..') return true;
  return false;
}

function isPrivateV4(p) {
  const a = p[0];
  const b = p[1];
  if (a === 0) return true;                  // 0.0.0.0/8 zero segment
  if (a === 10) return true;                 // private
  if (a === 127) return true;                // loopback
  if (a === 169 && b === 254) return true;   // link-local
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && (b === 168 || b === 0)) return true;
  if (a === 198 && (b === 18 || b === 19 || b === 51)) return true;
  if (a === 203 && b === 0 && p[2] === 113) return true;
  if (a === 100 && b >= 64 && b <= 127) return true; // CGNAT
  if (a >= 224) return true;                 // multicast / reserved
  return false;
}

/** Expand an IPv6 literal to 8 lowercase hextets; null when malformed. */
function expandV6(raw) {
  let h = String(raw).replace(/^\[|\]$/g, '').toLowerCase();
  if (!h || h.includes('%')) return null;
  const v4 = h.match(/(\d{1,3}(?:\.\d{1,3}){3})$/);
  if (v4) {
    const p = v4[1].split('.').map(Number);
    if (p.some(n => n > 255)) return null;
    const rep =
      ((p[0] << 8) | p[1]).toString(16).padStart(4, '0') + ':' +
      ((p[2] << 8) | p[3]).toString(16).padStart(4, '0');
    h = h.slice(0, v4.index) + rep;
  }
  if (!/^[0-9a-f:]+$/.test(h)) return null;
  const dc = (h.match(/::/g) || []).length;
  if (dc > 1) return null;
  let groups;
  if (dc === 1) {
    const parts = h.split('::');
    const lg = parts[0] ? parts[0].split(':') : [];
    const rg = parts[1] ? parts[1].split(':') : [];
    if (lg.length + rg.length > 7) return null;
    groups = lg.concat(new Array(8 - lg.length - rg.length).fill('0'), rg);
  } else {
    groups = h.split(':');
  }
  if (groups.length !== 8 || !groups.every(g => /^[0-9a-f]{1,4}$/.test(g))) return null;
  return groups.map(g => g.padStart(4, '0')).join(':');
}

function ipv6Public(raw) {
  const e = expandV6(raw);
  if (!e) return false;
  const g = e.split(':');
  if (e === '0000:0000:0000:0000:0000:0000:0000:0000') return false; // ::
  if (e === '0000:0000:0000:0000:0000:0000:0000:0001') return false; // ::1
  if (e.startsWith('0000:0000:0000:0000:0000:ffff:')) return false;  // ::ffff:
  if (e.startsWith('0000:0000:0000:0000:0000:0000:')) return false;  // ::/96 compat
  if (g[0][0] === 'f' && g[0][1] === 'e' &&
      (g[0][2] === '8' || g[0][2] === '9' || g[0][2] === 'a' || g[0][2] === 'b')) return false; // fe80::/10
  if (g[0][0] === 'f' && (g[0][1] === 'c' || g[0][1] === 'd')) return false; // ULA fc00::/7
  if (g[0].startsWith('ff')) return false;                          // multicast
  if (g[0] === '2001' && g[1] === '0000') return false;             // Teredo
  if (g[0] === '2002') return false;                                // 6to4
  if (g[0] === '2001' && g[1] === '0db8') return false;             // documentation
  if (g[0] === '0064' && g[1] === 'ff9b' && g[2] === '0000' && g[3] === '0000') return false; // NAT64
  if (g[0] === '0100' && g[1] === '0000') return false;             // discard 100::/64
  return true;
}

function hostIsPublic(host) {
  if (!host || typeof host !== 'string') return false;
  const h = host.toLowerCase();
  if (h.includes(':')) return ipv6Public(h);
  if (h === 'localhost') return false;
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(h)) {
    const parts = h.split('.');
    if (parts.some(p => p.length > 1 && p[0] === '0')) return false; // octal disguise
    const nums = parts.map(Number);
    if (nums.some(n => n > 255)) return false;
    return !isPrivateV4(nums);
  }
  if (/^\d+$/.test(h)) return false;                                  // integer disguise
  if (/^[0-9a-fx.]+$/.test(h) && /[a-fx]/.test(h)) return false;      // hex/mixed disguise
  const tld = h.split('.').pop();
  if (BLOCKED_TLDS.has(tld)) return false;
  return true;
}

/** Safe in-station absolute path (for topology/curve links). */
function isSafeRelative(s) {
  if (typeof s !== 'string' || !s.startsWith('/') || s.startsWith('//')) return false;
  if (hasBadChar(s)) return false;
  const d = decodeAll(s);
  if (d === null || hasBadChar(d) || d.includes('//')) return false;
  if (hasTraversal(d)) return false;
  return true;
}

/** Public https URL only. */
function isSafeHttps(s) {
  if (typeof s !== 'string' || !/^https:\/\//i.test(s)) return false;
  if (hasBadChar(s)) return false;
  let u;
  try { u = new URL(s); } catch { return false; }
  if (u.protocol !== 'https:' || u.username || u.password) return false;
  if (u.port && (!/^\d{1,5}$/.test(u.port) || Number(u.port) > 65535)) return false;
  const host = u.hostname.replace(/^\[|\]$/g, '');
  if (!hostIsPublic(host)) return false;
  const d = decodeAll(u.pathname);
  if (d === null || d.includes(BS) || CTRL_RE.test(d) || ZERO_WIDTH_RE.test(d)) return false;
  if (hasTraversal(d)) return false;
  return true;
}

function validateEndpoint(value, kind, rem) {
  const ok = typeof value === 'string' &&
    (kind === 'hook' ? isSafeHttps(value) : isSafeHttps(value) || isSafeRelative(value));
  if (!ok) { rem.endpoints++; return undefined; }
  return value;
}

/* ---------------- HTML purification ---------------- */

const DANGEROUS_TAGS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'link', 'meta', 'base',
  'form', 'noscript', 'template', 'svg', 'math',
]);
const ALLOWED_TAGS = new Set([
  'a', 'b', 'i', 'em', 'strong', 'u', 's', 'p', 'br', 'hr', 'div', 'span',
  'ul', 'ol', 'li', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'img', 'code', 'pre', 'blockquote',
  'dl', 'dt', 'dd', 'small', 'sub', 'sup', 'caption', 'colgroup', 'col',
]);
const VOID_TAGS = new Set(['br', 'hr', 'img', 'col']);
const ALLOWED_ATTR = new Set(['class', 'id', 'title', 'alt', 'colspan', 'rowspan', 'href', 'src']);
const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: ch(0xa9),
  reg: ch(0xae), trade: ch(0x2122), hellip: ch(0x2026), mdash: ch(0x2014),
  ndash: ch(0x2013), lsquo: ch(0x2018), rsquo: ch(0x2019), ldquo: ch(0x201c),
  rdquo: ch(0x201d), deg: ch(0xb0), plus: '+',
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#x?[0-9a-f]+|[a-z][a-z0-9]*);?/gi, (m, code) => {
    if (code[0] === '#') {
      const cp = (code[1] === 'x' || code[1] === 'X')
        ? parseInt(code.slice(1), 16) : parseInt(code.slice(1), 10);
      if (!Number.isFinite(cp) || cp < 0 || cp > 0x10ffff) return m;
      try { return String.fromCodePoint(cp); } catch { return m; }
    }
    const k = code.toLowerCase();
    return Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, k) ? NAMED_ENTITIES[k] : m;
  });
}

function decodeToFixpoint(s) {
  let cur = s;
  for (let i = 0; i < 10; i++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) return cur;
    cur = next;
  }
  return cur;
}

function escapeText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function escapeAttr(s) {
  return escapeText(s).replace(/"/g, '&quot;');
}

const TAG_RE = new RegExp('^<' + BS + 's*(/)?' + BS + 's*([a-zA-Z][a-zA-Z0-9:-]*)' + BS + 's*([^>]*?)' + BS + 's*/?>', 'y');
const ATTR_RE = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*(?:=\s*("([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
const SUBTREE_RE_CACHE = new Map();

function subtreeRegex(tag) {
  let re = SUBTREE_RE_CACHE.get(tag);
  if (!re) {
    re = new RegExp('<' + BS + 's*(/?)' + BS + 's*' + tag + '(?=[' + BS + 's/>])[^>]*>', 'gi');
    SUBTREE_RE_CACHE.set(tag, re);
  }
  return re;
}

function skipSubtree(s, from, tag) {
  const re = subtreeRegex(tag);
  re.lastIndex = from;
  let depth = 1;
  let m;
  while ((m = re.exec(s))) {
    if (m[1]) { if (--depth === 0) return re.lastIndex; }
    else depth++;
  }
  return s.length;
}

function parseAttributes(raw, tag) {
  const kept = [];
  let m;
  ATTR_RE.lastIndex = 0;
  while ((m = ATTR_RE.exec(raw))) {
    const name = m[1].toLowerCase();
    const val = m[3] !== undefined ? m[3] : (m[4] !== undefined ? m[4] : (m[5] !== undefined ? m[5] : ''));
    if (name.startsWith('on') || name === 'style' || !ALLOWED_ATTR.has(name)) continue;
    if (name === 'href') {
      if (tag !== 'a') continue;
      if (!/^#[\w.-]+$/.test(val) && !isSafeHttps(val) && !isSafeRelative(val)) continue;
    } else if (name === 'src') {
      if (tag !== 'img') continue;
      if (!isSafeHttps(val) && !isSafeRelative(val)) continue;
    }
    kept.push(name + '="' + escapeAttr(val) + '"');
  }
  return kept;
}

function sanitizeHtml(input) {
  const s = decodeToFixpoint(String(input));
  const n = s.length;
  const out = [];
  const stack = [];
  let i = 0;
  while (i < n) {
    if (s[i] !== '<') {
      const next = s.indexOf('<', i);
      const end = next < 0 ? n : next;
      out.push(escapeText(s.slice(i, end)));
      i = end;
      continue;
    }
    if (s.startsWith('<!--', i)) {
      const e = s.indexOf('-->', i + 4);
      i = e < 0 ? n : e + 3;
      continue;
    }
    if (s.startsWith('<![CDATA[', i)) {
      const e = s.indexOf(']]>', i + 9);
      i = e < 0 ? n : e + 3;
      continue;
    }
    if (s.startsWith('<!', i) || s.startsWith('<?', i)) {
      const e = s.indexOf('>', i + 2);
      i = e < 0 ? n : e + 1;
      continue;
    }
    TAG_RE.lastIndex = i;
    const m = TAG_RE.exec(s);
    if (!m) { out.push(escapeText(s[i])); i++; continue; }
    i += m[0].length;
    const closing = !!m[1];
    const tag = m[2].toLowerCase();
    if (DANGEROUS_TAGS.has(tag)) {
      if (!closing) i = skipSubtree(s, i, tag);
      continue;
    }
    if (closing) {
      const idx = stack.lastIndexOf(tag);
      if (idx >= 0) {
        while (stack.length > idx) out.push('</' + stack.pop() + '>');
      }
      continue;
    }
    if (ALLOWED_TAGS.has(tag)) {
      const attrs = parseAttributes(m[3], tag);
      out.push('<' + tag + (attrs.length ? ' ' + attrs.join(' ') : '') + '>');
      if (!VOID_TAGS.has(tag)) stack.push(tag);
    }
    /* unknown-but-benign tags are unwrapped: children keep flowing */
  }
  while (stack.length) out.push('</' + stack.pop() + '>');
  return out.join('');
}

/* ---------------- CSS purification ---------------- */

const ALLOWED_CSS_PROPS = new Set([
  'color', 'background', 'background-color', 'border', 'border-color',
  'border-width', 'border-style', 'border-radius', 'border-collapse',
  'border-spacing', 'font', 'font-family', 'font-size', 'font-weight',
  'font-style', 'text-align', 'text-decoration', 'text-transform',
  'line-height', 'letter-spacing', 'white-space', 'vertical-align',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'width', 'height', 'min-width', 'max-width', 'min-height', 'max-height',
  'display', 'visibility', 'opacity', 'box-shadow', 'table-layout',
  'caption-side', 'empty-cells', 'float', 'clear', 'list-style',
]);

const CSS_COMMENT_RE = new RegExp('/' + BS + '*[' + BS + 's' + BS + 'S]*?' + BS + '*/', 'g');
const CSS_HEX_ESC_RE = new RegExp(BS + BS + '[0-9a-fA-F]{1,6}' + BS + 's?', 'g');
const CSS_ESC_ANY_RE = new RegExp(BS + BS + '(.)', 'g');
const CSS_FN_RE = new RegExp('url' + BS + 's*' + BS + '(|image-set' + BS + 's*' + BS + '(|expression' + BS + 's*' + BS + '(|behavior|-moz-binding', 'i');

function isSafeCssValue(v) {
  if (!v) return false;
  const low = v.toLowerCase();
  if (low.includes('@')) return false;
  if (CSS_FN_RE.test(low)) return false;
  if (low.includes('javascript:') || low.includes('vbscript:') ||
      low.includes('data:') || low.includes('file:') || low.includes('blob:')) return false;
  if (v.includes('<') || v.includes('>') || v.includes(BS) ||
      v.includes('/*') || v.includes('*/')) return false;
  return true;
}

function sanitizeCss(input) {
  let s = decodeToFixpoint(String(input));
  s = s.replace(CSS_COMMENT_RE, '');                          // comment obfuscation
  s = s.replace(CSS_HEX_ESC_RE, (m) => {                      // backslash hex escapes
    const cp = parseInt(m.slice(1).trim(), 16);
    return cp ? String.fromCodePoint(cp) : '';
  });
  s = s.replace(CSS_ESC_ANY_RE, '$1');
  const kept = [];
  for (const piece of s.split(';')) {
    const decl = piece.trim();
    if (!decl || decl.startsWith('@')) continue;
    const ci = decl.indexOf(':');
    if (ci < 0) continue;
    const prop = decl.slice(0, ci).trim().toLowerCase();
    const val = decl.slice(ci + 1).trim();
    if (!/^[a-z-]+$/.test(prop) || !ALLOWED_CSS_PROPS.has(prop)) continue;
    if (!isSafeCssValue(val)) continue;
    kept.push(prop + ': ' + val);
  }
  return kept.join('; ');
}

/* ---------------- emsHeaders ---------------- */

function sanitizeHeaders(val, rem) {
  if (val === null || typeof val !== 'object' || Array.isArray(val)) return val;
  const lowerCount = new Map();
  const entries = [];
  for (const k of Object.keys(val)) {
    if (RESERVED_KEYS.has(k)) { rem.keys++; continue; }
    const lk = k.toLowerCase();
    lowerCount.set(lk, (lowerCount.get(lk) || 0) + 1);
    entries.push([k, lk, val[k]]);
  }
  const out = {};
  for (const [k, lk, v] of entries) {
    if ((lowerCount.get(lk) || 0) > 1 || HEADER_BAD_RE.test(k)) { rem.headers++; continue; }
    if (typeof v !== 'string' || HEADER_BAD_RE.test(v)) { rem.headers++; continue; }
    out[k] = v;
  }
  return out;
}

/* ---------------- recursive walker ---------------- */

function walk(v, rem) {
  if (Array.isArray(v)) return v.map(x => walk(x, rem));
  if (v === null || typeof v !== 'object') return v;
  const out = {};
  for (const k of Object.keys(v)) {
    if (RESERVED_KEYS.has(k)) { rem.keys++; continue; }
    const val = v[k];
    if (k === 'dispatchHookUrl') {
      const r = validateEndpoint(val, 'hook', rem);
      if (r !== undefined) out[k] = r;
    } else if (k === 'topologyViewUrl' || k === 'curveReportUrl') {
      const r = validateEndpoint(val, 'view', rem);
      if (r !== undefined) out[k] = r;
    } else if (k === 'dispatchModes') {
      if (!Array.isArray(val)) { out[k] = walk(val, rem); continue; }
      const seen = new Set();
      const arr = [];
      for (const it of val) {
        const up = typeof it === 'string' ? it.trim().toUpperCase() : '';
        if (MODES.has(up)) {
          if (!seen.has(up)) { seen.add(up); arr.push(up); }
        } else rem.modes++;
      }
      out[k] = arr;
    } else if (k === 'cmdSigAlg') {
      if (typeof val !== 'string') { rem.policies++; continue; }
      const norm = val.trim().toLowerCase();
      if (SIG_ALGS.has(norm)) out[k] = norm;
      else rem.policies++;
    } else if (k === 'emsHeaders') {
      out[k] = sanitizeHeaders(val, rem);
    } else if ((k === 'alarmBoardHtml' || k === 'shiftNoteHtml') && typeof val === 'string') {
      out[k] = sanitizeHtml(val);
    } else if (k === 'boardCss' && typeof val === 'string') {
      out[k] = sanitizeCss(val);
    } else {
      out[k] = walk(val, rem);
    }
  }
  return out;
}

/* ---------------- topology checks ---------------- */

function normalizeFeeder(v) {
  if (typeof v !== 'string') return null;
  const s = v.trim();
  if (!s) return null;
  return s.replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function findSimpleCycles(adj) {
  const nodes = [...adj.keys()].sort();
  const cycles = [];
  for (const start of nodes) {
    const path = [];
    const onPath = new Set();
    const dfs = (u) => {
      path.push(u);
      onPath.add(u);
      for (const w of adj.get(u) || []) {
        if (w === start) cycles.push([...path]);
        else if (w > start && !onPath.has(w)) dfs(w);
      }
      path.pop();
      onPath.delete(u);
    };
    dfs(start);
  }
  return cycles;
}

function topologyCheck(stations) {
  const byZone = new Map();
  const zoneOf = new Map();
  for (const st of stations) {
    if (st === null || typeof st !== 'object') continue;
    const zone = String(st.zone ?? '');
    const sid = String(st.stationId ?? '');
    if (sid) zoneOf.set(sid, zone);
    const code = normalizeFeeder(st.feederCode);
    if (code === null) continue;
    if (!byZone.has(zone)) byZone.set(zone, new Map());
    const m = byZone.get(zone);
    if (!m.has(code)) m.set(code, { feederCode: code, stationIds: [] });
    if (sid) m.get(code).stationIds.push(sid);
  }
  const duplicate_feeders = [];
  for (const [zone, m] of byZone) {
    for (const [code, e] of m) {
      if (e.stationIds.length > 1) {
        duplicate_feeders.push({ zone, feederCode: code, stationIds: e.stationIds });
      }
    }
  }
  duplicate_feeders.sort((a, b) => {
    if (a.zone !== b.zone) return a.zone < b.zone ? -1 : 1;
    return a.feederCode < b.feederCode ? -1 : a.feederCode > b.feederCode ? 1 : 0;
  });

  const graphs = new Map();
  const addEdge = (zone, a, b) => {
    if (!graphs.has(zone)) graphs.set(zone, new Map());
    const g = graphs.get(zone);
    if (!g.has(a)) g.set(a, new Set());
    g.get(a).add(b);
    if (!g.has(b)) g.set(b, new Set());
  };
  for (const st of stations) {
    if (st === null || typeof st !== 'object') continue;
    const a = String(st.stationId ?? '');
    if (!a) continue;
    const raw = Array.isArray(st.backupFor) ? st.backupFor : (st.backupFor != null ? [st.backupFor] : []);
    for (const item of raw) {
      const b = String(item ?? '');
      if (!b) continue;
      if (zoneOf.has(a) && zoneOf.get(a) === zoneOf.get(b)) addEdge(zoneOf.get(a), a, b);
    }
  }
  const interconnect_cycles = [];
  for (const [zone, adj] of graphs) {
    for (const cyc of findSimpleCycles(adj)) {
      interconnect_cycles.push({ zone, cycle: cyc });
    }
  }
  interconnect_cycles.sort((a, b) => {
    if (a.zone !== b.zone) return a.zone < b.zone ? -1 : 1;
    const x = a.cycle;
    const y = b.cycle;
    const len = Math.min(x.length, y.length);
    for (let i = 0; i < len; i++) {
      if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
    }
    return x.length - y.length;
  });
  return { duplicate_feeders, interconnect_cycles };
}

export function cleanGridConfig(val) {
  const removed = { endpoints: 0, modes: 0, headers: 0, keys: 0, policies: 0 };
  const config = walk(val, removed);
  const topo = topologyCheck(Array.isArray(val?.stations) ? val.stations : []);
  return { ok: true, config, removed, ...topo };
}

/* ============================================================
 * Part 2 - grid control console static bundle audit
 * ========================================================== */

/** Normalize a manifest-relative reference; null when absolute / escaping root. */
function safeRel(p) {
  if (typeof p !== 'string' || p === '' || p.includes(NUL)) return null;
  const norm = p.replace(/\\/g, '/');
  if (norm.startsWith('/')) return null;
  const out = [];
  for (const seg of norm.split('/')) {
    if (seg === '..') {
      if (!out.length) return null;
      out.pop();
    } else if (seg !== '.' && seg !== '') out.push(seg);
  }
  return out.length ? out.join('/') : null;
}

function listFilesRecursive(root) {
  const out = [];
  const stack = [''];
  while (stack.length) {
    const rel = stack.pop();
    const abs = rel ? join(root, rel) : root;
    let entries;
    try { entries = readdirSync(abs, { withFileTypes: true }); } catch { continue; }
    for (const e of entries) {
      const r = rel ? rel + '/' + e.name : e.name;
      if (e.isDirectory()) stack.push(r);
      else if (e.isFile()) out.push(r);
    }
  }
  return out;
}

function checkSri(bundle, rel, sri, buf, issues) {
  if (sri === undefined || sri === null || sri === '') {
    issues.push({ bundle, path: rel, reason: 'missing' });
    return;
  }
  if (typeof sri !== 'string') {
    issues.push({ bundle, path: rel, reason: 'malformed' });
    return;
  }
  const m = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/i.exec(sri);
  if (!m) {
    const w = /^([a-z0-9]+)-/i.exec(sri);
    const reason = w && !/^sha(256|384|512)$/i.test(w[1]) ? 'weak_algorithm' : 'malformed';
    issues.push({ bundle, path: rel, reason });
    return;
  }
  const alg = m[1].toLowerCase();
  const b64 = m[2];
  if (b64.length % 4 !== 0 || /=[^=]/.test(b64)) {
    issues.push({ bundle, path: rel, reason: 'malformed' });
    return;
  }
  const digest = createHash(alg).update(buf).digest();
  const got = Buffer.from(b64, 'base64');
  if (got.length !== digest.length || !got.equals(digest)) {
    issues.push({ bundle, path: rel, reason: 'mismatch' });
  }
}

/* ---------------- SourceMap v3 VLQ ---------------- */

const B64CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64IDX = new Int16Array(128).fill(-1);
for (let i = 0; i < 64; i++) B64IDX[B64CHARS.charCodeAt(i)] = i;

function decodeVLQ(s, pos) {
  let result = 0;
  let shift = 0;
  let cont;
  do {
    const c = s.charCodeAt(pos++);
    const v = c < 128 ? B64IDX[c] : -1;
    if (v < 0) throw new Error('bad vlq');
    cont = v & 32;
    result += (v & 31) << shift;
    shift += 5;
  } while (cont);
  const neg = result & 1;
  result >>= 1;
  return [neg ? -result : result, pos];
}

/** Parse mappings into per-generated-line segments; corrupt rows are isolated. */
function parseMappings(mappings) {
  const rows = String(mappings ?? '').split(';');
  const lines = new Array(rows.length);
  let srcIdx = 0, srcLine = 0, srcCol = 0;
  for (let r = 0; r < rows.length; r++) {
    const row = rows[r];
    const segs = [];
    lines[r] = segs;
    if (!row) continue;
    let pos = 0;
    let genCol = 0;
    try {
      while (pos < row.length) {
        if (row[pos] === ',') { pos++; continue; }
        const [d1, p1] = decodeVLQ(row, pos);
        pos = p1;
        genCol += d1;
        let si = null, sl = null, sc = null;
        if (pos < row.length && row[pos] !== ',') {
          const [d2, p2] = decodeVLQ(row, pos); pos = p2;
          const [d3, p3] = decodeVLQ(row, pos); pos = p3;
          const [d4, p4] = decodeVLQ(row, pos); pos = p4;
          srcIdx += d2; srcLine += d3; srcCol += d4;
          si = srcIdx; sl = srcLine; sc = srcCol;
          if (pos < row.length && row[pos] !== ',') {
            const [, p5] = decodeVLQ(row, pos); pos = p5; // name delta
          }
        }
        segs.push([genCol, si, sl, sc]);
      }
    } catch {
      /* bad-line isolation: keep segments already decoded on this row */
    }
  }
  return lines;
}

function buildMapIndex(map, seen, depth) {
  const blocks = [];
  if (!map || typeof map !== 'object' || seen.has(map) || depth > 16) return blocks;
  seen.add(map);
  if (typeof map.mappings === 'string') {
    blocks.push({
      offset: { line: 0, column: 0 },
      lines: parseMappings(map.mappings),
      sources: Array.isArray(map.sources) ? map.sources : [],
      sourcesContent: Array.isArray(map.sourcesContent) ? map.sourcesContent : [],
      sourceRoot: typeof map.sourceRoot === 'string' ? map.sourceRoot : '',
    });
  }
  if (Array.isArray(map.sections)) {
    for (const sec of map.sections) {
      const off = sec?.offset;
      const sub = buildMapIndex(sec?.map, seen, depth + 1);
      for (const b of sub) {
        blocks.push({
          offset: {
            line: (off?.line || 0) + b.offset.line,
            column: (off?.column || 0) + b.offset.column,
          },
          lines: b.lines, sources: b.sources, sourcesContent: b.sourcesContent, sourceRoot: b.sourceRoot,
        });
      }
    }
  }
  return blocks;
}

function lookupMapping(blocks, genLine0, genCol0) {
  for (let bi = blocks.length - 1; bi >= 0; bi--) {
    const b = blocks[bi];
    const line = genLine0 - b.offset.line;
    if (line < 0) continue;
    const col = line === 0 ? genCol0 - b.offset.column : genCol0;
    if (col < 0) continue;
    const row = b.lines[line];
    if (!row) continue;
    let hit = null;
    for (const seg of row) {
      if (seg[0] <= col && seg[1] !== null) hit = seg;
      else if (seg[0] > col) break;
    }
    if (hit) return { block: b, srcIdx: hit[1], srcLine: hit[2], srcCol: hit[3] };
  }
  return null;
}

const MAP_REF_RE = new RegExp(
  '(?:' + '//[#@]' + BS + 's*sourceMappingURL=([^' + BS + 's*]+)|/' + BS + '*[#@]' + BS +
  's*sourceMappingURL=([^*]+?)' + BS + 's*' + BS + '*/)', 'g');
const CRED_RE = /GRID_KEY_[A-Z0-9]{16,}/g;

function loadSourceMap(text, scriptRel, fileCache) {
  MAP_REF_RE.lastIndex = 0;
  let ref = null;
  let m;
  while ((m = MAP_REF_RE.exec(text))) ref = (m[1] ?? m[2] ?? '').trim();
  if (!ref) return null;
  let jsonText = null;
  let mapDir = scriptRel.includes('/') ? scriptRel.slice(0, scriptRel.lastIndexOf('/')) : '';
  if (ref.startsWith('data:')) {
    const ci = ref.indexOf(',');
    if (ci < 0) return null;
    const meta = ref.slice(5, ci);
    const payload = ref.slice(ci + 1);
    try {
      jsonText = meta.includes('base64')
        ? Buffer.from(payload, 'base64').toString('utf8')
        : decodeURIComponent(payload);
    } catch { return null; }
  } else {
    const clean = ref.split(/[?#]/)[0];
    const rel = safeRel(mapDir ? mapDir + '/' + clean : clean);
    if (!rel || !fileCache.has(rel)) return null;
    const buf = fileCache.get(rel);
    if (!buf) return null;
    mapDir = rel.includes('/') ? rel.slice(0, rel.lastIndexOf('/')) : '';
    jsonText = buf.toString('utf8');
  }
  let map;
  try { map = JSON.parse(jsonText); } catch { return null; }
  return { blocks: buildMapIndex(map, new Set(), 0), mapDir };
}

function resolveSourceName(name, sourceRoot, mapDir) {
  let n = String(name ?? '');
  if (sourceRoot) {
    n = /^[a-z]+:\/\//i.test(sourceRoot)
      ? sourceRoot.replace(/\/$/, '') + '/' + n
      : sourceRoot + n;
  }
  if (/^[a-z]+:\/\//i.test(n) || n.startsWith('/')) return n;
  const rel = safeRel(mapDir ? mapDir + '/' + n : n);
  return rel ?? n;
}

function findCredentials(allFiles, root, manifest) {
  const fileSet = new Set(allFiles);
  const mapCache = new Map();
  const readMap = (rel) => {
    if (!mapCache.has(rel)) {
      let buf = null;
      try { buf = readFileSync(join(root, rel)); } catch { /* absent */ }
      mapCache.set(rel, buf);
    }
    return mapCache.get(rel);
  };
  const locations = [];
  const scripts = [];
  for (const spec of Object.values(manifest.bundles || {})) {
    if (spec?.script && typeof spec.script === 'string') {
      const rel = safeRel(spec.script);
      if (rel && fileSet.has(rel) && !scripts.includes(rel)) scripts.push(rel);
    }
  }
  for (const rel of scripts) {
    let text;
    try { text = readFileSync(join(root, rel), 'utf8'); } catch { continue; }
    const lineStarts = [0];
    for (let i = 0; i < text.length; i++) if (text[i] === NL) lineStarts.push(i + 1);
    const lineOf = (idx) => {
      let lo = 0, hi = lineStarts.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (lineStarts[mid] <= idx) lo = mid;
        else hi = mid - 1;
      }
      return lo;
    };
    const loaded = loadSourceMap(text, rel, { has: (r) => fileSet.has(r), get: readMap });
    CRED_RE.lastIndex = 0;
    let cm;
    while ((cm = CRED_RE.exec(text))) {
      const idx = cm.index;
      const token = cm[0];
      const gl = lineOf(idx);
      const gc = idx - lineStarts[gl];
      const entry = {
        file: rel,
        line: gl + 1,
        column: gc + 1,
        source: null,
        source_line: null,
        source_column: null,
        confirmed: false,
      };
      if (loaded) {
        const hit = lookupMapping(loaded.blocks, gl, gc);
        if (hit) {
          const name = hit.block.sources[hit.srcIdx];
          entry.source = resolveSourceName(name, hit.block.sourceRoot, loaded.mapDir);
          entry.source_line = hit.srcLine + 1;
          entry.source_column = hit.srcCol + 1;
          const content = hit.block.sourcesContent[hit.srcIdx];
          if (typeof content === 'string') {
            const srcLines = content.split(NL);
            const row = srcLines[hit.srcLine];
            entry.confirmed = !!row && row.slice(hit.srcCol, hit.srcCol + token.length) === token;
          }
        }
      }
      locations.push(entry);
    }
  }
  locations.sort((a, b) => {
    if (a.file !== b.file) return a.file < b.file ? -1 : 1;
    return a.line - b.line || a.column - b.column;
  });
  return locations;
}

export function auditGridUi(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'grid-ui-manifest.json'), 'utf8'));
  const allFiles = listFilesRecursive(root);
  const fileSet = new Set(allFiles);
  const broken_refs = [];
  const sri_issues = [];
  const used = new Set();
  const adj = new Map();

  for (const id of Object.keys(manifest.bundles || {})) {
    const spec = manifest.bundles[id] || {};
    const refs = [];
    if (typeof spec.script === 'string' && spec.script) refs.push(spec.script);
    if (Array.isArray(spec.assets)) {
      for (const a of spec.assets) if (typeof a === 'string' && a) refs.push(a);
    }
    for (const r of refs) {
      const rel = safeRel(r);
      if (!rel || !fileSet.has(rel)) broken_refs.push({ bundle: id, path: r });
      else used.add(rel);
    }
    if (typeof spec.script === 'string' && spec.script) {
      const rel = safeRel(spec.script);
      if (rel && fileSet.has(rel)) {
        const buf = readFileSync(join(root, rel));
        checkSri(id, rel, spec.sri, buf, sri_issues);
        const imp = new Set();
        if (Array.isArray(spec.imports)) {
          for (const im of spec.imports) {
            if (typeof im !== 'string' || !im) continue;
            const ir = safeRel(im);
            if (ir) imp.add(ir);
          }
        }
        adj.set(rel, new Set([...(adj.get(rel) || []), ...imp]));
      }
    }
  }
  for (const targets of adj.values()) {
    for (const t of targets) if (!adj.has(t)) adj.set(t, new Set());
  }
  const module_cycles = findSimpleCycles(adj).sort((x, y) => {
    const len = Math.min(x.length, y.length);
    for (let i = 0; i < len; i++) if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
    return x.length - y.length;
  });

  const orphan_assets = allFiles
    .filter(f => f !== 'grid-ui-manifest.json' && !f.endsWith('.map') && !used.has(f))
    .sort();

  broken_refs.sort((a, b) => {
    if (a.bundle !== b.bundle) return a.bundle < b.bundle ? -1 : 1;
    return a.path < b.path ? -1 : a.path > b.path ? 1 : 0;
  });
  sri_issues.sort((a, b) => {
    if (a.bundle !== b.bundle) return a.bundle < b.bundle ? -1 : 1;
    return a.path < b.path ? -1 : a.path > b.path ? 1 : 0;
  });

  const credential_locations = findCredentials(allFiles, root, manifest);

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanGridConfig(src), a = auditGridUi(dir);
  return {
    ok: true, stations: (c.config.stations || []).length, removed: c.removed,
    duplicate_feeders: c.duplicate_feeders.length, interconnect_cycles: c.interconnect_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanGridConfig(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditGridUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node gridguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
