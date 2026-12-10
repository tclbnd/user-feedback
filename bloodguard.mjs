import { createHash, timingSafeEqual } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve, dirname, relative, isAbsolute } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ============================== 通用工具 ============================== */

const DANGEROUS_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const CTRL_ZW_RE = /[\x00-\x1f\x7f\u200b-\u200d\u2060\ufeff]/;
const HEADER_BAD_RE = /[\r\n\x00]/;

function isInternalIPv4(a, b, c, d) {
  if (a === 0) return true;                          // 0.0.0.0/8 零网段
  if (a === 10) return true;                         // 私有
  if (a === 127) return true;                        // 回环
  if (a === 100 && b >= 64 && b <= 127) return true; // CGNAT 100.64/10
  if (a === 169 && b === 254) return true;           // 链路本地
  if (a === 172 && b >= 16 && b <= 31) return true;  // 私有
  if (a === 192 && b === 168) return true;           // 私有
  if (a === 192 && b === 0 && c === 2) return true;  // 文档 TEST-NET-1
  if (a === 198 && (b === 18 || b === 19)) return true; // 基准测试 198.18/15
  if (a === 198 && b === 51 && c === 100) return true;  // 文档 TEST-NET-2
  if (a === 203 && b === 0 && c === 113) return true;   // 文档 TEST-NET-3
  if (a >= 240) return true;                         // 保留段 240/4
  return false;
}

function parseStrictIPv4(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return null;
  const oct = m.slice(1).map((x) => {
    if (x.length > 1 && x[0] === '0') return -1; // 前导零（八进制变形）
    return Number(x);
  });
  if (oct.some((v) => v < 0 || v > 255)) return null;
  return oct;
}

// 数字模样的主机必须是严格规范的点分十进制四段，否则按非规范变形拒收
function looksNumericHost(host) {
  return /[0-9]/.test(host) && /^[0-9a-fA-F.:]+$/.test(host);
}

function parseIPv6Literal(lit) {
  if (lit.length === 0 || lit.includes('%')) return null;
  let v4tail = null;
  let head = lit;
  if (lit.includes('.')) {
    const ci = lit.lastIndexOf(':');
    if (ci < 0) return null;
    const v4 = parseStrictIPv4(lit.slice(ci + 1));
    if (!v4) return null;
    v4tail = v4;
    head = lit.slice(0, ci + 1) + (((v4[0] << 8) | v4[1]) >>> 0).toString(16)
      + ':' + (((v4[2] << 8) | v4[3]) >>> 0).toString(16);
  }
  const dc = (head.match(/::/g) || []).length;
  if (dc > 1) return null;
  let groups;
  if (dc === 1) {
    const [leftRaw, rightRaw] = head.split('::');
    const left = leftRaw === '' ? [] : leftRaw.split(':');
    const right = rightRaw === '' ? [] : rightRaw.split(':');
    const missing = 8 - left.length - right.length;
    if (missing <= 0) return null;
    groups = left.concat(new Array(missing).fill('0'), right);
  } else {
    groups = head.split(':');
  }
  if (groups.length !== 8) return null;
  const words = [];
  for (const g of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
    words.push(parseInt(g, 16));
  }
  return { words, v4tail };
}

function ipv4FromWords(hi, lo) {
  return [(hi >> 8) & 255, hi & 255, (lo >> 8) & 255, lo & 255];
}

function ipv6IsBlocked(p) {
  const w = p.words;
  if (w.every((x) => x === 0)) return true;                                // :: 未指定
  if (w.slice(0, 7).every((x) => x === 0) && w[7] === 1) return true;      // ::1 回环
  if ((w[0] & 0xff00) === 0xff00) return true;                             // ff00::/8 多播
  if ((w[0] & 0xffc0) === 0xfe80) return true;                             // fe80::/10 链路本地
  if ((w[0] & 0xfe00) === 0xfc00) return true;                             // fc00::/7 ULA
  const tail = p.v4tail || ipv4FromWords(w[6], w[7]);
  // ::ffff:a.b.c.d 映射地址：仅放行映射公网
  if (w[0] === 0 && w[1] === 0 && w[2] === 0 && w[3] === 0 && w[4] === 0 && w[5] === 0xffff) {
    return isInternalIPv4(...tail);
  }
  // 兼容格式 ::a.b.c.d
  if (w[0] === 0 && w[1] === 0 && w[2] === 0 && w[3] === 0 && w[4] === 0 && w[5] === 0 && p.v4tail) {
    return isInternalIPv4(...tail);
  }
  // NAT64：64:ff9b:1::/48 整段拒收；64:ff9b::/96 映射私网拒收
  if (w[0] === 0x0064 && w[1] === 0xff9b) {
    if (w[2] === 0x0001) return true;
    if (w[2] === 0 && w[3] === 0) return isInternalIPv4(...tail);
  }
  // 6to4 2002::/16：内嵌 IPv4 在内网则拒收
  if (w[0] === 0x2002) return isInternalIPv4(...ipv4FromWords(w[1], w[2]));
  // Teredo 2001::/32：服务器或去混淆客户端任一内网即拒收
  if (w[0] === 0x2001 && w[1] === 0) {
    const server = ipv4FromWords(w[2], w[3]);
    const client = ipv4FromWords((~w[6]) & 0xffff, (~w[7]) & 0xffff);
    return isInternalIPv4(...server) || isInternalIPv4(...client);
  }
  return false;
}

