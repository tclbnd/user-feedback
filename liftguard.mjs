import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve, posix } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ============================== shared constants ============================== */

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const SCOPE_WHITELIST = new Set(['ROUTINE', 'QUARTERLY', 'ANNUAL', 'RESCUE', 'MODERNIZE']);
const TIER_WHITELIST = new Set(['trapped-p0', 'door-p1', 'sensor-p2']);
const CONTROL_RE = /[\x00-\x1f\x7f]/;
const ZERO_WIDTH_RE = /[\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060\ufeff]/;

/* ============================== percent decoding / traversal ============================== */

function decodePercentDeep(s, rounds = 8) {
  let prev = String(s);
  for (let i = 0; i < rounds; i++) {
    const next = prev.replace(/%[0-9a-fA-F]{2}/g, (m) => String.fromCharCode(parseInt(m.slice(1), 16)));
    if (next === prev) break;
    prev = next;
  }
  return prev;
}

function hasTraversal(pathPart) {
  if (!pathPart) return false;
  const decoded = decodePercentDeep(pathPart);
  return decoded.split(/[\\/]+/).some((seg) => seg === '.' || seg === '..');
}

function pathPortion(p) {
  const q = p.search(/[?#]/);
  return q === -1 ? p : p.slice(0, q);
}

function isSafeRelativePath(p) {
  if (typeof p !== 'string' || p.length === 0) return false;
  if (!p.startsWith('/') || p.startsWith('//')) return false;
  if (p.includes('\\')) return false;
  if (CONTROL_RE.test(p) || ZERO_WIDTH_RE.test(p)) return false;
  const path = pathPortion(p);
  if (path.includes('//')) return false;
  if (hasTraversal(path)) return false;
  return true;
}

/* ============================== IP address checks ============================== */

function isPublicIPv4(ip) {
  const parts = ip.split('.');
  if (parts.length !== 4) return false;
  const n = parts.map(Number);
  if (n.some((x) => !Number.isInteger(x) || x < 0 || x > 255)) return false;
  const [a, b, c] = n;
  if (a === 0) return false;                           // 0.0.0.0/8 zero net
  if (a === 10) return false;                          // 10.0.0.0/8 private
  if (a === 100 && b >= 64 && b <= 127) return false;  // 100.64.0.0/10 CGNAT
  if (a === 127) return false;                         // 127.0.0.0/8 loopback
  if (a === 169 && b === 254) return false;            // link-local
  if (a === 172 && b >= 16 && b <= 31) return false;   // 172.16.0.0/12 private
  if (a === 192 && b === 0 && c === 0) return false;   // 192.0.0.0/24
  if (a === 192 && b === 0 && c === 2) return false;   // 192.0.2.0/24 doc
  if (a === 192 && b === 168) return false;            // private
  if (a === 198 && (b === 18 || b === 19)) return false; // benchmark
  if (a === 198 && b === 51 && c === 100) return false;  // doc
  if (a === 203 && b === 0 && c === 113) return false;   // doc
  if (a >= 224) return false;                          // multicast + reserved
  return true;
}

function parseIPv6(addr) {
  let s = String(addr).toLowerCase();
  if (s.includes('%')) s = s.slice(0, s.indexOf('%'));
  if (s.includes('.')) {
    const idx = s.lastIndexOf(':');
    if (idx === -1) return null;
    const v4 = s.slice(idx + 1);
    if (!/^\d{1,3}(\.\d{1,3}){3}$/.test(v4)) return null;
    const p = v4.split('.').map(Number);
    if (p.some((x) => x > 255)) return null;
    s = s.slice(0, idx + 1) + ((p[0] << 8) | p[1]).toString(16) + ':' + ((p[2] << 8) | p[3]).toString(16);
  }
  const halves = s.split('::');
  if (halves.length > 2) return null;
  const left = halves[0] ? halves[0].split(':') : [];
  const right = halves.length === 2 ? (halves[1] ? halves[1].split(':') : []) : null;
  const all = right === null ? left : [...left, ...right];
  for (const g of all) if (!/^[0-9a-f]{1,4}$/.test(g)) return null;
  let groups;
  if (right === null) {
    if (left.length !== 8) return null;
    groups = left;
  } else {
    const missing = 8 - left.length - right.length;
    if (missing < 1) return null;
    groups = [...left, ...Array(missing).fill('0'), ...right];
  }
  return groups.map((g) => parseInt(g, 16));
}

function v4FromGroups(hi, lo) {
  return `${(hi >> 8) & 255}.${hi & 255}.${(lo >> 8) & 255}.${lo & 255}`;
}

function isPublicIPv6(g) {
  if (!g || g.length !== 8) return false;
  if (g.every((x) => x === 0)) return false;                       // :: unspecified
  if (g[7] === 1 && g.slice(0, 7).every((x) => x === 0)) return false; // ::1 loopback
  if ((g[0] & 0xfe00) === 0xfc00) return false;                    // fc00::/7 ULA
  if ((g[0] & 0xffc0) === 0xfe80) return false;                    // fe80::/10 link-local
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false;            // 2001:db8::/32 doc
  if ((g[0] & 0xff00) === 0xff00) return false;                    // ff00::/8 multicast
  // ::ffff:a.b.c.d IPv4-mapped
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
    return isPublicIPv4(v4FromGroups(g[6], g[7]));
  }
  // NAT64 well-known prefix 64:ff9b::/96 (embedded IPv4 must be public)
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return isPublicIPv4(v4FromGroups(g[6], g[7]));
  }
  // NAT64 local-use prefix 64:ff9b:1::/48 always rejected
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0001) return false;
  // 6to4 2002::/16 (embedded IPv4 must be public)
  if (g[0] === 0x2002) {
    return isPublicIPv4(`${(g[1] >> 8) & 255}.${g[1] & 255}.0.0`);
  }
  // Teredo 2001:0000::/32 (last 32 bits XOR 0xffffffff = client IPv4, must be public)
  if (g[0] === 0x2001 && g[1] === 0x0000) {
    return isPublicIPv4(v4FromGroups(g[6] ^ 0xffff, g[7] ^ 0xffff));
  }
  return true;
}

