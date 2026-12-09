import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, realpathSync } from 'node:fs';
import { join, resolve, posix } from 'node:path';
import { pathToFileURL } from 'node:url';

/* =========================================================================
 * Shared constants
 * ========================================================================= */

const ZONES = new Set(['ULTRA_LOW', 'FROZEN', 'CHILLED', 'COOL', 'AMBIENT']);
const SEAL_ALGS = new Set(['ed25519', 'es256', 'rsa-pss-sha256']);
const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

const BLOCK_TLDS = new Set([
  'local', 'localhost', 'internal', 'lan', 'home', 'corp', 'test',
  'invalid', 'example', 'onion', 'arpa',
]);

/* =========================================================================
 * Endpoint validation
 * ========================================================================= */

// eslint-disable-next-line no-control-regex
const FORBIDDEN_CHAR_RE = /[\u0000-\u001F\u007F-\u009F\u00A0\uFEFF\u200B-\u200F\u2028\u2029]|\s/;

function pctDecodeOnce(s) {
  return s.replace(/%([0-9a-fA-F]{2})/g, (m, hex) => String.fromCharCode(parseInt(hex, 16)));
}

function fullyDecode(s) {
  let cur = s;
  // Decode to fixpoint so arbitrary encoding depth cannot hide traversal or
  // control characters. Each round strictly removes '%' pairs, so iterations
  // are bounded by the original length; a hard cap guards pathological input.
  const maxRounds = Math.max(64, s.length);
  for (let i = 0; i < maxRounds && cur.includes('%'); i++) {
    const next = pctDecodeOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function hasMalformedPercent(s) {
  return /%(?![0-9a-fA-F]{2})/.test(s);
}

function pathIsClean(s) {
  if (s.includes('\\')) return false;
  // Only the path is inspected (query/fragment excluded by the caller).
  // An internal empty segment means an embedded '//'; '.'/'..' are traversal.
  const segments = s.split('/');
  for (let i = 0; i < segments.length; i++) {
    const seg = segments[i];
    if (seg === '.' || seg === '..') return false;
    if (seg === '' && i !== 0 && i !== segments.length - 1) return false;
  }
  return true;
}

function rawAndDecodedPathClean(s) {
  if (!pathIsClean(s)) return false;
  const d = fullyDecode(s);
  if (d !== s && !pathIsClean(d)) return false;
  return true;
}

function parseIPv4Strict(h) {
  const parts = h.split('.');
  if (parts.length !== 4) return null;
  const out = [];
  for (const p of parts) {
    if (!/^(0|[1-9][0-9]*)$/.test(p)) return null;
    const n = Number(p);
    if (n > 255) return null;
    out.push(n);
  }
  return out;
}

function isPublicIPv4(a) {
  const [x, b, c] = a;
  if (x === 0) return false;                             // 0.0.0.0/8 "this network"
  if (x === 10) return false;                            // private
  if (x === 127) return false;                           // loopback
  if (x === 169 && b === 254) return false;              // link-local
  if (x === 172 && b >= 16 && b <= 31) return false;     // private
  if (x === 192 && b === 168) return false;              // private
  if (x === 100 && b >= 64 && b <= 127) return false;    // CGNAT
  if (x === 192 && b === 0 && (c === 0 || c === 2)) return false;
  if (x === 198 && (b === 18 || b === 19)) return false; // benchmarking
  if (x === 198 && b === 51 && c === 100) return false;  // documentation
  if (x === 203 && b === 0 && c === 113) return false;   // documentation
  if (x === 192 && b === 88 && c === 99) return false;   // 6to4 relay anycast
  if (x >= 224) return false;                            // multicast + reserved 240/4
  return true;
}

function parseIPv6(s) {
  if (!s || s.length > 45 || s.includes('%')) return null;
  const halves = s.split('::');
  if (halves.length > 2) return null;
  const left = halves[0] === '' ? [] : halves[0].split(':');
  const right = halves.length === 2
    ? (halves[1] === '' ? [] : halves[1].split(':'))
    : [];
  const expand = (arr) => {
    const out = [];
    for (let i = 0; i < arr.length; i++) {
      const p = arr[i];
      if (p.includes('.')) {
        if (i !== arr.length - 1) return null;
        const ip = parseIPv4Strict(p);
        if (!ip) return null;
        out.push((ip[0] << 8) | ip[1]);
        out.push((ip[2] << 8) | ip[3]);
      } else {
        if (!/^[0-9a-fA-F]{1,4}$/.test(p)) return null;
        out.push(parseInt(p, 16));
      }
    }
    return out;
  };
  const L = expand(left);
  const R = expand(right);
  if (L === null || R === null) return null;
  let groups;
  if (halves.length === 2) {
    const fill = 8 - L.length - R.length;
    if (fill < 1) return null;
    groups = [...L, ...new Array(fill).fill(0), ...R];
  } else {
    if (L.length + R.length !== 8) return null;
    groups = [...L, ...R];
  }
  return groups.length === 8 ? groups : null;
}

function isPublicIPv6(g) {
  if (g.every((x) => x === 0)) return false;                       // ::
  const v6prefix = g[0];
  if (v6prefix === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0) {
    if (g[5] === 0 && g[6] === 0 && g[7] === 1) return false;      // ::1 loopback
    if (g[5] === 0xffff) return false;                             // ::ffff: mapped
    return false;                                                  // ::/96 legacy + compat
  }
  if ((v6prefix & 0xffc0) === 0xfe80) return false;                // fe80::/10 link-local
  if ((v6prefix & 0xfe00) === 0xfc00) return false;                // fc00::/7 ULA
  if ((v6prefix & 0xff00) === 0xff00) return false;                // ff00::/8 multicast
  if (v6prefix === 0x2001 && g[1] === 0) return false;             // 2001::/32 Teredo
  if (v6prefix === 0x2002) return false;                           // 2002::/16 6to4
  if (v6prefix === 0x2001 && g[1] === 0x0db8) return false;        // 2001:db8::/32 docs
  if (v6prefix === 0x0064 && g[1] === 0xff9b &&                    // 64:ff9b::/96 NAT64
      g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) return false;
  return (v6prefix & 0xe000) === 0x2000;                           // 2000::/3 global unicast
}

function hostIsSafe(host) {
  if (!host || host.includes('%')) return false;
  if (host[0] === '[') {
    if (host[host.length - 1] !== ']') return false;
    const groups = parseIPv6(host.slice(1, -1));
    return groups !== null && isPublicIPv6(groups);
  }
  if (/^[0-9.]+$/.test(host)) {
    const ip = parseIPv4Strict(host);
    return ip !== null && isPublicIPv4(ip);
  }
  if (/^[0-9a-fA-Fx.]+$/.test(host)) return false; // hex/octal/integer disguised IPv4
  const h = host.toLowerCase().replace(/\.$/, '');
  const labels = h.split('.');
  if (labels.length < 2) return false; // no single-label / intranet names
  for (const lab of labels) {
    if (!/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(lab)) return false;
  }
  const tld = labels[labels.length - 1];
  if (!/^[a-z]{2,}$/.test(tld)) return false;
  if (BLOCK_TLDS.has(tld) || h === 'localhost') return false;
  return true;
}

export function safeEndpoint(value, allowRelative) {
  if (typeof value !== 'string' || value.length === 0) return false;
  if (FORBIDDEN_CHAR_RE.test(value) || value.includes('\\')) return false;
  if (hasMalformedPercent(value)) return false;
  const decodedFull = fullyDecode(value);
  if (FORBIDDEN_CHAR_RE.test(decodedFull) || decodedFull.includes('\\')) return false;

  if (value[0] === '/') {
    if (!allowRelative || value[1] === '/') return false;
    return rawAndDecodedPathClean(value.split(/[?#]/)[0]);
  }
  if (!/^https:\/\//i.test(value)) return false;
  // Inspect the raw path component before URL normalization can hide traversal.
  const rawPath = value.replace(/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\/[^/]*/, '');
  if (!rawAndDecodedPathClean(rawPath.split(/[?#]/)[0])) return false;
  let u;
  try {
    u = new URL(value);
  } catch {
    return false;
  }
  if (u.protocol !== 'https:' || u.username !== '' || u.password !== '') return false;
  if (!hostIsSafe(u.hostname)) return false;
  if (!rawAndDecodedPathClean(u.pathname)) return false;
  return true;
}

/* =========================================================================
 * HTML sanitization (dispatchNoteHtml / alertBannerHtml)
 * ========================================================================= */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”',
};

function decodeHtmlEntities(s) {
  let cur = s;
  // Multi-round decode to fixpoint neutralizes layered entity encoding.
  // Bounded by input length to keep linear-ish work on pathological nesting.
  const maxRounds = Math.max(16, s.length);
  for (let round = 0; round < maxRounds; round++) {
    const next = cur.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);?/g, (m, code) => {
      if (code[0] === '#') {
        const n = code[1] === 'x' || code[1] === 'X'
          ? parseInt(code.slice(2), 16)
          : parseInt(code.slice(1), 10);
        return Number.isFinite(n) && n >= 0 ? String.fromCodePoint(n) : m;
      }
      const known = NAMED_ENTITIES[code.toLowerCase()];
      return known === undefined ? m : known;
    });
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const DANGER_TAGS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'link',
  'meta', 'base', 'noscript', 'template', 'svg', 'math', 'frame',
  'frameset', 'title', 'head',
]);
const VOID_TAGS = new Set(['br', 'hr', 'img', 'input', 'meta', 'link', 'base']);
// Explicit presentation whitelist: only these tags survive (unknown tags are
// unwrapped so their text content remains, dangerous tags drop their subtree).
const ALLOWED_TAGS = new Set([
  'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'cite', 'code', 'col',
  'colgroup', 'dd', 'del', 'div', 'dl', 'dt', 'em', 'figcaption', 'figure',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'ins', 'li', 'mark',
  'ol', 'p', 'pre', 'q', 'small', 'span', 'strong', 'sub', 'sup', 'table',
  'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul',
]);
const GLOBAL_SAFE_ATTRS = new Set(['class', 'id', 'title', 'alt']);
const ATTR_RE = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(\s*=\s*("[^"]*"|'[^']*'|[^\s>]+))?/g;

function escapeAttr(s) {
  return s.replace(/&/g, '&amp;').replace(/"/g, '&quot;');
}

function parseAttributes(raw) {
  const attrs = [];
  ATTR_RE.lastIndex = 0;
  let m;
  while ((m = ATTR_RE.exec(raw)) !== null) {
    let val = null;
    if (m[3] !== undefined) {
      val = m[3];
      if ((val[0] === '"' && val[val.length - 1] === '"') ||
          (val[0] === "'" && val[val.length - 1] === "'")) {
        val = val.slice(1, -1);
      }
    }
    attrs.push([m[1].toLowerCase(), val]);
  }
  return attrs;
}

export function sanitizeHtml(input) {
  if (typeof input !== 'string') return '';
  let s = decodeHtmlEntities(input);
  s = s.replace(/<!--[\s\S]*?-->/g, '').replace(/<!--[\s\S]*$/g, '');
  s = s.replace(/<!\[CDATA\[[\s\S]*?\]\]>/g, '');
  s = s.replace(/<![^>]*>/g, '');
  s = s.replace(/<\?[\s\S]*?\?>/g, '');

  let out = '';
  const stack = []; // { name, mode: 'keep' | 'unwrap' | 'suppress' }
  let i = 0;
  const suppressed = () => stack.some((f) => f.mode === 'suppress');

  while (i < s.length) {
    const lt = s.indexOf('<', i);
    if (lt === -1) {
      if (!suppressed()) out += s.slice(i);
      break;
    }
    if (lt > i && !suppressed()) out += s.slice(i, lt);

    if (s[lt + 1] === '/') {
      const gt = s.indexOf('>', lt + 2);
      if (gt === -1) break;
      const name = s.slice(lt + 2, gt).trim().toLowerCase();
      for (let k = stack.length - 1; k >= 0; k--) {
        if (stack[k].name === name) {
          const frame = stack[k];
          if (frame.mode === 'keep' && !VOID_TAGS.has(name)) out += `</${name}>`;
          stack.length = k;
          break;
        }
      }
      i = gt + 1;
      continue;
    }

    const gt = s.indexOf('>', lt + 1);
    if (gt === -1) {
      if (!suppressed()) out += s.slice(lt);
      break;
    }
    const tagBody = s.slice(lt + 1, gt);
    const nameMatch = /^([a-zA-Z][-a-zA-Z0-9:_]*)/.exec(tagBody);
    if (!nameMatch) {
      if (!suppressed()) out += s.slice(lt, gt + 1);
      i = gt + 1;
      continue;
    }
    const name = nameMatch[1].toLowerCase();
    const selfClosing = tagBody[tagBody.length - 1] === '/';
    const attrs = parseAttributes(tagBody.slice(nameMatch[0].length));

    let mode;
    if (suppressed() || DANGER_TAGS.has(name)) mode = 'suppress';
    else if (ALLOWED_TAGS.has(name)) mode = 'keep';
    else mode = 'unwrap';

    if (mode === 'keep') {
      const kept = [];
      let dropTag = false;
      for (const [an, av] of attrs) {
        if (an.startsWith('on') || an === 'style') continue;
        if (an === 'href') {
          if (name === 'a' && av !== null &&
              (/^#[\w.-]+$/.test(av) || safeEndpoint(av, true))) {
            kept.push(`href="${escapeAttr(av)}"`);
          }
          continue;
        }
        if (an === 'src') {
          if (name === 'img') {
            if (av !== null && safeEndpoint(av, true)) {
              kept.push(`src="${escapeAttr(av)}"`);
            } else {
              dropTag = true;
            }
          }
          continue;
        }
        if (GLOBAL_SAFE_ATTRS.has(an) && av !== null) {
          kept.push(`${an}="${escapeAttr(av)}"`);
        }
      }
      if (!dropTag) {
        out += `<${name}${kept.length ? ' ' + kept.join(' ') : ''}>`;
        if (!selfClosing && !VOID_TAGS.has(name)) stack.push({ name, mode });
      }
    } else if (mode === 'unwrap') {
      // Drop the tag itself but keep its inner content.
      if (!selfClosing && !VOID_TAGS.has(name)) stack.push({ name, mode });
    } else if (!selfClosing && !VOID_TAGS.has(name)) {
      stack.push({ name, mode });
    }
    i = gt + 1;
  }
  return out;
}

/* =========================================================================
 * CSS sanitization (labelCss)
 * ========================================================================= */

const CSS_ALLOWED = new Set([
  'color', 'background', 'background-color', 'font', 'font-family', 'font-size',
  'font-weight', 'font-style', 'font-variant', 'line-height', 'letter-spacing',
  'word-spacing', 'text-align', 'text-decoration', 'text-transform', 'text-indent',
  'text-shadow', 'white-space', 'vertical-align', 'border', 'border-width',
  'border-style', 'border-color', 'border-radius', 'border-top', 'border-right',
  'border-bottom', 'border-left', 'border-top-width', 'border-right-width',
  'border-bottom-width', 'border-left-width', 'border-top-style',
  'border-right-style', 'border-bottom-style', 'border-left-style',
  'border-top-color', 'border-right-color', 'border-bottom-color',
  'border-left-color', 'border-top-left-radius', 'border-top-right-radius',
  'border-bottom-left-radius', 'border-bottom-right-radius', 'padding',
  'padding-top', 'padding-right', 'padding-bottom', 'padding-left', 'margin',
  'margin-top', 'margin-right', 'margin-bottom', 'margin-left', 'width', 'height',
  'min-width', 'min-height', 'max-width', 'max-height', 'display', 'visibility',
  'opacity', 'box-shadow', 'table-layout', 'border-collapse', 'border-spacing',
  'caption-side', 'empty-cells', 'list-style', 'list-style-type',
  'list-style-position', 'object-fit', 'overflow', 'overflow-x', 'overflow-y',
  'position', 'top', 'right', 'bottom', 'left', 'z-index', 'float', 'clear',
  'transform', 'flex', 'flex-direction', 'flex-wrap', 'justify-content',
  'align-items', 'align-self', 'gap',
]);
const CSS_DANGER_VALUE = /url\s*\(|expression\s*\(|image-set\s*\(|behavior\s*:|-moz-binding|javascript:|vbscript:|data:|[<>]/i;

function stripCssEscapes(css) {
  return css
    .replace(/\\[0-9a-fA-F]{1,6}\s?/g, (m) => String.fromCharCode(parseInt(m.trim().slice(1), 16) || 0))
    .replace(/\\(.)/g, '$1');
}

export function sanitizeCss(input) {
  if (typeof input !== 'string') return '';
  // Comments removed first; backslash hex escapes are both stripped from the
  // output and decoded for a parallel danger check (so e.g. \75\72\6c cannot
  // smuggle a url(...) past the value filter).
  const noComments = input
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/\/\*[\s\S]*$/g, '');
  const kept = [];
  for (const rawChunk of noComments.split(';')) {
    const chunk = rawChunk
      .replace(/\\[0-9a-fA-F]{1,6}\s?/g, '')
      .replace(/\\./g, '')
      .trim();
    if (!chunk || /[{@}]/.test(chunk)) continue;
    const m = /^([a-zA-Z-][a-zA-Z0-9-]*)\s*:\s*(.+?)\s*$/.exec(chunk);
    if (!m) continue;
    const prop = m[1].toLowerCase();
    const value = m[2].trim();
    const decodedChunk = stripCssEscapes(rawChunk).toLowerCase();
    if (!CSS_ALLOWED.has(prop) ||
        CSS_DANGER_VALUE.test(value) ||
        CSS_DANGER_VALUE.test(decodedChunk)) {
      continue;
    }
    kept.push(`${prop}: ${value}`);
  }
  return kept.join('; ');
}

/* =========================================================================
 * Waybill recursive sanitization + depot topology
 * ========================================================================= */

function sanitizeGatewayHeaders(obj, rem) {
  const valid = [];
  for (const [k, v] of Object.entries(obj)) {
    if (typeof k !== 'string' || RESERVED_KEYS.has(k)) {
      rem.keys++;
      continue;
    }
    // eslint-disable-next-line no-control-regex
    if (typeof v !== 'string' || /[\r\n\0]/.test(k) || /[\r\n\0]/.test(v)) {
      rem.headers++;
      continue;
    }
    valid.push([k, v]);
  }
  const counts = new Map();
  for (const [k] of valid) counts.set(k.toLowerCase(), (counts.get(k.toLowerCase()) || 0) + 1);
  const out = {};
  for (const [k, v] of valid) {
    if (counts.get(k.toLowerCase()) > 1) {
      rem.headers++;
      continue;
    }
    out[k] = v;
  }
  return out;
}

function walk(v, rem) {
  if (Array.isArray(v)) return v.map((x) => walk(x, rem));
  if (v === null || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (RESERVED_KEYS.has(k)) {
      rem.keys++;
      continue;
    }
    if (k === 'telemetryHookUrl') {
      if (safeEndpoint(val, false)) out[k] = val;
      else rem.endpoints++;
    } else if (k === 'receiptViewUrl' || k === 'tempReportUrl') {
      if (safeEndpoint(val, true)) out[k] = val;
      else rem.endpoints++;
    } else if (k === 'tempZones') {
      if (Array.isArray(val)) {
        const zoned = [];
        const seen = new Set();
        for (const it of val) {
          const up = typeof it === 'string' ? it.trim().toUpperCase() : '';
          if (up && ZONES.has(up)) {
            if (!seen.has(up)) {
              seen.add(up);
              zoned.push(up);
            }
          } else {
            rem.zones++;
          }
        }
        out[k] = zoned;
      } else {
        out[k] = walk(val, rem);
      }
    } else if (k === 'sealSigAlg') {
      if (typeof val === 'string') {
        const norm = val.replace(/\s+/g, '').toLowerCase();
        if (SEAL_ALGS.has(norm)) out[k] = norm;
        else rem.policies++;
      } else {
        out[k] = walk(val, rem);
      }
    } else if (k === 'gatewayHeaders' && val !== null && typeof val === 'object' && !Array.isArray(val)) {
      out[k] = sanitizeGatewayHeaders(val, rem);
    } else if ((k === 'dispatchNoteHtml' || k === 'alertBannerHtml') && typeof val === 'string') {
      out[k] = sanitizeHtml(val);
    } else if (k === 'labelCss' && typeof val === 'string') {
      out[k] = sanitizeCss(val);
    } else {
      out[k] = walk(val, rem);
    }
  }
  return out;
}

function normalizeLot(code) {
  return code.trim().toUpperCase().replace(/\s+/g, '-').replace(/-+/g, '-');
}

function canonicalRotation(cycle) {
  let mi = 0;
  for (let i = 1; i < cycle.length; i++) if (cycle[i] < cycle[mi]) mi = i;
  return [...cycle.slice(mi), ...cycle.slice(0, mi)];
}

function enumerateCycles(adj) {
  const found = new Map();
  for (const start of Object.keys(adj).sort()) {
    const path = [start];
    const inPath = new Set([start]);
    const stack = [[adj[start], 0]];
    while (stack.length) {
      const frame = stack[stack.length - 1];
      const [neighbors, idx] = frame;
      if (idx >= neighbors.length) {
        inPath.delete(path.pop());
        stack.pop();
        continue;
      }
      const nb = neighbors[idx];
      frame[1]++;
      if (nb === start) {
        const cyc = canonicalRotation(path.slice());
        found.set(cyc.join('>'), cyc);
      } else if (nb > start && !inPath.has(nb) && adj[nb]) {
        path.push(nb);
        inPath.add(nb);
        stack.push([adj[nb], 0]);
      }
    }
  }
  return [...found.values()].sort((a, b) => {
    const n = Math.min(a.length, b.length);
    for (let i = 0; i < n; i++) {
      if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
    }
    return a.length - b.length;
  });
}

function topology(config) {
  const waybills = Array.isArray(config?.waybills) ? config.waybills : [];
  const lots = new Map();   // depot -> Map(normalized lot -> {lotCode, waybillIds})
  const depots = new Map(); // depot -> { ids:Set, edges:Map(id -> Set) }

  for (const w of waybills) {
    if (!w || typeof w !== 'object') continue;
    const depot = typeof w.depot === 'string' ? w.depot : null;
    const id = typeof w.waybillId === 'string' ? w.waybillId : null;
    if (!depot || !id) continue;

    if (typeof w.lotCode === 'string' && w.lotCode.trim() !== '') {
      let bucket = lots.get(depot);
      if (!bucket) {
        bucket = new Map();
        lots.set(depot, bucket);
      }
      const norm = normalizeLot(w.lotCode);
      let entry = bucket.get(norm);
      if (!entry) {
        entry = { depot, lotCode: norm, waybillIds: [] };
        bucket.set(norm, entry);
      }
      entry.waybillIds.push(id);
    }

    let d = depots.get(depot);
    if (!d) {
      d = { ids: new Set(), edges: new Map() };
      depots.set(depot, d);
    }
    d.ids.add(id);
    if (Array.isArray(w.handoffTo)) {
      let set = d.edges.get(id);
      for (const t of w.handoffTo) {
        if (typeof t !== 'string') continue;
        if (!set) {
          set = new Set();
          d.edges.set(id, set);
        }
        set.add(t);
      }
    }
  }

  const duplicate_lots = [];
  for (const depot of [...lots.keys()].sort()) {
    const bucket = lots.get(depot);
    for (const norm of [...bucket.keys()].sort()) {
      const entry = bucket.get(norm);
      if (entry.waybillIds.length > 1) duplicate_lots.push(entry);
    }
  }

  const handoff_cycles = [];
  for (const depot of [...depots.keys()].sort()) {
    const { ids, edges } = depots.get(depot);
    const adj = {};
    for (const [from, targets] of edges) {
      if (!ids.has(from)) continue;
      adj[from] = [...targets].filter((t) => ids.has(t)).sort();
    }
    for (const cycle of enumerateCycles(adj)) {
      handoff_cycles.push({ depot, cycle });
    }
  }
  return { duplicate_lots, handoff_cycles };
}

export function cleanWaybillConfig(val) {
  const removed = { endpoints: 0, zones: 0, headers: 0, keys: 0, policies: 0 };
  const config = walk(val, removed);
  const { duplicate_lots, handoff_cycles } = topology(config);
  return { ok: true, config, removed, duplicate_lots, handoff_cycles };
}

/* =========================================================================
 * Static package audit
 * ========================================================================= */

const SRI_ALGS = { sha256: 32, sha384: 48, sha512: 64 };

function listFiles(root, base = '') {
  const out = [];
  let entries;
  try {
    entries = readdirSync(join(root, base), { withFileTypes: true });
  } catch {
    return out;
  }
  for (const ent of entries) {
    const rel = base ? `${base}/${ent.name}` : ent.name;
    if (ent.isDirectory()) out.push(...listFiles(root, rel));
    else if (ent.isFile()) out.push(rel);
  }
  return out;
}

function inBounds(rel) {
  if (typeof rel !== 'string' || rel === '') return false;
  const norm = posix.normalize(rel);
  if (posix.isAbsolute(norm) || norm.startsWith('../') || norm === '..' || norm.includes('/../')) {
    return false;
  }
  return norm;
}

// Resolve a relative reference against a base *directory* using RFC 3986
// remove-dot-segments semantics (path.join uses different lexical rules).
function resolveRelative(baseDir, ref) {
  const basePath = baseDir === '.' ? '' : baseDir + '/';
  const combined = basePath + ref;
  const stack = [];
  for (const seg of combined.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      if (stack.length === 0) return null;
      stack.pop();
    } else {
      stack.push(seg);
    }
  }
  return stack.length ? stack.join('/') : null;
}

function checkIntegrity(integrity, buf) {
  if (integrity === undefined || integrity === null || typeof integrity !== 'string' || integrity === '') {
    return 'missing';
  }
  const m = /^([A-Za-z0-9.]+)-(.+)$/.exec(integrity);
  if (!m) return 'malformed';
  const alg = m[1].toLowerCase();
  const b64 = m[2];
  if (!SRI_ALGS[alg]) return 'weak_algorithm';
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(b64) || b64.length % 4 !== 0) return 'malformed';
  const expectedLen = Math.ceil(SRI_ALGS[alg] / 3) * 4;
  if (b64.length !== expectedLen) return 'malformed';
  const actual = createHash(alg).update(buf).digest('base64');
  return actual === b64 ? null : 'mismatch';
}

/* -------------------- SourceMap v3 handling -------------------- */

const B64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_INDEX = new Map([...B64_CHARS].map((c, i) => [c, i]));

function decodeVlqSegment(str, posRef) {
  let result = 0;
  let shift = 0;
  let continuation;
  do {
    if (posRef.pos >= str.length) throw new Error('truncated vlq');
    const digit = B64_INDEX.get(str[posRef.pos]);
    if (digit === undefined) throw new Error('bad vlq digit');
    posRef.pos++;
    continuation = digit & 32;
    result += (digit & 31) << shift;
    shift += 5;
  } while (continuation);
  const negative = result & 1;
  result >>= 1;
  return negative ? -result : result;
}

function parseMappings(mappings) {
  const lines = [];
  const rawLines = mappings.split(';');
  // VLQ running state persists across lines; only the generated column resets,
  // and an unparseable line must leave all state untouched for its successors.
  let sourceIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  for (const line of rawLines) {
    const segments = [];
    let genCol = 0;
    // Snapshot state so a partially decoded bad line rolls back completely.
    const snap = { sourceIdx, srcLine, srcCol, nameIdx };
    try {
      if (line.length > 0) {
        const fields = line.split(',');
        for (const field of fields) {
          if (field === '') throw new Error('empty field');
          const ref = { pos: 0 };
          genCol += decodeVlqSegment(field, ref);
          const seg = [genCol];
          if (ref.pos < field.length) {
            sourceIdx += decodeVlqSegment(field, ref);
            srcLine += decodeVlqSegment(field, ref);
            srcCol += decodeVlqSegment(field, ref);
            seg.push(sourceIdx, srcLine, srcCol);
            if (ref.pos < field.length) {
              nameIdx += decodeVlqSegment(field, ref);
              seg.push(nameIdx);
            }
          }
          segments.push(seg);
        }
      }
      lines.push(segments);
    } catch {
      sourceIdx = snap.sourceIdx;
      srcLine = snap.srcLine;
      srcCol = snap.srcCol;
      nameIdx = snap.nameIdx;
      lines.push(null); // isolated bad line: state retained for following lines
    }
  }
  return lines;
}

function lookupInParsed(parsed, line, col) {
  if (line < 0 || line >= parsed.length || parsed[line] === null) return null;
  const segments = parsed[line];
  let chosen = null;
  for (const seg of segments) {
    if (seg.length >= 4 && seg[0] <= col) chosen = seg;
    else if (seg[0] > col) break;
  }
  if (!chosen) return null;
  return { sourceIdx: chosen[1], srcLine: chosen[2], srcCol: chosen[3] };
}

function buildMapEntry(mapObject, root, baseDir, loading) {
  if (!mapObject || typeof mapObject !== 'object') return null;
  if (Array.isArray(mapObject.sections)) {
    const sections = [];
    for (const sec of mapObject.sections) {
      if (!sec || !sec.offset || typeof sec.offset.line !== 'number') continue;
      let child = sec.map;
      if (child === undefined && typeof sec.url === 'string') {
        const rel = resolveRelative(baseDir, sec.url);
        if (rel && inBounds(rel) && !loading.has(rel)) {
          child = loadMap(root, rel, loading);
        }
      }
      const built = buildMapEntry(child, root, baseDir, loading);
      if (built) {
        sections.push({
          line: sec.offset.line,
          column: sec.offset.column || 0,
          entry: built,
        });
      }
    }
    sections.sort((a, b) => (a.line - b.line) || (a.column - b.column));
    return { index: true, sections };
  }
  if (typeof mapObject.mappings !== 'string' || !Array.isArray(mapObject.sources)) return null;
  return {
    index: false,
    sources: mapObject.sources,
    sourcesContent: Array.isArray(mapObject.sourcesContent) ? mapObject.sourcesContent : null,
    parsed: parseMappings(mapObject.mappings),
  };
}

function loadMap(root, rel, loading) {
  if (loading.has(rel)) return null; // circular source-map protection
  loading.add(rel);
  try {
    const text = readFileSync(join(root, rel), 'utf8');
    return JSON.parse(text);
  } catch {
    return null;
  } finally {
    loading.delete(rel);
  }
}

function lookupEntry(entry, line, col) {
  if (entry.index) {
    let picked = null;
    for (const sec of entry.sections) {
      if (sec.line < line || (sec.line === line && sec.column <= col)) picked = sec;
      else break;
    }
    if (!picked) return null;
    const localLine = line - picked.line;
    // Column offsets only shift the first line of the section.
    const localCol = line === picked.line ? col - picked.column : col;
    return lookupEntry(picked.entry, localLine, localCol);
  }
  const hit = lookupInParsed(entry.parsed, line, col);
  if (!hit) return null;
  const source = entry.sources[hit.sourceIdx];
  const content = entry.sourcesContent ? entry.sourcesContent[hit.sourceIdx] : undefined;
  return {
    source: typeof source === 'string' ? source : null,
    srcLine: hit.srcLine,
    srcCol: hit.srcCol,
    content: typeof content === 'string' ? content : null,
  };
}

function extractSourceMap(content, root, scriptRel) {
  const re = /sourceMappingURL=([^\s*]+)/g;
  let last = null;
  let m;
  while ((m = re.exec(content)) !== null) last = m[1];
  if (!last) return null;
  let mapObject = null;
  const dataMatch = /^data:([^,]*),(.*)$/.exec(last);
  if (dataMatch) {
    try {
      const text = /;base64/i.test(dataMatch[1])
        ? Buffer.from(dataMatch[2], 'base64').toString('utf8')
        : decodeURIComponent(dataMatch[2]);
      mapObject = JSON.parse(text);
    } catch {
      return null;
    }
  } else {
    const baseDir = posix.dirname(scriptRel);
    const rel = resolveRelative(baseDir, last);
    if (!rel || !inBounds(rel)) return null;
    mapObject = loadMap(root, rel, new Set([scriptRel]));
  }
  if (!mapObject) return null;
  return buildMapEntry(mapObject, root, posix.dirname(scriptRel), new Set([scriptRel]));
}

function lineOffsets(text) {
  const offsets = [0];
  for (let i = 0; i < text.length; i++) {
    if (text[i] === '\n') offsets.push(i + 1);
    else if (text[i] === '\r') {
      offsets.push(text[i + 1] === '\n' ? i + 2 : i + 1);
      if (text[i + 1] === '\n') i++;
    }
  }
  return offsets;
}

function findCredentialLocations(root, scriptRels) {
  const findings = [];
  const credRe = /COLD_KEY_[A-Z0-9]{16,}/g;
  for (const rel of scriptRels) {
    let content;
    try {
      content = readFileSync(join(root, rel), 'utf8');
    } catch {
      continue;
    }
    const offsets = lineOffsets(content);
    const entry = extractSourceMap(content, root, rel);
    credRe.lastIndex = 0;
    let cm;
    while ((cm = credRe.exec(content)) !== null) {
      const token = cm[0];
      const pos = cm.index;
      let lo = 0;
      let hi = offsets.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (offsets[mid] <= pos) lo = mid;
        else hi = mid - 1;
      }
      const line = lo;
      const column = pos - offsets[line];
      let location = { source: null, srcLine: null, srcCol: null, content: null };
      if (entry) {
        const hit = lookupEntry(entry, line, column);
        if (hit) location = hit;
      }
      let confirmed = false;
      if (location.content !== null && location.srcLine !== null) {
        const srcLines = location.content.split(/\r\n|\n|\r/);
        const srcText = srcLines[location.srcLine];
        if (srcText !== undefined &&
            srcText.slice(location.srcCol, location.srcCol + token.length) === token) {
          confirmed = true;
        }
      }
      findings.push({
        file: rel,
        line: line + 1,
        column: column + 1,
        source: location.source,
        source_line: location.srcLine === null ? null : location.srcLine + 1,
        source_column: location.srcCol === null ? null : location.srcCol + 1,
        confirmed,
      });
    }
  }
  findings.sort((a, b) => {
    if (a.file !== b.file) return a.file < b.file ? -1 : 1;
    if (a.line !== b.line) return a.line - b.line;
    return a.column - b.column;
  });
  return findings;
}

export function auditDispatchUi(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'cold-ui-manifest.json'), 'utf8'));
  const allFiles = listFiles(root);
  const fileSet = new Set(allFiles);
  const used = new Set(['cold-ui-manifest.json']);
  const broken_refs = [];
  const sri_issues = [];
  const brokenSeen = new Set();
  const scriptRels = [];
  const graph = {};

  const flagBroken = (moduleId, p) => {
    const key = `${moduleId}\u0000${p}`;
    if (!brokenSeen.has(key)) {
      brokenSeen.add(key);
      broken_refs.push({ module: moduleId, path: p });
    }
  };

  for (const [id, spec] of Object.entries(manifest.modules || {})) {
    if (!spec || typeof spec !== 'object') continue;
    graph[id] = [];
    const refs = [];
    if (typeof spec.file === 'string') refs.push(spec.file);
    for (const a of Array.isArray(spec.assets) ? spec.assets : []) {
      if (typeof a === 'string') refs.push(a);
    }
    for (const ref of refs) {
      const norm = inBounds(ref);
      if (!norm || !fileSet.has(norm)) {
        flagBroken(id, ref);
        continue;
      }
      used.add(norm);
    }
    if (typeof spec.file === 'string') {
      const norm = inBounds(spec.file);
      if (norm && fileSet.has(norm)) {
        scriptRels.push(norm);
        let buf;
        try {
          buf = readFileSync(join(root, norm));
        } catch {
          buf = null;
        }
        if (buf) {
          const reason = checkIntegrity(spec.integrity, buf);
          if (reason) sri_issues.push({ module: id, path: norm, reason });
        }
      }
    }
    if (Array.isArray(spec.imports)) {
      for (const imp of spec.imports) {
        if (typeof imp === 'string' && (manifest.modules || {})[imp]) graph[id].push(imp);
      }
      graph[id].sort();
    }
  }

  const orphan_assets = allFiles
    .filter((f) => f !== 'cold-ui-manifest.json' && !f.endsWith('.map') && !used.has(f))
    .sort();

  const module_cycles = enumerateCycles(graph);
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

/* =========================================================================
 * Benchmark / CLI
 * ========================================================================= */

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanWaybillConfig(src);
  const a = auditDispatchUi(dir);
  return {
    ok: true,
    waybills: (c.config.waybills || []).length,
    removed: c.removed,
    duplicate_lots: c.duplicate_lots.length,
    handoff_cycles: c.handoff_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanWaybillConfig(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditDispatchUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node coldguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}