function checkDomainHost(host) {
  const lower = host.toLowerCase();
  if (lower.includes('*') || lower === 'localhost') return false;
  for (const suf of ['.local', '.internal', '.localhost', '.home.arpa']) {
    if (lower.endsWith(suf)) return false;
  }
  for (const lab of lower.split('.')) {
    if (lab.length === 0) return false;
    if (!/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(lab) && !lab.startsWith('xn--')) return false;
  }
  return true;
}

function checkHost(host) {
  if (!host) return false;
  if (host.includes(']')) {
    if (!host.startsWith('[') || !host.endsWith(']')) return false;
    const p = parseIPv6Literal(host.slice(1, -1));
    if (!p || ipv6IsBlocked(p)) return false;
    return true;
  }
  if (host.includes('[')) return false;
  if (looksNumericHost(host)) {
    const oct = parseStrictIPv4(host);
    if (!oct) return false;
    return !isInternalIPv4(...oct);
  }
  return checkDomainHost(host);
}

function percentDecodeFixed(s) {
  let prev = null;
  let cur = s;
  let guard = 0;
  while (cur !== prev && guard++ < 8) {
    prev = cur;
    try { cur = decodeURIComponent(cur); } catch { break; }
  }
  return cur;
}

function pathHasTraversal(pathPart) {
  const checkOne = (p) => {
    if (p.includes('\\') || CTRL_ZW_RE.test(p) || p.includes('//')) return true;
    return p.split('/').some((g) => g === '.' || g === '..');
  };
  if (checkOne(pathPart)) return true;
  const dec = percentDecodeFixed(pathPart);
  return dec !== pathPart && checkOne(dec);
}