/* ============================== URL endpoint validation ============================== */

function rawHostOf(s) {
  const m = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\/([^/?#]*)/.exec(s);
  if (!m) return null;
  let auth = m[1];
  const at = auth.lastIndexOf('@');
  if (at !== -1) auth = auth.slice(at + 1);
  if (auth.startsWith('[')) {
    const end = auth.indexOf(']');
    if (end === -1) return null;
    return auth.slice(0, end + 1);
  }
  const colon = auth.indexOf(':');
  return colon === -1 ? auth : auth.slice(0, colon);
}

function rawPathOf(s) {
  const m = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\/[^/?#]*([^?#]*)/.exec(s);
  return m ? m[1] : '';
}

function isSafePublicHttpsUrl(s) {
  if (typeof s !== 'string' || s.length === 0) return false;
  if (CONTROL_RE.test(s) || ZERO_WIDTH_RE.test(s)) return false;
  if (s.includes('\\')) return false;
  let u;
  try {
    u = new URL(s);
  } catch {
    return false;
  }
  if (u.protocol !== 'https:') return false;
  if (u.username || u.password) return false; // embedded credentials
  const rawHost = rawHostOf(s);
  if (!rawHost) return false;
  if (hasTraversal(rawPathOf(s))) return false; // raw or multi-encoded traversal
  if (rawHost.startsWith('[')) {
    if (!rawHost.endsWith(']')) return false;
    const groups = parseIPv6(rawHost.slice(1, -1));
    if (!groups) return false;
    return isPublicIPv6(groups);
  }
  const host = u.hostname.replace(/\.$/, '');
  if (/^(\d{1,3}\.){3}\d{1,3}$/.test(host)) {
    // IPv4: raw form must be canonical dotted decimal; reject octal/hex/short/single-int variants
    const raw = rawHost.replace(/\.$/, '');
    if (raw !== host) return false;
    if (raw.split('.').some((p) => !/^(0|[1-9]\d{0,2})$/.test(p))) return false;
    return isPublicIPv4(host);
  }
  if (/^[0-9a-fx.]+$/i.test(rawHost) && /[0-9]/.test(rawHost) && !rawHost.includes('.')) return false;
  const h = host.toLowerCase();
  if (h === 'localhost' || h.endsWith('.localhost') || h.endsWith('.local')
    || h.endsWith('.internal') || h.endsWith('.home.arpa')) return false;
  if (!h || CONTROL_RE.test(rawHost) || ZERO_WIDTH_RE.test(rawHost)) return false;
  return true;
}

/* ============================== HTML entity decoding ============================== */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…',
  mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’',
  ldquo: '“', rdquo: '”', laquo: '«', raquo: '»',
  times: '×', divide: '÷', plusmn: '±', deg: '°',
  micro: 'µ', para: '¶', sect: '§', middot: '·',
  bull: '•', dagger: '†', permil: '‰', prime: '′',
  euro: '€', pound: '£', yen: '¥', cent: '¢',
  brvbar: '¦', uml: '¨', iexcl: '¡', iquest: '¿',
};

function decodeEntities(s) {
  return s.replace(/&(#x[0-9a-fA-F]+|#\d+|[a-zA-Z][a-zA-Z0-9]*);/g, (m, body) => {
    if (body[0] === '#') {
      const cp = (body[1] === 'x' || body[1] === 'X')
        ? parseInt(body.slice(2), 16)
        : parseInt(body.slice(1), 10);
      if (!Number.isFinite(cp) || cp <= 0 || cp > 0x10ffff) return m;
      try {
        return String.fromCodePoint(cp);
      } catch {
        return m;
      }
    }
    const v = NAMED_ENTITIES[body.toLowerCase()];
    return v === undefined ? m : v;
  });
}

function decodeEntitiesDeep(s) {
  let prev = String(s);
  for (let r = 0; r < 10; r++) {
    const next = decodeEntities(prev);
    if (next === prev) break;
    prev = next;
  }
  return prev;
}

/* ============================== HTML sanitizing ============================== */

const VOID_TAGS = new Set(['br', 'hr', 'img', 'wbr', 'col', 'area', 'base', 'link', 'meta', 'source', 'track', 'param', 'input', 'embed']);
const ALLOWED_TAGS = new Set([
  'p', 'br', 'hr', 'b', 'strong', 'i', 'em', 'u', 's', 'span', 'div',
  'ul', 'ol', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote',
  'code', 'pre', 'a', 'img', 'small', 'sub', 'sup', 'table', 'thead',
  'tbody', 'tr', 'th', 'td', 'caption', 'dl', 'dt', 'dd', 'abbr',
  'mark', 'kbd', 'samp', 'var', 'time', 'del', 'ins', 'q', 'cite',
  'figure', 'figcaption',
]);
const DROP_SUBTREE = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'template', 'svg',
  'math', 'link', 'meta', 'base', 'form', 'input', 'button', 'textarea',
  'select', 'option', 'optgroup', 'audio', 'video', 'source', 'track',
  'frame', 'frameset', 'applet', 'noscript', 'noembed', 'noframes',
  'title', 'xmp', 'plaintext', 'canvas', 'keygen', 'marquee', 'portal',
]);

function skipSubtree(s, i, name) {
  const re = new RegExp(`<\\/?${name}(?=[\\s/>])`, 'gi');
  re.lastIndex = i;
  let depth = 1;
  let m;
  while ((m = re.exec(s))) {
    const gt = s.indexOf('>', re.lastIndex);
    if (m[0][1] === '/') {
      depth--;
      if (depth === 0) return gt === -1 ? s.length : gt + 1;
    } else if (!(gt !== -1 && s[gt - 1] === '/')) {
      depth++;
    }
  }
  return s.length;
}

function filterAttrs(tag, attrs) {
  const out = [];
  const seen = new Set();
  for (const [k, raw] of attrs) {
    if (seen.has(k)) continue;
    const v = decodeEntitiesDeep(raw);
    let ok = false;
    if (k === 'class' || k === 'lang' || k === 'title') ok = true;
    else if (tag === 'img' && k === 'alt') ok = true;
    else if (tag === 'img' && k === 'src') ok = isSafeRelativePath(v) || isSafePublicHttpsUrl(v);
    else if (tag === 'a' && k === 'href') {
      ok = /^#[\w.-]+$/.test(v) || isSafeRelativePath(v) || isSafePublicHttpsUrl(v);
    }
    if (!ok || CONTROL_RE.test(v)) continue;
    seen.add(k);
    out.push([k, v]);
  }
  return out;
}