// 公网 https URL：保留大小写协议头，拒绝凭据/内网/数字变形/穿越
function validatePublicUrl(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (CTRL_ZW_RE.test(raw) || raw.includes('\\') || /\s/.test(raw)) return false;
  const m = /^([a-zA-Z][a-zA-Z0-9+.-]*):\/\//.exec(raw);
  if (!m || m[1].toLowerCase() !== 'https') return false;
  const rest = raw.slice(m[0].length);
  if (rest.length === 0) return false;
  const cut = rest.search(/[/?#]/);
  const authority = cut < 0 ? rest : rest.slice(0, cut);
  const pathPart = cut < 0 ? '' : rest.slice(cut).split(/[?#]/)[0];
  if (authority.length === 0 || authority.includes('@')) return false;
  let host = authority;
  if (host.startsWith('[')) {
    const end = host.indexOf(']');
    if (end <= 0) return false;
    const after = host.slice(end + 1);
    if (after !== '' && !/^:\d{1,5}$/.test(after)) return false;
    if (after && Number(after.slice(1)) > 65535) return false;
    host = host.slice(0, end + 1);
  } else {
    const ci = host.lastIndexOf(':');
    if (ci >= 0) {
      if (host.slice(0, ci).includes(':')) return false;
      const port = host.slice(ci + 1);
      if (!/^\d{1,5}$/.test(port) || Number(port) > 65535) return false;
      host = host.slice(0, ci);
    }
  }
  if (!host || host.includes('@') || !checkHost(host)) return false;
  if (pathPart && pathHasTraversal(pathPart)) return false;
  return true;
}

// 站内相对路径：单 / 开头，无 //、反斜杠、控制/零宽、编码穿越段
function validateRelativeUrl(raw) {
  if (typeof raw !== 'string' || raw.length < 2) return false;
  if (!raw.startsWith('/') || raw.startsWith('//')) return false;
  if (CTRL_ZW_RE.test(raw) || raw.includes('\\')) return false;
  const path = raw.split(/[?#]/)[0];
  if (path === '/' || path.includes('//')) return false;
  if (path.split('/').some((g) => g === '.' || g === '..')) return false;
  const dec = percentDecodeFixed(path);
  if (dec !== path) {
    if (dec.includes('\\') || CTRL_ZW_RE.test(dec) || dec.includes('//')) return false;
    if (dec.split('/').some((g) => g === '.' || g === '..')) return false;
  }
  return true;
}

function validateEndpoint(raw, allowRelative) {
  if (typeof raw !== 'string') return false;
  if (raw.startsWith('/')) return allowRelative && validateRelativeUrl(raw);
  return validatePublicUrl(raw);
}

/* ============================== HTML 净化 ============================== */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©',
  reg: '®', hellip: '…', mdash: '—', ndash: '–', lsquo: '‘',
  rsquo: '’', ldquo: '“', rdquo: '”', trade: '™', times: '×',
  divide: '÷', deg: '°',
};

function decodeEntitiesOne(s) {
  return s.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);?/g, (m, body) => {
    if (body[0] === '#') {
      let cp;
      if (body[1] === 'x' || body[1] === 'X') cp = parseInt(body.slice(2), 16);
      else cp = parseInt(body.slice(1), 10);
      if (!Number.isFinite(cp) || cp === 0) return m;
      try { return String.fromCodePoint(cp); } catch { return m; }
    }
    return NAMED_ENTITIES[body.toLowerCase()] ?? m;
  });
}

function decodeEntitiesFixed(s) {
  let prev = null;
  let guard = 0;
  while (s !== prev && guard++ < 10) { prev = s; s = decodeEntitiesOne(s); }
  return s;
}

function escapeText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function escapeAttr(s) {
  return escapeText(s).replace(/"/g, '&quot;');
}

const BLOCKED_TAGS = new Set([
  'script', 'style', 'svg', 'iframe', 'math', 'template', 'object', 'embed', 'applet',
  'link', 'meta', 'base', 'frame', 'frameset', 'noscript', 'noembed', 'noframes',
]);
const VOID_TAGS = new Set(['area', 'br', 'col', 'hr', 'img', 'input', 'param', 'source', 'track', 'wbr']);
const GLOBAL_SAFE_ATTRS = new Set(['class', 'lang', 'title']);

function tokenizeHtml(input) {
  const tokens = [];
  let i = 0;
  const n = input.length;
  let text = '';
  const pushText = () => { if (text) { tokens.push({ t: 'text', v: text }); text = ''; } };
  while (i < n) {
    const ch = input[i];
    if (ch !== '<') { text += ch; i++; continue; }
    if (input.startsWith('<!--', i)) {
      pushText();
      const end = input.indexOf('-->', i + 4);
      i = end < 0 ? n : end + 3;
      tokens.push({ t: 'comment' });
      continue;
    }
    if (input.startsWith('<![CDATA[', i)) {
      pushText();
      const end = input.indexOf(']]>', i + 9);
      i = end < 0 ? n : end + 3;
      tokens.push({ t: 'cdata' });
      continue;
    }
    if (input.startsWith('<!', i) || input.startsWith('<?', i)) {
      pushText();
      const end = input.indexOf('>', i + 2);
      i = end < 0 ? n : end + 1;
      tokens.push({ t: 'decl' });
      continue;
    }
    const close = input[i + 1] === '/';
    const head = input.slice(i, i + 1024);
    const nameMatch = /^<\/?([a-zA-Z][^\s/>]*)/.exec(head);
    if (!nameMatch) { text += ch; i++; continue; }
    pushText();
    const rawName = nameMatch[1];
    let j = i + (close ? 2 : 1) + rawName.length;
    const attrs = [];
    let selfClose = false;
    if (!close) {
      while (j < n && input[j] !== '>') {
        while (j < n && /\s/.test(input[j])) j++;
        if (j >= n || input[j] === '>') break;
        if (input[j] === '/' && input[j + 1] === '>') { selfClose = true; j += 2; break; }
        const start = j;
        while (j < n && !/[\s=/>]/.test(input[j])) j++;
        const aname = input.slice(start, j);
        let aval = '';
        while (j < n && /\s/.test(input[j])) j++;
        if (input[j] === '=') {
          j++;
          while (j < n && /\s/.test(input[j])) j++;
          if (input[j] === '"' || input[j] === "'") {
            const q = input[j++];
            const vs = j;
            while (j < n && input[j] !== q) j++;
            aval = input.slice(vs, j);
            if (input[j] === q) j++;
          } else {
            const vs = j;
            while (j < n && !/[\s>]/.test(input[j])) j++;
            aval = input.slice(vs, j);
          }
        }
        if (aname) attrs.push([aname, aval]);
      }
      if (input[j] === '>') j++;
    } else {
      while (j < n && input[j] !== '>') j++;
      if (input[j] === '>') j++;
    }
    const name = decodeEntitiesFixed(rawName).toLowerCase();
    tokens.push({ t: close ? 'close' : 'open', name, attrs, selfClose });
    i = j;
  }
  pushText();
  return tokens;
}

function sanitizeHtml(input, endpointCheck) {
  const tokens = tokenizeHtml(String(input));
  const out = [];
  const stack = [];
  const blockStack = []; // 危险子树标签栈，支持异名嵌套
  const serializeOpen = (name, attrs) => {
    const kept = [];
    for (const [an, avRaw] of attrs) {
      const aname = decodeEntitiesFixed(an).toLowerCase().replace(/\s+/g, '');
      const aval = decodeEntitiesFixed(avRaw);
      if (aname.startsWith('on') || aname === 'style' || aname === 'hidden') continue;
      if (GLOBAL_SAFE_ATTRS.has(aname)) { kept.push(aname + '="' + escapeAttr(aval) + '"'); continue; }
      if (name === 'img' && aname === 'alt') { kept.push('alt="' + escapeAttr(aval) + '"'); continue; }
      if (name === 'img' && aname === 'src') {
        if (endpointCheck(aval)) kept.push('src="' + escapeAttr(aval) + '"');
        continue;
      }
      if (name === 'a' && aname === 'href') {
        if (/^#[\w.\-]+$/.test(aval) || endpointCheck(aval)) kept.push('href="' + escapeAttr(aval) + '"');
        continue;
      }
    }
    return '<' + name + (kept.length ? ' ' + kept.join(' ') : '') + (VOID_TAGS.has(name) ? ' />' : '') + '>';
  };
  for (const tok of tokens) {
    if (blockStack.length > 0) {
      if (tok.t === 'open' && !tok.selfClose) blockStack.push(tok.name);
      else if (tok.t === 'close') {
        for (let k = blockStack.length - 1; k >= 0; k--) {
          if (blockStack[k] === tok.name) { blockStack.splice(k); break; }
        }
      }
      continue;
    }
    if (tok.t === 'text') {
      out.push(escapeText(decodeEntitiesFixed(tok.v)));
      continue;
    }
    if (tok.t !== 'open' && tok.t !== 'close') continue;
    if (tok.t === 'close') {
      if (stack.length && stack[stack.length - 1] === tok.name) {
        stack.pop();
        out.push('</' + tok.name + '>');
      }
      continue;
    }
    if (BLOCKED_TAGS.has(tok.name) || !/^[a-z][a-z0-9-]*$/.test(tok.name)) {
      if (!tok.selfClose) blockStack.push(tok.name);
      continue;
    }
    out.push(serializeOpen(tok.name, tok.attrs));
    if (!tok.selfClose && !VOID_TAGS.has(tok.name)) stack.push(tok.name);
  }
  return out.join('');
}

/* ============================== CSS 净化 ============================== */

const SAFE_CSS_PROPS = new Set([
  'color', 'background', 'background-color', 'background-image', 'background-position',
  'background-repeat', 'background-size', 'font', 'font-family', 'font-size', 'font-weight',
  'font-style', 'font-variant', 'line-height', 'letter-spacing', 'word-spacing', 'text-align',
  'text-decoration', 'text-transform', 'text-indent', 'text-shadow', 'white-space', 'margin',
  'margin-top', 'margin-right', 'margin-bottom', 'margin-left', 'padding', 'padding-top',
  'padding-right', 'padding-bottom', 'padding-left', 'border', 'border-top', 'border-right',
  'border-bottom', 'border-left', 'border-width', 'border-style', 'border-color', 'border-radius',
  'border-collapse', 'border-spacing', 'box-shadow', 'box-sizing', 'width', 'height',
  'min-width', 'min-height', 'max-width', 'max-height', 'display', 'visibility', 'opacity',
  'overflow', 'overflow-x', 'overflow-y', 'vertical-align', 'table-layout', 'caption-side',
  'clear', 'float', 'position', 'top', 'right', 'bottom', 'left', 'z-index', 'list-style',
  'list-style-type', 'cursor', 'outline', 'outline-color', 'outline-style', 'outline-width',
  'transform', 'transition', 'animation', 'appearance', 'user-select', 'pointer-events',
  'flex', 'flex-direction', 'flex-wrap', 'flex-grow', 'flex-shrink', 'flex-basis',
  'justify-content', 'align-items', 'align-self', 'gap', 'grid-template-columns',
  'grid-template-rows', 'grid-column', 'grid-row', 'order',
]);
const CSS_DANGER_RE = /url\s*\(|expression\s*\(|image-set\s*\(|behavior|-moz-binding|javascript\s*:|vbscript\s*:|data\s*:|@import|<!--|-->/;

function decodeCssEscapes(s) {
  return s
    .replace(/\\([0-9a-fA-F]{1,6})([ \t\n\r\f])?/g, (m, hex) => {
      try { return String.fromCodePoint(parseInt(hex, 16)); } catch { return m; }
    })
    .replace(/\\(.)/g, '$1');
}

function stripCssComments(s) {
  let prev;
  do {
    prev = s;
    s = s.replace(/\/\*[\s\S]*?\*\//g, '');
    s = s.replace(/\/\*[\s\S]*$/, '');
    s = decodeCssEscapes(s);
  } while (s !== prev);
  return s;
}

function sanitizeCss(raw) {
  const s = stripCssComments(String(raw)).replace(/<!--|-->/g, '');
  const blocks = [];
  let i = 0;
  const n = s.length;
  let buffer = '';
  while (i < n) {
    const ch = s[i];
    if (ch === '@') {
      let depth = 0;
      while (i < n) {
        if (s[i] === '{') depth++;
        else if (s[i] === '}') { depth--; i++; if (depth <= 0) break; continue; }
        else if (depth === 0 && s[i] === ';') { i++; break; }
        i++;
      }
      continue;
    }
    if (ch === '{') {
      i++;
      let depth = 1;
      let body = '';
      while (i < n && depth > 0) {
        if (s[i] === '{') depth++;
        else if (s[i] === '}') depth--;
        if (depth > 0) body += s[i];
        i++;
      }
      blocks.push(body);
      continue;
    }
    buffer += ch;
    i++;
  }
  if (buffer.trim()) blocks.push(buffer);
  const splitDecls = (body) => {
    const parts = [];
    let cur = '';
    let q = null;
    for (const c of body) {
      if (q) { cur += c; if (c === q) q = null; continue; }
      if (c === '"' || c === "'") { q = c; cur += c; continue; }
      if (c === ';') { parts.push(cur); cur = ''; continue; }
      cur += c;
    }
    if (cur.trim()) parts.push(cur);
    return parts;
  };
  const decls = [];
  for (const body of blocks) {
    for (const d of splitDecls(body)) {
      const ci = d.indexOf(':');
      if (ci < 0) continue;
      const prop = d.slice(0, ci).trim().toLowerCase();
      const value = d.slice(ci + 1).trim();
      if (!/^-?[a-z][a-z0-9-]*$/.test(prop) || !SAFE_CSS_PROPS.has(prop)) continue;
      if (!value || CSS_DANGER_RE.test(value.toLowerCase())) continue;
      decls.push(prop + ': ' + value);
    }
  }
  return decls.join('; ');
}

/* ============================== 策略净化主流程 ============================== */

const COMPONENT_WHITELIST = new Set(['WHOLE', 'RBC', 'PLASMA', 'PLATELET', 'CRYO']);
const TIER_WHITELIST = new Set(['nat-dual', 'elisa-std', 'quarantine-90d']);
const HEADER_NAME_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;

function sanitizeHeaders(val, rem) {
  const entries = [];
  for (const [k, v] of Object.entries(val)) {
    if (DANGEROUS_KEYS.has(k)) { rem.keys++; continue; }
    entries.push([k, v]);
  }
  const lowerCount = new Map();
  for (const [k] of entries) {
    const lk = k.toLowerCase();
    lowerCount.set(lk, (lowerCount.get(lk) || 0) + 1);
  }
  const out = {};
  for (const [k, v] of entries) {
    if (lowerCount.get(k.toLowerCase()) > 1) { rem.headers++; continue; }
    if (typeof k !== 'string' || !HEADER_NAME_RE.test(k) || CTRL_ZW_RE.test(k)) { rem.headers++; continue; }
    if (typeof v !== 'string' || HEADER_BAD_RE.test(k) || HEADER_BAD_RE.test(v)) { rem.headers++; continue; }
    out[k] = v;
  }
  return out;
}

function cleanNode(v, rem) {
  if (Array.isArray(v)) return v.map((item) => cleanNode(item, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (DANGEROUS_KEYS.has(k)) { rem.keys++; continue; }
    if (k === 'dispatchSyncUrl') {
      if (validateEndpoint(val, false)) out[k] = val;
      else rem.addresses++;
    } else if (k === 'donorGuideUrl' || k === 'stationMapUrl') {
      if (validateEndpoint(val, true)) out[k] = val;
      else rem.addresses++;
    } else if (k === 'bloodComponents' && Array.isArray(val)) {
      const kept = [];
      for (const c of val) {
        if (typeof c !== 'string') { rem.components++; continue; }
        const s = c.trim().toUpperCase();
        if (!COMPONENT_WHITELIST.has(s)) { rem.components++; continue; }
        if (!kept.includes(s)) kept.push(s);
      }
      out[k] = kept;
    } else if (k === 'screenTier') {
      if (typeof val === 'string' && TIER_WHITELIST.has(val.trim().toLowerCase())) {
        out[k] = val.trim().toLowerCase();
      } else rem.policies++;
    } else if (k === 'centerHeaders' && val && typeof val === 'object' && !Array.isArray(val)) {
      out[k] = sanitizeHeaders(val, rem);
    } else if ((k === 'donorNoticeHtml' || k === 'deferralNoteHtml') && typeof val === 'string') {
      out[k] = sanitizeHtml(val, (u) => validateEndpoint(u, true));
    } else if (k === 'clinicBoardCss' && typeof val === 'string') {
      out[k] = sanitizeCss(val);
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

function normalizeBag(s) {
  return String(s).trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function findSimpleCycles(adj) {
  const nodes = [...adj.keys()].sort();
  const cycles = [];
  for (const start of nodes) {
    const stack = [start];
    const onPath = new Set([start]);
    const dfs = (u) => {
      for (const w of [...(adj.get(u) || [])].sort()) {
        if (w < start) continue;
        if (w === start) { cycles.push([...stack, start]); continue; }
        if (onPath.has(w)) continue;
        onPath.add(w);
        stack.push(w);
        dfs(w);
        stack.pop();
        onPath.delete(w);
      }
    };
    dfs(start);
  }
  cycles.sort((a, b) => {
    for (let i = 0; i < Math.max(a.length, b.length); i++) {
      if (i >= a.length) return -1;
      if (i >= b.length) return 1;
      if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
    }
    return 0;
  });
  return cycles;
}

export function cleanPolicies(val) {
  const removed = { addresses: 0, components: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanNode(val, removed);

  // 同血站内变形掩饰的血袋重号
  const bagMap = new Map();
  const policies = Array.isArray(config?.policies) ? config.policies : [];
  policies.forEach((p, idx) => {
    if (!p || typeof p !== 'object' || !p.centerCode) return;
    const pid = p.id !== undefined ? String(p.id) : String(idx);
    const serials = [];
    if (Array.isArray(p.bags)) {
      for (const b of p.bags) {
        if (b && typeof b === 'object' && b.bagSerial !== undefined) serials.push(b.bagSerial);
      }
    }
    if (p.bagSerial !== undefined) serials.push(p.bagSerial);
    for (const s of serials) {
      const norm = normalizeBag(s);
      if (!norm) continue;
      if (!bagMap.has(p.centerCode)) bagMap.set(p.centerCode, new Map());
      const m = bagMap.get(p.centerCode);
      if (!m.has(norm)) m.set(norm, new Set());
      m.get(norm).add(pid);
    }
  });
  const duplicate_bags = [];
  for (const centerCode of [...bagMap.keys()].sort()) {
    for (const bagSerial of [...bagMap.get(centerCode).keys()].sort()) {
      const ids = [...bagMap.get(centerCode).get(bagSerial)].sort();
      if (ids.length >= 2) duplicate_bags.push({ centerCode, bagSerial, policies: ids });
    }
  }

  // 用血调拨形成的全部有向闭合环路
  const adj = new Map();
  for (const p of policies) {
    if (!p || typeof p !== 'object' || !p.centerCode || !Array.isArray(p.transferCenters)) continue;
    if (!adj.has(p.centerCode)) adj.set(p.centerCode, new Set());
    for (const t of p.transferCenters) {
      const target = typeof t === 'string' ? t : (t && typeof t === 'object' ? t.centerCode : null);
      if (typeof target === 'string' && target) {
        if (!adj.has(target)) adj.set(target, new Set());
        adj.get(p.centerCode).add(target);
      }
    }
  }
  const dispatch_cycles = findSimpleCycles(adj).map((cycle) => ({ centerCode: cycle[0], cycle }));

  return { ok: true, config, removed, duplicate_bags, dispatch_cycles };
}

/* ============================== 静态发布包审计 ============================== */

function listFilesRecursive(dir) {
  const out = [];
  const walk = (d) => {
    let entries;
    try { entries = readdirSync(d, { withFileTypes: true }); } catch { return; }
    for (const e of entries) {
      const full = join(d, e.name);
      if (e.isDirectory()) walk(full);
      else if (e.isFile()) out.push(full);
    }
  };
  walk(dir);
  return out;
}

function withinRoot(root, target) {
  const rel = relative(root, target);
  return rel === '' || (!rel.startsWith('..') && !isAbsolute(rel));
}

const SRI_SIZES = { sha256: 32, sha384: 48, sha512: 64 };

function classifyIntegrity(integrity, buf) {
  if (integrity === undefined || integrity === null || String(integrity).trim() === '') return 'missing';
  const tokens = String(integrity).trim().split(/\s+/);
  let sawWeak = false;
  let sawMismatch = false;
  for (const tok of tokens) {
    const dash = tok.indexOf('-');
    if (dash <= 0) return 'malformed';
    const alg = tok.slice(0, dash).toLowerCase();
    const b64 = tok.slice(dash + 1);
    if (!/^[A-Za-z0-9+/]+={0,2}$/.test(b64) || b64.length % 4 !== 0) return 'malformed';
    let digest;
    try { digest = Buffer.from(b64, 'base64'); } catch { return 'malformed'; }
    if (!(alg in SRI_SIZES)) { sawWeak = true; continue; }
    if (digest.length !== SRI_SIZES[alg]) return 'malformed'; // 字节长度不符即结构损坏
    const actual = createHash(alg).update(buf).digest();
    if (!timingSafeEqual(digest, actual)) sawMismatch = true;
  }
  if (sawWeak && !sawMismatch) return 'weak_algorithm';
  if (sawMismatch) return 'mismatch';
  return null;
}

/* ---------- SourceMap v3 逆向 ---------- */

const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_INDEX = new Map([...VLQ_ALPHABET].map((c, i) => [c, i]));

function decodeVlqSegment(seg) {
  const vals = [];
  let i = 0;
  while (i < seg.length) {
    let result = 0;
    let shift = 0;
    let cont;
    do {
      const digit = VLQ_INDEX.get(seg[i]);
      if (digit === undefined) return null;
      cont = digit & 32;
      result += (digit & 31) << shift;
      shift += 5;
      i++;
    } while (cont && i < seg.length);
    if (cont) return null;
    const neg = result & 1;
    result >>= 1;
    vals.push(neg ? -result : result);
  }
  return vals;
}

function decodeMappings(mappings) {
  const lines = [];
  for (const line of String(mappings).split(';')) {
    const segs = [];
    if (line === '') { lines.push(segs); continue; }
    let genCol = 0;
    let srcIdx = 0;
    let srcLine = 0;
    let srcCol = 0;
    for (const seg of line.split(',')) {
      if (!seg) break; // 局部坏行隔离：跳过坏段，保留本行此前有效段
      const vals = decodeVlqSegment(seg);
      if (!vals || vals.length < 1) break;
      genCol += vals[0];
      if (vals.length >= 4) {
        srcIdx += vals[1];
        srcLine += vals[2];
        srcCol += vals[3];
        segs.push({ col: genCol, src: srcIdx, sline: srcLine, scol: srcCol });
      } else {
        segs.push({ col: genCol });
      }
    }
    lines.push(segs);
  }
  return lines;
}

function normalizeJoin(baseDir, sourceRoot, source) {
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(source) || isAbsolute(source)) return source;
  if (sourceRoot && /^[a-z][a-z0-9+.-]*:\/\//i.test(sourceRoot)) {
    try {
      const u = new URL(source, sourceRoot.endsWith('/') ? sourceRoot : sourceRoot + '/');
      return u.protocol === 'file:' ? u.pathname : u.href;
    } catch { return source; }
  }
  const rootBase = sourceRoot && !isAbsolute(sourceRoot) ? join(baseDir, sourceRoot) : baseDir;
  try { return resolve(rootBase, source); } catch { return source; }
}

function buildSections(map, mapDir, visited) {
  const sections = [];
  if (Array.isArray(map.sections) && map.sections.length) {
    const ordered = [...map.sections].sort((a, b) =>
      (a.offset?.line ?? 0) - (b.offset?.line ?? 0) || (a.offset?.column ?? 0) - (b.offset?.column ?? 0));
    for (const sec of ordered) {
      const offset = { line: sec.offset?.line ?? 0, column: sec.offset?.column ?? 0 };
      if (sec.map) {
        for (const inner of buildSections(sec.map, mapDir, visited)) {
          sections.push({
            ...inner,
            offset: {
              line: offset.line + inner.offset.line,
              column: inner.offset.line === 0 ? offset.column + inner.offset.column : inner.offset.column,
            },
          });
        }
      } else if (typeof sec.url === 'string') {
        const p = resolve(mapDir, sec.url);
        if (!visited.has(p)) {
          visited.add(p);
          try {
            const loaded = buildSections(JSON.parse(readFileSync(p, 'utf8')), dirname(p), visited);
            for (const inner of loaded) sections.push({ ...inner, offset });
          } catch { /* 外链缺失则该段无源映射 */ }
        }
      }
    }
    return sections;
  }
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
  const sourceRoot = map.sourceRoot || '';
  const resolved = sources.map((s) => (typeof s === 'string' ? normalizeJoin(mapDir, sourceRoot, s) : s));
  let lines = [];
  try { lines = decodeMappings(map.mappings || ''); } catch { lines = []; }
  sections.push({ offset: { line: 0, column: 0 }, lines, sources: resolved, contents });
  return sections;
}

function findMapping(sections, genLine0, genCol0) {
  let chosen = null;
  for (const sec of sections) {
    const o = sec.offset;
    if (o.line > genLine0) break;
    if (o.line === genLine0 && o.column > genCol0) break;
    chosen = sec;
  }
  if (!chosen) return null;
  const relLine = genLine0 - chosen.offset.line;
  const relCol = genCol0 - (relLine === 0 ? chosen.offset.column : 0);
  const lineSegs = chosen.lines[relLine];
  if (!lineSegs || !lineSegs.length) return null;
  let hit = null;
  for (const seg of lineSegs) {
    if (seg.col > relCol) break;
    if (seg.src !== undefined) hit = seg;
  }
  if (!hit) return null;
  return {
    source: chosen.sources[hit.src] ?? null,
    sourceLine0: hit.sline,
    sourceCol0: hit.scol,
    content: chosen.contents[hit.src] ?? null,
  };
}

const DATA_URL_RE = /^data:([^,]*?)(;base64)?,([\s\S]*)$/;

function parseSourceMapRef(ref) {
  const dm = DATA_URL_RE.exec(ref);
  if (dm) {
    const mime = dm[1].toLowerCase();
    if (mime && !mime.includes('json') && !mime.startsWith('text/')) return null;
    if (!dm[2]) return null; // 仅接受 base64 内联
    try { return { inline: Buffer.from(dm[3], 'base64').toString('utf8') }; } catch { return null; }
  }
  return { path: ref };
}

function extractSourceMappingUrl(code) {
  const refs = [];
  const lineRe = /(^|\n)[ \t]*\/\/[#@][ \t]*sourceMappingURL=([^\r\n]+?)\s*$/gm;
  let m;
  while ((m = lineRe.exec(code))) refs.push(m[2].trim());
  const blockRe = /\/\*[#@][ \t]*sourceMappingURL=([^\s*]+)[ \t]*\*\//g;
  while ((m = blockRe.exec(code))) refs.push(m[1].trim());
  for (let i = refs.length - 1; i >= 0; i--) {
    if (refs[i]) return refs[i];
  }
  return null;
}

function loadMapFromRef(parsed, baseDir, visited) {
  if (parsed.inline !== undefined) {
    try { return buildSections(JSON.parse(parsed.inline), baseDir, visited); } catch { return null; }
  }
  const p = resolve(baseDir, parsed.path);
  if (visited.has(p)) return null;
  visited.add(p);
  try { return buildSections(JSON.parse(readFileSync(p, 'utf8')), dirname(p), visited); } catch { return null; }
}

function locateCredentials(relFile, code, scriptDir) {
  const out = [];
  const credRe = /BLD_KEY_[A-Z0-9]{16,}/g;
  const lineStarts = [0];
  for (let i = 0; i < code.length; i++) if (code[i] === '\n') lineStarts.push(i + 1);
  const posOf = (idx) => {
    let lo = 0;
    let hi = lineStarts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (lineStarts[mid] <= idx) lo = mid;
      else hi = mid - 1;
    }
    return { line0: lo, col0: idx - lineStarts[lo] };
  };
  if (!credRe.test(code)) return out;
  credRe.lastIndex = 0;
  const ref = extractSourceMappingUrl(code);
  let sections = null;
  if (ref) sections = loadMapFromRef(parseSourceMapRef(ref), scriptDir, new Set());
  let mm;
  while ((mm = credRe.exec(code))) {
    const { line0, col0 } = posOf(mm.index);
    const entry = {
      file: relFile, line: line0 + 1, column: col0 + 1,
      source: null, source_line: null, source_column: null, confirmed: false,
    };
    if (sections) {
      const hit = findMapping(sections, line0, col0);
      if (hit) {
        entry.source = hit.source;
        entry.source_line = hit.sourceLine0 + 1;
        entry.source_column = hit.sourceCol0 + 1;
        if (typeof hit.content === 'string') {
          const srcLines = hit.content.split(/\r?\n/);
          const ln = srcLines[hit.sourceLine0];
          if (ln !== undefined && ln.slice(hit.sourceCol0, hit.sourceCol0 + mm[0].length) === mm[0]) {
            entry.confirmed = true;
          }
        }
      }
    }
    out.push(entry);
  }
  return out;
}

export function auditDonorWebDist(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'donor-web-manifest.json'), 'utf8'));
  const allFiles = new Set(listFilesRecursive(root).map((p) => relative(root, p).split('\\').join('/')));
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set(['donor-web-manifest.json']);
  const importsGraph = new Map();
  const chunkEntries = Object.entries(manifest.chunks || {});

  const resolveRef = (p) => {
    if (typeof p !== 'string' || p.length === 0 || p.includes('\0')) return null;
    const target = resolve(root, p);
    if (!withinRoot(root, target)) return null;
    return relative(root, target).split('\\').join('/');
  };

  for (const [id, spec] of chunkEntries) {
    if (!spec || typeof spec !== 'object') continue;
    importsGraph.set(id, Array.isArray(spec.imports) ? spec.imports.filter((x) => typeof x === 'string') : []);
    const refs = [];
    if (spec.file) refs.push({ path: spec.file, isFile: true });
    if (Array.isArray(spec.assets)) for (const a of spec.assets) refs.push({ path: a, isFile: false });
    else if (typeof spec.assets === 'string') refs.push({ path: spec.assets, isFile: false });
    for (const r of refs) {
      const rel = resolveRef(r.path);
      if (!rel || !allFiles.has(rel)) {
        broken_refs.push({ chunk: id, path: r.path });
        continue;
      }
      referenced.add(rel);
      if (!r.isFile) continue;
      const buf = readFileSync(join(root, rel));
      const reason = classifyIntegrity(spec.integrity, buf);
      if (reason) sri_issues.push({ chunk: id, path: rel, reason });
    }
  }
  broken_refs.sort((a, b) =>
    (a.chunk < b.chunk ? -1 : a.chunk > b.chunk ? 1 : 0)
    || (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));

  const orphan_assets = [...allFiles].filter((f) => !referenced.has(f) && !f.endsWith('.map')).sort();

  const adj = new Map();
  for (const [id, deps] of importsGraph) {
    if (!adj.has(id)) adj.set(id, new Set());
    for (const d of deps) {
      if (!adj.has(d)) adj.set(d, new Set());
      adj.get(id).add(d);
    }
  }
  const module_cycles = findSimpleCycles(adj);

  const credential_locations = [];
  for (const [id, spec] of chunkEntries) {
    if (!spec?.file || typeof spec.file !== 'string') continue;
    const rel = resolveRef(spec.file);
    if (!rel || !allFiles.has(rel) || !/\.(mjs|js|cjs|jsx|mts|ts)$/.test(rel)) continue;
    const abs = join(root, rel);
    const code = readFileSync(abs, 'utf8');
    credential_locations.push(...locateCredentials(rel, code, dirname(abs)));
  }
  credential_locations.sort((a, b) =>
    (a.file < b.file ? -1 : a.file > b.file ? 1 : 0)
    || (a.line - b.line) || (a.column - b.column));

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}

/* ============================== 基准与 CLI ============================== */

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanPolicies(src);
  const a = auditDonorWebDist(dir);
  return {
    ok: true, policies: (c.config.policies || []).length, removed: c.removed,
    duplicate_bags: c.duplicate_bags.length, dispatch_cycles: c.dispatch_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanPolicies(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditDonorWebDist(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node bloodguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}