function escapeText(t) {
  return t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeAttr(t) {
  return escapeText(t).replace(/"/g, '&quot;');
}

function serializeNode(node) {
  if (node.text !== undefined) return escapeText(node.text);
  const attrs = node.attrs.map(([k, v]) => ` ${k}="${escapeAttr(v)}"`).join('');
  if (VOID_TAGS.has(node.tag)) return `<${node.tag}${attrs}>`;
  return `<${node.tag}${attrs}>${node.children.map(serializeNode).join('')}</${node.tag}>`;
}

function sanitizeHtml(input) {
  const s = String(input);
  const n = s.length;
  const root = { tag: null, attrs: [], children: [] };
  const stack = [root];
  const cur = () => stack[stack.length - 1];
  let textBuf = '';
  const flushText = () => {
    if (textBuf) {
      cur().children.push({ text: decodeEntitiesDeep(textBuf) });
      textBuf = '';
    }
  };
  let i = 0;
  while (i < n) {
    const lt = s.indexOf('<', i);
    if (lt === -1) {
      textBuf += s.slice(i);
      break;
    }
    textBuf += s.slice(i, lt);
    i = lt;
    const c = s[i + 1];
    if (c === undefined) {
      textBuf += '<';
      break;
    }
    if (c === '!') {
      flushText();
      if (s.startsWith('<!--', i)) {
        const end = s.indexOf('-->', i + 4);
        i = end === -1 ? n : end + 3;
      } else if (s.slice(i, i + 9).toLowerCase() === '<![cdata[') {
        const end = s.indexOf(']]>', i + 9);
        i = end === -1 ? n : end + 3;
      } else {
        const end = s.indexOf('>', i + 2);
        i = end === -1 ? n : end + 1;
      }
      continue;
    }
    if (c === '?') {
      flushText();
      const end = s.indexOf('>', i + 2);
      i = end === -1 ? n : end + 1;
      continue;
    }
    if (c === '/') {
      const m = /^<\/\s*([a-zA-Z][^\s>]*)\s*>/.exec(s.slice(i));
      if (!m) {
        const end = s.indexOf('>', i + 2);
        if (end === -1) {
          textBuf += s.slice(i);
          break;
        }
        textBuf += s.slice(i, end + 1);
        i = end + 1;
        continue;
      }
      flushText();
      const name = m[1].toLowerCase();
      i += m[0].length;
      if (!ALLOWED_TAGS.has(name) || VOID_TAGS.has(name)) continue;
      for (let j = stack.length - 1; j >= 1; j--) {
        if (stack[j].tag === name) {
          stack.length = j;
          break;
        }
      }
      continue;
    }
    if (/[a-zA-Z]/.test(c)) {
      const m = /^<([a-zA-Z][^\s/>]*)/.exec(s.slice(i));
      const name = m[1].toLowerCase();
      let j = i + m[0].length;
      const attrs = [];
      let selfClose = false;
      while (j < n) {
        const ws = /^\s+/.exec(s.slice(j));
        if (ws) {
          j += ws[0].length;
          continue;
        }
        if (s[j] === '>') {
          j++;
          break;
        }
        if (s[j] === '/' && s[j + 1] === '>') {
          j += 2;
          selfClose = true;
          break;
        }
        if (s[j] === '/') {
          j++;
          continue;
        }
        const am = /^([^\s=/>]+)/.exec(s.slice(j));
        if (!am) {
          j++;
          continue;
        }
        const aname = am[1].toLowerCase();
        j += am[1].length;
        let aval = '';
        j += /^\s*/.exec(s.slice(j))[0].length;
        if (s[j] === '=') {
          j++;
          j += /^\s*/.exec(s.slice(j))[0].length;
          const q = s[j];
          if (q === '"' || q === "'") {
            const end = s.indexOf(q, j + 1);
            if (end === -1) {
              aval = s.slice(j + 1);
              j = n;
            } else {
              aval = s.slice(j + 1, end);
              j = end + 1;
            }
          } else {
            const um = /^[^\s>]*/.exec(s.slice(j));
            aval = um[0];
            j += um[0].length;
          }
        }
        attrs.push([aname, aval]);
      }
      flushText();
      i = j;
      if (DROP_SUBTREE.has(name)) {
        if (!selfClose) i = skipSubtree(s, i, name);
        continue;
      }
      if (!ALLOWED_TAGS.has(name)) continue; // unknown tag: unwrap, keep children
      const el = { tag: name, attrs: filterAttrs(name, attrs), children: [] };
      cur().children.push(el);
      if (!selfClose && !VOID_TAGS.has(name)) stack.push(el);
      continue;
    }
    textBuf += '<';
    i = lt + 1;
  }
  flushText();
  return root.children.map(serializeNode).join('');
}

/* ============================== CSS sanitizing ============================== */

const SAFE_CSS_PROPS = new Set([
  'color', 'background', 'background-color', 'background-position',
  'background-size', 'background-repeat', 'background-attachment',
  'font', 'font-family', 'font-size', 'font-style', 'font-weight',
  'font-variant', 'font-stretch', 'line-height', 'letter-spacing',
  'word-spacing', 'text-align', 'text-decoration', 'text-indent',
  'text-shadow', 'text-transform', 'text-overflow', 'vertical-align',
  'white-space', 'word-break', 'overflow-wrap', 'padding',
  'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'border', 'border-radius', 'border-color', 'border-style',
  'border-width', 'border-top', 'border-right', 'border-bottom',
  'border-left', 'box-shadow', 'opacity', 'visibility', 'display',
  'overflow', 'overflow-x', 'overflow-y', 'width', 'height',
  'min-width', 'min-height', 'max-width', 'max-height', 'cursor',
  'list-style', 'list-style-type',
]);
const DANGEROUS_CSS_VALUE = /(@import|expression\s*\(|url\s*\(|image-set\s*\(|-moz-binding|behavior\s*:|javascript\s*:|vbscript\s*:|data\s*:)/i;

function stripCssObfuscation(s) {
  let prev = String(s);
  for (let r = 0; r < 8; r++) {
    let next = prev.replace(/\/\*[\s\S]*?\*\//g, '');
    next = next.replace(/\\([0-9a-fA-F]{1,6}\s?|[\s\S])/g, (m, g) => {
      if (/^[0-9a-fA-F]{1,6}\s?$/.test(g)) {
        const cp = parseInt(g, 16);
        if (cp > 0 && cp <= 0x10ffff) {
          try {
            return String.fromCodePoint(cp);
          } catch {
            return '';
          }
        }
        return '';
      }
      return g;
    });
    if (next === prev) break;
    prev = next;
  }
  return prev;
}

function sanitizeCss(input) {
  const s = stripCssObfuscation(String(input));
  const out = [];
  for (const decl of s.split(';')) {
    const idx = decl.indexOf(':');
    if (idx === -1) continue;
    const prop = decl.slice(0, idx).trim().toLowerCase();
    const value = decl.slice(idx + 1).trim();
    if (!SAFE_CSS_PROPS.has(prop) || !value) continue;
    if (DANGEROUS_CSS_VALUE.test(value)) continue;
    if (/[<>]/.test(value)) continue;
    out.push(`${prop}: ${value}`);
  }
  return out.join('; ');
}

/* ============================== gateway headers ============================== */

function cleanHeaders(val, rem) {
  const entries = Object.entries(val);
  const byLower = new Map();
  for (const [hk] of entries) {
    const lk = hk.toLowerCase();
    byLower.set(lk, (byLower.get(lk) || 0) + 1);
  }
  const out = {};
  for (const [hk, hv] of entries) {
    if (RESERVED_KEYS.has(hk)) {
      rem.keys++;
      continue;
    }
    if (byLower.get(hk.toLowerCase()) > 1) {
      rem.headers++;
      continue;
    }
    if (typeof hv !== 'string' || /[\r\n\0]/.test(hk) || /[\r\n\0]/.test(hv)) {
      rem.headers++;
      continue;
    }
    out[hk] = hv;
  }
  return out;
}

/* ============================== recursive config cleaning ============================== */

function cleanNode(v, rem) {
  if (Array.isArray(v)) return v.map((x) => cleanNode(x, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (RESERVED_KEYS.has(k)) {
      rem.keys++;
      continue;
    }
    if (k === 'rescueWebhookUrl') {
      if (typeof val === 'string' && isSafePublicHttpsUrl(val)) out[k] = val;
      else rem.addresses++;
    } else if (k === 'inspectionGuideUrl' || k === 'shaftNoticeUrl') {
      if (typeof val === 'string' && (isSafeRelativePath(val) || isSafePublicHttpsUrl(val))) out[k] = val;
      else rem.addresses++;
    } else if (k === 'serviceScopes' && Array.isArray(val)) {
      const kept = [];
      for (const sc of val) {
        const s = typeof sc === 'string' ? sc.trim().toUpperCase() : null;
        if (s && SCOPE_WHITELIST.has(s)) {
          if (!kept.includes(s)) kept.push(s);
        } else {
          rem.scopes++;
        }
      }
      out[k] = kept;
    } else if (k === 'faultTier') {
      const t = typeof val === 'string' ? val.trim().toLowerCase() : null;
      if (t && TIER_WHITELIST.has(t)) out[k] = t;
      else rem.policies++;
    } else if (k === 'gatewayHeaders' && val && typeof val === 'object' && !Array.isArray(val)) {
      out[k] = cleanHeaders(val, rem);
    } else if ((k === 'rescueTipHtml' || k === 'maintenanceNoteHtml') && typeof val === 'string') {
      out[k] = sanitizeHtml(val);
    } else if (k === 'cabinBannerCss' && typeof val === 'string') {
      out[k] = sanitizeCss(val);
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

/* ============================== building topology ============================== */

function normRegNo(s) {
  return String(s).trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function idCmp(a, b) {
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  const sa = String(a);
  const sb = String(b);
  return sa < sb ? -1 : sa > sb ? 1 : 0;
}

function cmpStrArray(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return a.length - b.length;
}

function enumCycles(adjSets, cap = 100000) {
  const nodes = [...adjSets.keys()].sort();
  const rank = new Map(nodes.map((x, i) => [x, i]));
  const adj = new Map(
    nodes.map((x) => [x, [...(adjSets.get(x) || [])].filter((y) => adjSets.has(y)).sort()]),
  );
  const out = [];
  const path = [];
  const inPath = new Set();
  const dfs = (start, u) => {
    for (const v of adj.get(u)) {
      if (out.length >= cap) return;
      if (v === start) {
        out.push([...path, start]);
      } else if (rank.get(v) > rank.get(start) && !inPath.has(v)) {
        inPath.add(v);
        path.push(v);
        dfs(start, v);
        path.pop();
        inPath.delete(v);
      }
    }
  };
  for (const s of nodes) {
    if (out.length >= cap) break;
    path.push(s);
    inPath.add(s);
    dfs(s, s);
    path.pop();
    inPath.delete(s);
  }
  return out;
}

/* ============================== clean entry ============================== */

export function cleanElevatorPolicies(val) {
  const removed = { addresses: 0, scopes: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanNode(val, removed);
  const policies = Array.isArray(config && config.policies) ? config.policies : [];

  const byBuilding = new Map();
  policies.forEach((p, idx) => {
    if (!p || typeof p !== 'object' || typeof p.buildingCode !== 'string') return;
    let g = byBuilding.get(p.buildingCode);
    if (!g) {
      g = new Map();
      byBuilding.set(p.buildingCode, g);
    }
    const pid = typeof p.id === 'string' || typeof p.id === 'number' ? p.id : String(idx);
    const list = Array.isArray(p.elevators) ? p.elevators : [];
    for (const e of list) {
      if (!e || typeof e !== 'object' || typeof e.elevatorRegNo !== 'string') continue;
      const norm = normRegNo(e.elevatorRegNo);
      if (!norm) continue;
      let rec = g.get(norm);
      if (!rec) {
        rec = { count: 0, ids: new Set() };
        g.set(norm, rec);
      }
      rec.count++;
      rec.ids.add(pid);
    }
  });
  const duplicate_elevators = [];
  for (const [bc, g] of byBuilding) {
    for (const [regNo, rec] of g) {
      if (rec.count >= 2) {
        duplicate_elevators.push({
          buildingCode: bc,
          elevatorRegNo: regNo,
          policies: [...rec.ids].sort(idCmp),
        });
      }
    }
  }
  duplicate_elevators.sort((a, b) => (
    a.buildingCode < b.buildingCode ? -1
      : a.buildingCode > b.buildingCode ? 1
        : a.elevatorRegNo < b.elevatorRegNo ? -1
          : a.elevatorRegNo > b.elevatorRegNo ? 1 : 0
  ));

  const edgesByBuilding = new Map();
  for (const p of policies) {
    if (!p || typeof p !== 'object' || typeof p.buildingCode !== 'string') continue;
    let adj = edgesByBuilding.get(p.buildingCode);
    if (!adj) {
      adj = new Map();
      edgesByBuilding.set(p.buildingCode, adj);
    }
    const addEdge = (f, t) => {
      if (typeof f !== 'string' || typeof t !== 'string') return;
      if (!adj.has(f)) adj.set(f, new Set());
      if (!adj.has(t)) adj.set(t, new Set());
      adj.get(f).add(t);
    };
    const et = p.escalateTeams;
    if (Array.isArray(et)) {
      if (et.every((x) => typeof x === 'string')) {
        for (let i = 0; i + 1 < et.length; i++) addEdge(et[i], et[i + 1]);
      } else {
        for (const x of et) {
          if (Array.isArray(x) && x.length >= 2) addEdge(x[0], x[1]);
          else if (x && typeof x === 'object') addEdge(x.from, x.to);
        }
      }
    } else if (et && typeof et === 'object') {
      for (const [f, t] of Object.entries(et)) {
        if (typeof t === 'string') addEdge(f, t);
        else if (Array.isArray(t)) for (const tt of t) addEdge(f, tt);
      }
    }
  }
  const dispatch_cycles = [];
  for (const [bc, adj] of edgesByBuilding) {
    for (const cyc of enumCycles(adj)) {
      dispatch_cycles.push({ buildingCode: bc, cycle: cyc });
    }
  }
  dispatch_cycles.sort((a, b) => cmpStrArray([a.buildingCode, ...a.cycle], [b.buildingCode, ...b.cycle]));

  return { ok: true, config, removed, duplicate_elevators, dispatch_cycles };
}

/* ============================== bundle audit ============================== */

function walkFiles(root) {
  const out = [];
  const rec = (rel) => {
    const dirPath = rel ? join(root, rel) : root;
    for (const e of readdirSync(dirPath, { withFileTypes: true })) {
      const r = rel ? rel + '/' + e.name : e.name;
      if (e.isDirectory()) rec(r);
      else if (e.isFile()) out.push(r);
    }
  };
  rec('');
  return out.sort();
}

const STRONG_SRI = { sha256: 32, sha384: 48, sha512: 64 };
const WEAK_SRI = new Set(['md2', 'md5', 'sha1']);

function checkSri(integrity, buf) {
  if (integrity == null || String(integrity).trim() === '') return 'missing';
  const tokens = String(String(integrity).trim()).split(/\s+/);
  const strong = [];
  let weak = 0;
  for (const t of tokens) {
    const m = /^([A-Za-z0-9]+)-([A-Za-z0-9+/]+={0,2})$/.exec(t);
    if (!m) return 'malformed';
    const alg = m[1].toLowerCase();
    const b64 = m[2];
    if (WEAK_SRI.has(alg)) {
      weak++;
      continue;
    }
    const len = STRONG_SRI[alg];
    if (len === undefined) return 'malformed';
    if (b64.length % 4 !== 0) return 'malformed';
    const dec = Buffer.from(b64, 'base64');
    if (dec.length !== len || dec.toString('base64') !== b64) return 'malformed';
    strong.push([alg, b64]);
  }
  if (strong.length === 0) return weak > 0 ? 'weak_algorithm' : 'malformed';
  for (const [alg, b64] of strong) {
    if (createHash(alg).update(buf).digest('base64') === b64) return null;
  }
  return 'mismatch';
}

/* ============================== SourceMap v3 ============================== */

const B64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_VALUES = new Map([...B64_CHARS].map((c, i) => [c, i]));

function decodeVlq(str, pos) {
  let result = 0;
  let shift = 0;
  let p = pos;
  for (;;) {
    if (p >= str.length) return null;
    const d = B64_VALUES.get(str[p++]);
    if (d === undefined) return null;
    result |= (d & 31) << shift;
    if (!(d & 32)) break;
    shift += 5;
    if (shift > 30) return null;
  }
  const neg = result & 1;
  result >>= 1;
  return [neg ? -result : result, p];
}

function parseMappings(mappings) {
  const lines = [];
  let src = 0;
  let srcLine = 0;
  let srcCol = 0;
  let name = 0;
  for (const rawLine of String(mappings).split(';')) {
    const segs = [];
    let genCol = 0;
    let i = 0;
    let bad = false;
    while (i < rawLine.length) {
      const fields = [];
      while (i < rawLine.length && rawLine[i] !== ',') {
        const r = decodeVlq(rawLine, i);
        if (!r) {
          bad = true;
          break;
        }
        fields.push(r[0]);
        i = r[1];
      }
      if (bad) break;
      if (rawLine[i] === ',') i++;
      if (fields.length !== 1 && fields.length !== 4 && fields.length !== 5) {
        bad = true;
        break;
      }
      genCol += fields[0];
      if (fields.length >= 4) {
        src += fields[1];
        srcLine += fields[2];
        srcCol += fields[3];
        segs.push([genCol, src, srcLine, srcCol]);
        if (fields.length === 5) name += fields[4];
      } else {
        segs.push([genCol, -1, -1, -1]);
      }
    }
    lines.push(bad ? [] : segs); // bad-line isolation: drop this line, keep running state
  }
  return lines;
}

function joinSource(sourceRoot, src) {
  if (!sourceRoot) return posix.normalize(src);
  const joined = sourceRoot.endsWith('/') ? sourceRoot + src : sourceRoot + '/' + src;
  return posix.normalize(joined);
}

function buildMapResolver(mapObj, base, root, fileSet, seen, depth) {
  if (!mapObj || typeof mapObj !== 'object' || depth > 16) return null;
  if (Array.isArray(mapObj.sections)) {
    const sections = [];
    for (const sec of mapObj.sections) {
      if (!sec || typeof sec !== 'object') continue;
      const off = sec.offset && typeof sec.offset === 'object' ? sec.offset : {};
      const ol = Number(off.line) || 0;
      const oc = Number(off.column) || 0;
      let sub = null;
      let subBase = base;
      if (sec.map && typeof sec.map === 'object') {
        sub = sec.map;
      } else if (typeof sec.url === 'string') {
        const norm = posix.normalize(posix.join(base, sec.url));
        if (norm === '..' || norm.startsWith('../') || seen.has(norm) || !fileSet.has(norm)) continue;
        seen.add(norm);
        try {
          sub = JSON.parse(readFileSync(join(root, norm), 'utf8'));
          subBase = posix.dirname(norm);
        } catch {
          continue;
        }
      }
      const r = buildMapResolver(sub, subBase, root, fileSet, seen, depth + 1);
      if (r) sections.push({ line: ol, column: oc, resolve: r });
    }
    if (sections.length === 0) return null;
    sections.sort((a, b) => a.line - b.line || a.column - b.column);
    return (line, col) => {
      let lo = 0;
      let hi = sections.length - 1;
      let best = -1;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        const s = sections[mid];
        if (s.line < line || (s.line === line && s.column <= col)) {
          best = mid;
          lo = mid + 1;
        } else {
          hi = mid - 1;
        }
      }
      if (best === -1) return null;
      const s = sections[best];
      return s.resolve(line - s.line, line === s.line ? col - s.column : col);
    };
  }
  if (typeof mapObj.mappings !== 'string' || !Array.isArray(mapObj.sources)) return null;
  const lines = parseMappings(mapObj.mappings);
  const sources = mapObj.sources;
  const contents = Array.isArray(mapObj.sourcesContent) ? mapObj.sourcesContent : null;
  const sourceRoot = typeof mapObj.sourceRoot === 'string' ? mapObj.sourceRoot : '';
  return (line, col) => {
    const segs = lines[line];
    if (!segs) return null;
    let best = null;
    for (const sg of segs) {
      if (sg[0] <= col) best = sg;
      else break;
    }
    if (!best || best[1] < 0 || best[1] >= sources.length) return null;
    const srcName = sources[best[1]];
    if (typeof srcName !== 'string') return null;
    return {
      source: joinSource(sourceRoot, srcName),
      line: best[2],
      column: best[3],
      content: contents && typeof contents[best[1]] === 'string' ? contents[best[1]] : null,
    };
  };
}

function loadMapFromDirective(url, scriptRel, root, fileSet, seen) {
  const dm = /^data:application\/json(;charset=[^;,]+)?;base64,(.*)$/is.exec(url);
  if (dm) {
    try {
      const map = JSON.parse(Buffer.from(dm[2].replace(/\s+/g, ''), 'base64').toString('utf8'));
      return { map, base: posix.dirname(scriptRel) };
    } catch {
      return null;
    }
  }
  if (/^data:/i.test(url)) return null;
  let rel = url;
  try {
    rel = decodeURIComponent(url);
  } catch {
    /* keep raw */
  }
  const base = posix.dirname(scriptRel);
  const norm = posix.normalize(posix.join(base, rel));
  if (norm === '..' || norm.startsWith('../') || posix.isAbsolute(norm)) return null;
  if (seen.has(norm) || !fileSet.has(norm)) return null;
  seen.add(norm);
  try {
    return { map: JSON.parse(readFileSync(join(root, norm), 'utf8')), base: posix.dirname(norm) };
  } catch {
    return null;
  }
}

function loadSourcemapResolver(text, scriptRel, root, fileSet) {
  const directives = [];
  let m;
  const reLine = /\/\/[#@]\s*sourceMappingURL=\s*(\S+)/g;
  while ((m = reLine.exec(text))) directives.push([m.index, m[1].trim()]);
  const reBlock = /\/\*[#@]\s*sourceMappingURL=([\s\S]*?)\*\//g;
  while ((m = reBlock.exec(text))) directives.push([m.index, m[1].trim()]);
  directives.sort((a, b) => a[0] - b[0]);
  const seen = new Set();
  for (let i = directives.length - 1; i >= 0; i--) {
    const loaded = loadMapFromDirective(directives[i][1], scriptRel, root, fileSet, seen);
    if (!loaded) continue;
    const r = buildMapResolver(loaded.map, loaded.base, root, fileSet, seen, 0);
    if (r) return r;
  }
  return null;
}

/* ============================== audit entry ============================== */

const CRED_RE = /LIFT_SEC_[A-Z0-9]{16,}/g;
const SCRIPT_RE = /\.(mjs|cjs|js)$/;

export function auditMaintBundle(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'elevator-app-manifest.json'), 'utf8'));
  const allFiles = walkFiles(root);
  const fileSet = new Set(allFiles);
  const chunks = manifest && typeof manifest.chunks === 'object' && manifest.chunks ? manifest.chunks : {};

  const inBounds = (p) => {
    if (typeof p !== 'string' || p.length === 0) return false;
    if (posix.isAbsolute(p) || /^[a-zA-Z]:[\\/]/.test(p)) return false;
    const norm = posix.normalize(p);
    return norm !== '..' && !norm.startsWith('../') && !posix.isAbsolute(norm);
  };

  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set(['elevator-app-manifest.json']);
  const importAdj = new Map();
  const scriptFiles = new Set();

  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || typeof spec !== 'object') continue;
    const fileOk = typeof spec.file === 'string' && inBounds(spec.file) && fileSet.has(posix.normalize(spec.file));
    if (typeof spec.file === 'string' && !fileOk) {
      broken_refs.push({ chunk: id, path: spec.file });
    }
    if (fileOk) {
      const norm = posix.normalize(spec.file);
      referenced.add(norm);
      const buf = readFileSync(join(root, norm));
      const reason = checkSri(spec.integrity, buf);
      if (reason) sri_issues.push({ chunk: id, path: spec.file, reason });
      if (SCRIPT_RE.test(norm)) scriptFiles.add(norm);
    }
    if (Array.isArray(spec.assets)) {
      for (const a of spec.assets) {
        if (typeof a === 'string' && inBounds(a) && fileSet.has(posix.normalize(a))) {
          referenced.add(posix.normalize(a));
        } else {
          broken_refs.push({ chunk: id, path: a });
        }
      }
    }
    if (Array.isArray(spec.imports)) {
      if (!importAdj.has(id)) importAdj.set(id, new Set());
      for (const im of spec.imports) {
        if (typeof im !== 'string') continue;
        importAdj.get(id).add(im);
        if (!importAdj.has(im)) importAdj.set(im, new Set());
      }
    }
  }

  const orphan_assets = allFiles
    .filter((f) => !referenced.has(f) && f !== 'elevator-app-manifest.json' && !f.endsWith('.map'))
    .sort();

  const module_cycles = enumCycles(importAdj).sort(cmpStrArray);

  const credential_locations = [];
  for (const f of [...scriptFiles].sort()) {
    const text = readFileSync(join(root, f), 'utf8');
    CRED_RE.lastIndex = 0;
    if (!CRED_RE.test(text)) continue;
    CRED_RE.lastIndex = 0;
    const resolver = loadSourcemapResolver(text, f, root, fileSet);
    const lineStarts = [0];
    for (let i = 0; i < text.length; i++) {
      if (text[i] === '\n') lineStarts.push(i + 1);
    }
    let m;
    while ((m = CRED_RE.exec(text))) {
      const idx = m.index;
      let lo = 0;
      let hi = lineStarts.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (lineStarts[mid] <= idx) lo = mid;
        else hi = mid - 1;
      }
      const line = lo + 1;
      const column = idx - lineStarts[lo] + 1;
      let source = null;
      let sourceLine = null;
      let sourceColumn = null;
      let confirmed = false;
      if (resolver) {
        const r = resolver(line - 1, column - 1);
        if (r) {
          source = r.source;
          sourceLine = r.line + 1;
          sourceColumn = r.column + 1;
          if (r.content != null) {
            const srcLineText = r.content.split('\n')[r.line];
            confirmed = typeof srcLineText === 'string' && srcLineText.includes(m[0]);
          }
        }
      }
      credential_locations.push({
        file: f,
        line,
        column,
        source,
        source_line: sourceLine,
        source_column: sourceColumn,
        confirmed,
      });
    }
  }
  credential_locations.sort((a, b) => (
    a.file < b.file ? -1 : a.file > b.file ? 1 : a.line - b.line || a.column - b.column
  ));

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanElevatorPolicies(src);
  const a = auditMaintBundle(dir);
  const policyList = c.config && typeof c.config === 'object' && Array.isArray(c.config.policies)
    ? c.config.policies
    : [];
  return {
    ok: true, policies: policyList.length, removed: c.removed,
    duplicate_elevators: c.duplicate_elevators.length, dispatch_cycles: c.dispatch_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanElevatorPolicies(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditMaintBundle(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node liftguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
