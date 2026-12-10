import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve, relative, dirname, posix, sep } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ------------------------------------------------------------------ */
/* 通用工具                                                            */
/* ------------------------------------------------------------------ */

const FORBIDDEN_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const MODE_WHITELIST = new Set(['NORMAL', 'COLD_SNAP', 'PEAK_SHAVE', 'MAINTENANCE', 'BYPASS']);
const LOOP_WHITELIST = new Set(['primary-steam', 'primary-water', 'secondary-zone']);
const SRI_LENGTHS = { sha256: 32, sha384: 48, sha512: 64 };
const WEAK_SRI_ALGS = new Set(['sha1', 'md5', 'sha0', 'ripemd160']);
const STRICT_STD_B64 = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;

const isPlainObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
function cmpArr(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const c = cmpStr(String(a[i]), String(b[i]));
    if (c !== 0) return c;
  }
  return a.length - b.length;
}

/** 1-based 行号与列号（列从行首第一个字符起算 1）。 */
function lineColAt(text, index) {
  let line = 1;
  let lastNl = -1;
  const end = Math.min(index, text.length);
  for (let i = 0; i < end; i++) if (text.charCodeAt(i) === 10) { line++; lastNl = i; }
  return { line, column: index - lastNl };
}

/** 枚举有向图中的全部简单环，每个环以最小字典序节点旋转开头并在尾部闭合。 */
function enumerateDirectedCycles(adj) {
  const nodes = [...adj.keys()].sort(cmpStr);
  const cycles = [];
  for (const start of nodes) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (u) => {
      const nbrs = [...(adj.get(u) || [])].sort(cmpStr);
      for (const v of nbrs) {
        if (v === start) { cycles.push([...path, start]); continue; }
        if (onPath.has(v) || v < start) continue;
        onPath.add(v);
        path.push(v);
        dfs(v);
        path.pop();
        onPath.delete(v);
      }
    };
    dfs(start);
  }
  const seen = new Set();
  const out = [];
  for (const c of cycles) {
    const key = c.join('\u0000');
    if (!seen.has(key)) { seen.add(key); out.push(c); }
  }
  out.sort(cmpArr);
  return out;
}

/* ------------------------------------------------------------------ */
/* HTML 实体多轮解码                                                    */
/* ------------------------------------------------------------------ */

const NAMED_ENTITIES = {
  lt: '<', gt: '>', amp: '&', quot: '"', apos: "'", nbsp: ' ', copy: '©',
  reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”', laquo: '«',
  raquo: '»', middot: '·', deg: '°', plusmn: '±', times: '×',
  divide: '÷', minus: '−', le: '≤', ge: '≥', ne: '≠',
  'infin': '∞', sum: '∑', radic: '√', micro: 'µ', para: '¶',
  sect: '§', bull: '•', dagger: '†', Dagger: '‡', permil: '‰',
  prime: '′', Prime: '″', euro: '€', pound: '£', yen: '¥',
  cent: '¢', frac12: '½', frac14: '¼', frac34: '¾',
  larr: '←', uarr: '↑', rarr: '→', darr: '↓', harr: '↔',
  nbsp: ' ', ThinSpace: ' ', ensp: ' ', emsp: ' ',
};

/** 多轮递归解码 HTML 实体至不动点（数字/十六进制/常见命名实体）。 */
function decodeEntitiesFixed(input, maxRounds = 8) {
  let s = String(input);
  for (let r = 0; r < maxRounds; r++) {
    const next = s.replace(/&(#[xX][0-9a-fA-F]+|#[0-9]+|[a-zA-Z][a-zA-Z0-9-]*);/g, (m, ent) => {
      if (ent.charAt(0) === '#') {
        const isHex = ent.charAt(1) === 'x' || ent.charAt(1) === 'X';
        const code = parseInt(ent.slice(isHex ? 2 : 1), isHex ? 16 : 10);
        if (Number.isFinite(code) && code >= 0 && code <= 0x10ffff) {
          try { return String.fromCodePoint(code); } catch { return m; }
        }
        return m;
      }
      const repl = NAMED_ENTITIES[ent.toLowerCase()];
      return repl === undefined ? m : repl;
    });
    if (next === s) break;
    s = next;
  }
  return s;
}

/* ------------------------------------------------------------------ */
/* 端点 / 主机安全校验                                                  */
/* ------------------------------------------------------------------ */

function hasUnsafeControl(s) {
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c <= 0x1f || c === 0x7f) return true;
    if (c >= 0x200b && c <= 0x200f) return true;
    if (c === 0x2028 || c === 0x2029) return true;
    if (c >= 0x202a && c <= 0x202e) return true;
    if (c === 0x2060 || c === 0xfeff) return true;
  }
  return false;
}
const CTRL_OR_ZW = { test: (s) => hasUnsafeControl(String(s)) };

/** 按字节还原 %XX（仅用于穿越段分析，ASCII 分隔符/点号均可正确还原）。 */
function percentDecodeBytes(s) {
  return s.replace(/%([0-9a-fA-F]{2})/g, (m, h) => String.fromCharCode(parseInt(h, 16)));
}

/** 多层 URL 编码后的 . / .. 穿越段、编码反斜杠与编码控制字符检测。 */
function pathHasEncodedTraversal(rawPath) {
  let cur = rawPath;
  for (let round = 0; round < 6; round++) {
    const dec = percentDecodeBytes(cur);
    if (CTRL_OR_ZW.test(dec) || dec.includes('\\')) return true;
    for (const seg of dec.split('/')) {
      if (seg === '.' || seg === '..') return true;
    }
    if (dec === cur) break;
    cur = dec;
  }
  return false;
}

/** 安全站内相对路径：单 / 开头，不含 //、反斜杠、控制/零宽字符与多层编码穿越。 */
function isSafeRelativePath(p) {
  if (typeof p !== 'string' || p.length === 0) return false;
  if (!p.startsWith('/')) return false;
  if (p.includes('//')) return false;
  if (p.includes('\\') || CTRL_OR_ZW.test(p)) return false;
  if (pathHasEncodedTraversal(p)) return false;
  return true;
}

/**
 * 解析 IPv4 字面量，覆盖点分十进制、八进制（前导 0）、十六进制（0x）、
 * 单整数十进制与 inet_aton 简写。返回 null 表示不是 IPv4 字面量；
 * variant=true 表示非标准点分十进制呈现（按契约一律拒绝）。
 */
function parseIpv4(host) {
  if (!/^[0-9a-fA-FxX.]+$/.test(host)) return null;
  const parts = host.split('.');
  if (parts.length < 1 || parts.length > 4) return null;
  const nums = [];
  let variant = parts.length !== 4;
  for (const part of parts) {
    let n;
    if (/^0[xX][0-9a-fA-F]+$/.test(part)) { n = parseInt(part.slice(2), 16); variant = true; }
    else if (/^0[0-7]+$/.test(part) && part.length > 1) { n = parseInt(part, 8); variant = true; }
    else if (/^(0|[1-9][0-9]*)$/.test(part)) { n = parseInt(part, 10); }
    else return null;
    nums.push(n);
  }
  const widths = parts.length === 4 ? [8, 8, 8, 8]
    : parts.length === 3 ? [8, 8, 16]
    : parts.length === 2 ? [8, 24]
    : [32];
  const bytes = [0, 0, 0, 0];
  let bitOffset = 0;
  for (let i = parts.length - 1; i >= 0; i--) {
    const w = widths[i];
    const n = nums[i];
    if (!Number.isInteger(n) || n < 0 || n > (w === 32 ? 0xffffffff : (1 << w) - 1)) return { bytes: null, variant: true };
    if (w === 8) bytes[i] = n;
    else {
      const shift = w === 16 ? (i === 2 ? 0 : 8) : w === 24 ? 0 : 0;
      if (parts.length === 3 && i === 2) { bytes[2] = (n >> 8) & 255; bytes[3] = n & 255; }
      else if (parts.length === 2 && i === 1) { bytes[1] = (n >> 16) & 255; bytes[2] = (n >> 8) & 255; bytes[3] = n & 255; }
      else if (parts.length === 1) { bytes[0] = (n >> 24) & 255; bytes[1] = (n >> 16) & 255; bytes[2] = (n >> 8) & 255; bytes[3] = n & 255; }
    }
  }
  if (parts.length === 4 && nums.every((n) => n <= 255) && !variant) return { bytes: nums, variant: false };
  return { bytes, variant };
}

/** 规范化 IPv4 字节是否属于公网（拒绝各类特殊/保留段）。 */
function ipv4BytesArePublic(b) {
  const [a, b1, c] = b;
  if (a === 0) return false;                 // 0.0.0.0/8 零网段
  if (a === 10) return false;               // 私网
  if (a === 127) return false;              // 回环
  if (a === 169 && b1 === 254) return false; // 链路本地
  if (a === 172 && b1 >= 16 && b1 <= 31) return false; // 私网 172.16/12
  if (a === 192 && b1 === 168) return false; // 私网
  if (a === 100 && b1 >= 64 && b1 <= 127) return false; // CGNAT 运营商共享 100.64/10
  if (a === 192 && b1 === 0 && (c === 0 || c === 2)) return false; // 192.0.0/24、文档 192.0.2/24
  if (a === 198 && b1 === 51 && c === 100) return false; // 文档 198.51.100/24
  if (a === 203 && b1 === 0 && c === 113) return false; // 文档 203.0.113/24
  if (a === 198 && b1 >= 18 && b1 <= 19) return false; // 基准测试 198.18/15
  if (a === 192 && b1 === 88 && c === 99) return false; // 6to4 中继任播
  if (a >= 224) return false;              // 组播 224/4 与保留 240/4（含广播）
  return true;
}

/** 解析 IPv6 字面量为 8 个 16 位组（支持 :: 与内嵌 IPv4）。 */
function parseIpv6(raw0) {
  const h0 = raw0.split('%')[0];
  let h = h0;
  let embeddedVariant = false;
  const colon = h.lastIndexOf(':');
  const tail = colon >= 0 ? h.slice(colon + 1) : '';
  if (tail.includes('.')) {
    const v4 = parseIpv4(tail);
    if (!v4 || !v4.bytes) return null;
    embeddedVariant = v4.variant;
    const [a, b, c, d] = v4.bytes;
    h = h.slice(0, colon + 1) + ((a << 8) | b).toString(16) + ':' + ((c << 8) | d).toString(16);
  }
  let parts;
  if (h.includes('::')) {
    const idx = h.indexOf('::');
    const left = h.slice(0, idx);
    const right = h.slice(idx + 2);
    const lp = left ? left.split(':') : [];
    const rp = right ? right.split(':') : [];
    const missing = 8 - lp.length - rp.length;
    if (missing < 0) return null;
    parts = [...lp, ...new Array(missing).fill('0'), ...rp];
  } else {
    parts = h.split(':');
  }
  if (parts.length !== 8) return null;
  const groups = [];
  for (const p of parts) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(p)) return null;
    groups.push(parseInt(p, 16));
  }
  return { groups, embeddedVariant };
}

/** IPv6 公网判定：拒绝未指定/回环/ULA/链路本地/组播/文档/映射私网/NAT64/6to4/Teredo。 */
function ipv6IsPublic(parsed) {
  const g = parsed.groups;
  if (parsed.embeddedVariant) return false;
  const zeroRange = (i, j) => { for (let i2 = i; i2 <= j; i2++) if (g[i2] !== 0) return false; return true; };
  if (g.every((x) => x === 0)) return false;                    // :: 未指定
  if (zeroRange(0, 6) && g[7] === 1) return false;             // ::1 回环
  if ((g[0] & 0xff00) === 0xff00) return false;                // ff00::/8 多播
  if ((g[0] & 0xfe00) === 0xfc00) return false;               // fc00::/7 ULA
  if ((g[0] & 0xffc0) === 0xfe80) return false;              // fe80::/10 链路本地
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false;       // 2001:db8::/32 文档
  const v4Of = (i) => [(g[i] >> 8) & 255, g[i] & 255, (g[i + 1] >> 8) & 255, g[i + 1] & 255];
  if (zeroRange(0, 5) && (g[6] !== 0 || g[7] !== 0)) {
    // IPv4 兼容地址 ::a.b.c.d（::/96，前 96 位为 0，区别于 ::ffff: 映射）
    return ipv4BytesArePublic(v4Of(6));
  }
  if (zeroRange(0, 4) && g[5] === 0xffff) return ipv4BytesArePublic(v4Of(6)); // ::ffff: 映射私网
  if (g[0] === 0x0064 && g[1] === 0xff9b && zeroRange(2, 5)) return ipv4BytesArePublic(v4Of(6)); // 64:ff9b::/96
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0001) return false;   // 64:ff9b:1::/48
  if (g[0] === 0x2002) return false;                                          // 6to4 2002::/16
  if (g[0] === 0x2001 && g[1] === 0x0000) return false;                      // Teredo 2001:0000::/32
  return true;
}

/** 域名形态主机的内网/保留后缀判定（不做 DNS 解析，零依赖离线）。 */
function domainHostIsPublic(host) {
  const h = host.toLowerCase().replace(/\.+$/, '');
  if (h === 'localhost' || h.endsWith('.localhost')) return false;
  if (h === 'local' || h.endsWith('.local')) return false;
  if (h === 'internal' || h.endsWith('.internal')) return false;
  if (h === 'home.arpa' || h.endsWith('.home.arpa')) return false;
  return true;
}

/** 绝对 https 公网地址安全判定（含凭据、主机段、编码穿越等全部约束）。 */
function isSafePublicHttps(raw) {
  if (typeof raw !== 'string' || CTRL_OR_ZW.test(raw)) return false;
  let u;
  try { u = new URL(raw); } catch { return false; }
  if (u.protocol.toLowerCase() !== 'https:') return false;
  if (u.username !== '' || u.password !== '') return false;
  const schemeColon = raw.indexOf(':');
  const rest = raw.slice(schemeColon + 1);
  if (!rest.startsWith('//')) return false;
  let p = 2;
  while (p < rest.length && rest[p] !== '/' && rest[p] !== '?' && rest[p] !== '#') p++;
  const authority = rest.slice(2, p);
  if (authority.includes('@')) return false; // 内嵌凭据（含空 userinfo）
  const pathRaw = rest[p] === '/' ? rest.slice(p).split(/[?#]/)[0] : '';
  let hostRaw;
  if (authority.startsWith('[')) {
    const end = authority.indexOf(']');
    if (end === -1) return false;
    hostRaw = authority.slice(1, end);
    const ip = parseIpv6(hostRaw);
    if (!ip || !ipv6IsPublic(ip)) return false;
  } else {
    hostRaw = authority.split(':')[0];
    const v4 = parseIpv4(hostRaw);
    if (v4) {
      if (v4.variant || !v4.bytes || !ipv4BytesArePublic(v4.bytes)) return false;
    } else if (!domainHostIsPublic(hostRaw)) {
      return false;
    }
  }
  if (pathRaw && pathHasEncodedTraversal(pathRaw)) return false;
  return true;
}

/**
 * 差异化端点校验。
 * kind='boiler'：仅允许安全公网 https（拒绝相对路径与非加密链接）。
 * kind='page'：允许安全站内相对路径或安全公网 https。
 */
function validateEndpoint(raw, kind) {
  if (typeof raw !== 'string') return false;
  if (kind === 'boiler') return isSafePublicHttps(raw);
  return isSafeRelativePath(raw) || isSafePublicHttps(raw);
}


/* ------------------------------------------------------------------ */
/* 停暖通知 / 阀门告警富文本：抗变异 HTML 净化                          */
/* ------------------------------------------------------------------ */

const HTML_SAFE_TAGS = new Set((
  'p div span h1 h2 h3 h4 h5 h6 br hr ul ol li dl dt dd ' +
  'table thead tbody tfoot tr td th caption colgroup col ' +
  'strong b em i u s strike del ins sub sup blockquote q cite code pre kbd samp var small big mark abbr time address figure figcaption details summary img a wbr'
).split(' '));
const HTML_VOID_TAGS = new Set(['br', 'hr', 'img', 'col', 'wbr']);
const HTML_DANGEROUS_TAGS = new Set((
  'script style iframe object embed applet form input button select textarea option optgroup ' +
  'label fieldset legend link meta base title head body html noscript noframes template slot ' +
  'portal svg math audio video source track canvas map area frame frameset marquee'
).split(' '));

function parseTagAttributes(body) {
  const attrs = [];
  const L = body.length;
  let k = 0;
  while (k < L) {
    while (k < L && /\s/.test(body[k])) k++;
    if (k >= L || body[k] === '/' || body[k] === '>') break;
    const nameStart = k;
    while (k < L && !/[\s=/>]/.test(body[k])) k++;
    const name = body.slice(nameStart, k);
    while (k < L && /\s/.test(body[k])) k++;
    let value = '';
    if (body[k] === '=') {
      k++;
      while (k < L && /\s/.test(body[k])) k++;
      if (body[k] === '"' || body[k] === "'") {
        const q = body[k];
        k++;
        const vs = k;
        while (k < L && body[k] !== q) k++;
        value = body.slice(vs, k);
        if (body[k] === q) k++;
      } else {
        const vs = k;
        while (k < L && !/[\s>]/.test(body[k])) k++;
        value = body.slice(vs, k);
      }
    }
    if (name) attrs.push({ name, value });
  }
  return attrs;
}

/** 容错 HTML 树解析：注释/CDATA/声明直接丢弃，标签子树按嵌套结构构建。 */
function parseHtmlTree(src) {
  const root = { type: 'root', children: [] };
  const stack = [root];
  const n = src.length;
  let i = 0;
  const appendText = (text) => {
    if (text) stack[stack.length - 1].children.push({ type: 'text', value: text });
  };
  while (i < n) {
    if (src.startsWith('<!--', i)) {
      const end = src.indexOf('-->', i + 4);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (src.startsWith('<![CDATA[', i)) {
      const end = src.indexOf(']]>', i + 9);
      i = end === -1 ? n : end + 3;
      continue;
    }
    if (src[i] === '<') {
      const nx = src[i + 1];
      if (nx === '!' || nx === '?') { // <!DOCTYPE> 等声明与 <?xml> 处理指令
        const end = src.indexOf('>', i + 2);
        i = end === -1 ? n : end + 1;
        continue;
      }
      const tm = /^<\/?([a-zA-Z][a-zA-Z0-9-]*)/.exec(src.slice(i));
      if (!tm) { appendText('<'); i++; continue; }
      const isClose = src[i + 1] === '/';
      const name = tm[1].toLowerCase();
      const nameEnd = i + tm[0].length;
      let j = nameEnd;
      let quote = null;
      let gt = -1;
      while (j < n) {
        const ch = src[j];
        if (quote) { if (ch === quote) quote = null; }
        else if (ch === '"' || ch === "'") quote = ch;
        else if (ch === '>') { gt = j; j++; break; }
        j++;
      }
      const bodyEnd = gt === -1 ? j : gt;
      const tagBody = src.slice(nameEnd, bodyEnd);
      const selfClose = gt !== -1 && src[gt - 1] === '/';
      if (isClose) {
        for (let k = stack.length - 1; k > 0; k--) {
          if (stack[k].name === name) { stack.length = k; break; }
        }
      } else {
        const el = { type: 'el', name, attrs: parseTagAttributes(tagBody), children: [] };
        stack[stack.length - 1].children.push(el);
        if (!selfClose && !HTML_VOID_TAGS.has(name)) stack.push(el);
      }
      i = j;
      continue;
    }
    const nextLt = src.indexOf('<', i + 1);
    const textEnd = nextLt === -1 ? n : nextLt;
    appendText(src.slice(i, textEnd));
    i = textEnd;
  }
  return root;
}

function escapeHtmlText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function escapeHtmlAttr(s) {
  return escapeHtmlText(s).replace(/"/g, '&quot;');
}
function isSafeAnchorHref(href) {
  return /^#[\w.-]+$/.test(href) || validateEndpoint(href, 'page');
}

function renderSanitizedHtml(nodes) {
  let out = '';
  for (const node of nodes) {
    if (node.type === 'text') {
      out += escapeHtmlText(decodeEntitiesFixed(node.value));
      continue;
    }
    const name = node.name;
    if (HTML_DANGEROUS_TAGS.has(name)) continue; // 危险标签整棵子树剥离
    if (!HTML_SAFE_TAGS.has(name)) { out += renderSanitizedHtml(node.children); continue; } // 未知标签去壳
    const kept = [];
    for (const a of node.attrs) {
      const an = decodeEntitiesFixed(a.name).toLowerCase().trim();
      if (an.startsWith('on') || an === 'style') continue; // 事件属性与行内样式
      const av = decodeEntitiesFixed(a.value);
      if (an === 'class' || an === 'lang' || an === 'title') kept.push([an, av]);
      else if (name === 'img' && an === 'alt') kept.push(['alt', av]);
      else if (name === 'img' && an === 'src' && validateEndpoint(av, 'page')) kept.push(['src', av]);
      else if (name === 'a' && an === 'href' && isSafeAnchorHref(av)) kept.push(['href', av]);
    }
    const attrStr = kept.map(([k, v]) => ` ${k}="${escapeHtmlAttr(v)}"`).join('');
    if (HTML_VOID_TAGS.has(name)) { out += `<${name}${attrStr}>`; continue; }
    out += `<${name}${attrStr}>` + renderSanitizedHtml(node.children) + `</${name}>`;
  }
  return out;
}

export function sanitizeHtml(input) {
  return renderSanitizedHtml(parseHtmlTree(String(input)).children);
}

/* ------------------------------------------------------------------ */
/* 公告大屏样式：注释剥离 + 反斜杠十六进制转义还原 + 危险声明清除        */
/* ------------------------------------------------------------------ */

const CSS_DANGEROUS_PROPS = new Set(['behavior', '-moz-binding']);

function removeCssComments(s) {
  return s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\*[\s\S]*$/, '');
}

function decodeCssBackslashEscapes(s) {
  return s
    .replace(/\\([0-9a-fA-F]{1,6})[ \t\n\r\f]?/g, (m, hex) => {
      try { return String.fromCodePoint(parseInt(hex, 16)); } catch { return m; }
    })
    .replace(/\\([\s\S])/g, '$1');
}

function splitCssDeclarations(s) {
  const parts = [];
  let depth = 0;
  let quote = null;
  let start = 0;
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (quote) { if (ch === quote) quote = null; continue; }
    if (ch === '"' || ch === "'") { quote = ch; continue; }
    if (ch === '(' || ch === '[') depth++;
    else if (ch === ')' || ch === ']') depth = Math.max(0, depth - 1);
    else if (ch === ';' && depth === 0) { parts.push(s.slice(start, i)); start = i + 1; }
  }
  parts.push(s.slice(start));
  return parts;
}

function cssValueIsDangerous(v) {
  return /expression\s*\(/i.test(v)
    || /url\s*\(/i.test(v)
    || /image-set\s*\(/i.test(v)
    || /\bbehavior\b/i.test(v)
    || /-moz-binding/i.test(v)
    || /\b(?:javascript|vbscript)\s*:/i.test(v);
}

export function sanitizeCss(input) {
  let s = removeCssComments(String(input));
  s = decodeCssBackslashEscapes(s); // 还原注释/十六进制反斜杠伪装
  s = removeCssComments(s);         // 解码后二次去注释
  const kept = [];
  for (const part of splitCssDeclarations(s)) {
    const seg = part.trim();
    if (!seg) continue;
    if (/^@import\b/i.test(seg)) continue; // 外部导入
    if (seg.charAt(0) === '@') continue;   // 样式声明上下文中的其余 at 规则
    const colon = seg.indexOf(':');
    if (colon <= 0) continue;
    const prop = seg.slice(0, colon).trim().toLowerCase();
    const value = seg.slice(colon + 1).trim();
    if (CSS_DANGEROUS_PROPS.has(prop)) continue;
    if (cssValueIsDangerous(value)) continue;
    kept.push(`${prop}: ${value}`);
  }
  return kept.join('; ');
}

/* ------------------------------------------------------------------ */
/* 供暖模式 / 回路类型 / 调度请求头                                      */
/* ------------------------------------------------------------------ */

function cleanModes(arr, rem) {
  if (!Array.isArray(arr)) return arr;
  const kept = [];
  const seen = new Set();
  for (const m of arr) {
    if (typeof m !== 'string') { rem.modes++; continue; }
    const norm = m.trim().toUpperCase();
    if (!MODE_WHITELIST.has(norm)) { rem.modes++; continue; }
    if (!seen.has(norm)) { seen.add(norm); kept.push(norm); }
  }
  return kept;
}

function cleanPipeLoop(val, rem) {
  if (typeof val !== 'string') { rem.policies++; return undefined; }
  const norm = val.trim().toLowerCase();
  if (!LOOP_WHITELIST.has(norm)) { rem.policies++; return undefined; }
  return norm;
}

function cleanOpsHeaders(h, rem) {
  if (Array.isArray(h)) return h.map((x) => cleanNode(x, rem));
  if (!isPlainObject(h)) return h;
  const entries = Object.entries(h);
  const nameCount = new Map();
  const candidates = [];
  for (const [k, v] of entries) {
    if (FORBIDDEN_KEYS.has(k)) { rem.keys++; continue; } // 保留键计入 keys，不参与重名统计
    const low = k.toLowerCase();
    nameCount.set(low, (nameCount.get(low) || 0) + 1);
    candidates.push([k, v]);
  }
  const duplicates = new Set();
  for (const [name, count] of nameCount) if (count > 1) duplicates.add(name);
  const out = {};
  for (const [k, v] of candidates) {
    const badKey = /[\r\n\0]/.test(k);
    const badValue = typeof v !== 'string' || /[\r\n\0]/.test(v);
    if (duplicates.has(k.toLowerCase()) || badKey || badValue) { rem.headers++; continue; }
    out[k] = v;
  }
  return out;
}

function cleanNode(v, rem) {
  if (Array.isArray(v)) return v.map((x) => cleanNode(x, rem));
  if (!isPlainObject(v)) return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (FORBIDDEN_KEYS.has(k)) { rem.keys++; continue; } // 原型链保留键逐层剥离
    if (k === 'boilerDispatchUrl') {
      if (validateEndpoint(val, 'boiler')) out[k] = val;
      else rem.addresses++;
    } else if (k === 'outageNoticeUrl' || k === 'tempCurveUrl') {
      if (validateEndpoint(val, 'page')) out[k] = val;
      else rem.addresses++;
    } else if (k === 'supplyModes') {
      out[k] = Array.isArray(val) ? cleanModes(val, rem) : cleanNode(val, rem);
    } else if (k === 'pipeLoop') {
      const cleaned = cleanPipeLoop(val, rem);
      if (cleaned !== undefined) out[k] = cleaned;
    } else if (k === 'opsHeaders') {
      out[k] = cleanOpsHeaders(val, rem);
    } else if ((k === 'outageBodyHtml' || k === 'valveAlertHtml') && typeof val === 'string') {
      out[k] = sanitizeHtml(val);
    } else if (k === 'boardStyleCss' && typeof val === 'string') {
      out[k] = sanitizeCss(val);
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* 片区拓扑巡检：标牌重号 + 下游有向简单环                               */
/* ------------------------------------------------------------------ */

function normalizeStationTag(tag) {
  return String(tag).trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function subNodeLabel(x) {
  if (typeof x === 'string') return x;
  if (isPlainObject(x)) {
    for (const key of ['stationTag', 'id', 'tag', 'code', 'name', 'subId']) {
      if (typeof x[key] === 'string') return x[key];
    }
  }
  return null;
}

function findDuplicateStations(policies) {
  const byDistrict = new Map();
  policies.forEach((p, idx) => {
    if (!isPlainObject(p)) return;
    const dc = p.districtCode == null ? '' : String(p.districtCode);
    const policyId = p.id != null ? String(p.id) : `#${idx}`;
    const tags = new Set();
    if (Array.isArray(p.stations)) {
      for (const st of p.stations) {
        const raw = isPlainObject(st) ? st.stationTag : st;
        if (typeof raw === 'string') tags.add(normalizeStationTag(raw));
      }
    }
    if (!byDistrict.has(dc)) byDistrict.set(dc, new Map());
    const tagMap = byDistrict.get(dc);
    for (const tag of tags) {
      if (!tagMap.has(tag)) tagMap.set(tag, new Set());
      tagMap.get(tag).add(policyId);
    }
  });
  const rows = [];
  for (const [districtCode, tagMap] of byDistrict) {
    for (const [stationTag, ids] of tagMap) {
      if (ids.size >= 2) {
        rows.push({ districtCode, stationTag, policies: [...ids].sort(cmpStr) });
      }
    }
  }
  rows.sort((a, b) => cmpStr(a.districtCode, b.districtCode)
    || cmpStr(a.stationTag, b.stationTag)
    || cmpArr(a.policies, b.policies));
  return rows;
}

function findThermalCycles(policies) {
  const byDistrict = new Map();
  for (const p of policies) {
    if (!isPlainObject(p)) continue;
    const dc = p.districtCode == null ? '' : String(p.districtCode);
    if (!byDistrict.has(dc)) byDistrict.set(dc, new Map());
    const adj = byDistrict.get(dc);
    const sources = new Set();
    if (p.id != null) sources.add(String(p.id));
    if (Array.isArray(p.stations)) {
      for (const st of p.stations) {
        const raw = isPlainObject(st) ? st.stationTag : st;
        if (typeof raw === 'string') sources.add(normalizeStationTag(raw));
      }
    }
    const targets = [];
    if (Array.isArray(p.downstreamSubs)) {
      for (const sub of p.downstreamSubs) {
        const label = subNodeLabel(sub);
        if (label) targets.push(label);
      }
    }
    for (const from of sources) {
      if (!adj.has(from)) adj.set(from, new Set());
      for (const to of targets) {
        if (!adj.has(to)) adj.set(to, new Set());
        adj.get(from).add(to);
      }
    }
  }
  const rows = [];
  for (const [districtCode, adj] of byDistrict) {
    for (const cycle of enumerateDirectedCycles(adj)) rows.push({ districtCode, cycle });
  }
  rows.sort((a, b) => cmpStr(a.districtCode, b.districtCode) || cmpArr(a.cycle, b.cycle));
  return rows;
}

export function cleanHeatingPolicies(val) {
  const removed = { addresses: 0, modes: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanNode(val == null ? {} : val, removed);
  const policies = isPlainObject(config) && Array.isArray(config.policies) ? config.policies : [];
  return {
    ok: true,
    config,
    removed,
    duplicate_stations: findDuplicateStations(policies),
    thermal_cycles: findThermalCycles(policies),
  };
}


/* ------------------------------------------------------------------ */
/* 热力端发布包审计：递归遍历 / 断链越界 / 强 SRI / 孤儿 / 模块环        */
/* ------------------------------------------------------------------ */

function walkRegularFiles(root) {
  const out = [];
  const walk = (dir, prefix) => {
    let entries;
    try { entries = readdirSync(dir, { withFileTypes: true }); } catch { return; }
    for (const ent of entries) {
      const rel = prefix ? `${prefix}/${ent.name}` : ent.name;
      const abs = join(dir, ent.name);
      if (ent.isDirectory()) walk(abs, rel);
      else if (ent.isFile()) out.push(rel);
    }
  };
  walk(root, '');
  return out;
}

function lexicalNormalize(p) {
  const absolute = p.startsWith('/');
  const parts = [];
  for (const seg of p.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      if (parts.length && parts[parts.length - 1] !== '..') parts.pop();
      else if (!absolute) parts.push('..');
    } else parts.push(seg);
  }
  return (absolute ? '/' : '') + parts.join('/');
}

/** 严格多摘要 SRI：标准 base64、算法字节长度严格匹配，区分四类问题。 */
function verifyIntegrity(chunk, path, integrity, buf, issues) {
  if (integrity === undefined || integrity === null || String(integrity).trim() === '') {
    issues.push({ chunk, path, reason: 'missing' });
    return;
  }
  const tokens = String(integrity).trim().split(/\s+/);
  let weak = false;
  let malformed = false;
  let matched = false;
  for (const tok of tokens) {
    const dash = tok.indexOf('-');
    if (dash <= 0) { malformed = true; continue; }
    const alg = tok.slice(0, dash).toLowerCase();
    const b64 = tok.slice(dash + 1);
    if (WEAK_SRI_ALGS.has(alg)) { weak = true; continue; }
    const expectedLen = SRI_LENGTHS[alg];
    if (!expectedLen) { malformed = true; continue; }
    if (!STRICT_STD_B64.test(b64)) { malformed = true; continue; }
    const digest = Buffer.from(b64, 'base64');
    if (digest.length !== expectedLen || digest.toString('base64') !== b64) { malformed = true; continue; }
    const hash = createHash(alg).update(buf).digest();
    if (hash.length === digest.length && hash.equals(digest)) matched = true;
  }
  if (weak) issues.push({ chunk, path, reason: 'weak_algorithm' });
  else if (malformed) issues.push({ chunk, path, reason: 'malformed' });
  else if (!matched) issues.push({ chunk, path, reason: 'mismatch' });
}

function normalizeImportRef(fromRel, imp, fileSet, referenced) {
  const p = String(imp).replace(/\\/g, '/');
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(p)) return p; // node:fs / webpack:// 等说明符原样
  if (!p.startsWith('.') && !p.startsWith('/')) return p; // 裸包名
  const fromDir = fromRel && fromRel.includes('/') ? fromRel.slice(0, fromRel.lastIndexOf('/')) : '';
  const chunkRel = lexicalNormalize(fromDir ? `${fromDir}/${p}` : p);
  const rootRel = lexicalNormalize(p.replace(/^\//, '').replace(/^\.\//, ''));
  if (fileSet.has(chunkRel) || referenced.has(chunkRel)) return chunkRel;
  if (fileSet.has(rootRel) || referenced.has(rootRel)) return rootRel;
  return p.startsWith('/') ? rootRel : chunkRel;
}

/* ------------------------------------------------------------------ */
/* SourceMap v3 逆向溯源：最末指令 / 外链 / 内联 data / sections / VLQ   */
/* ------------------------------------------------------------------ */

const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map([...VLQ_ALPHABET].map((c, i) => [c, i]));

function vlqDecode(str, pos) {
  let result = 0;
  let shift = 0;
  for (;;) {
    const ch = str.charAt(pos++);
    const digit = VLQ_VALUE.get(ch);
    if (digit === undefined) throw new Error('bad VLQ character');
    result |= (digit & 31) << shift;
    if ((digit & 32) === 0) break;
    shift += 5;
    if (shift > 40) throw new Error('VLQ sequence too long');
  }
  return { value: (result & 1) ? -(result >> 1) : (result >> 1), next: pos };
}

/** 解码 mappings；容忍跨行空白、负值偏移与局部坏段/坏行隔离。 */
function parseSourceMapMappings(mappings) {
  const lines = [];
  if (typeof mappings !== 'string') return lines;
  const text = mappings.replace(/\s+/g, '');
  const rawLines = text.split(';');
  let srcAcc = 0;
  let origLineAcc = 0;
  let origColAcc = 0;
  let nameAcc = 0;
  for (const rawLine of rawLines) {
    const segments = [];
    let genColAcc = 0;
    if (rawLine) {
      for (const seg of rawLine.split(',')) {
        try {
          let p = 0;
          let d = vlqDecode(seg, p);
          p = d.next;
          const newGenCol = genColAcc + d.value;
          let nSrc = srcAcc;
          let nLine = origLineAcc;
          let nCol = origColAcc;
          let nName = nameAcc;
          let hasSource = false;
          if (p < seg.length) {
            hasSource = true;
            d = vlqDecode(seg, p); p = d.next; nSrc = srcAcc + d.value;
            d = vlqDecode(seg, p); p = d.next; nLine = origLineAcc + d.value;
            d = vlqDecode(seg, p); p = d.next; nCol = origColAcc + d.value;
            if (p < seg.length) { d = vlqDecode(seg, p); p = d.next; nName = nameAcc + d.value; }
          }
          genColAcc = newGenCol;
          srcAcc = nSrc; origLineAcc = nLine; origColAcc = nCol; nameAcc = nName;
          const rec = { col: genColAcc };
          if (hasSource) {
            rec.source = srcAcc;
            rec.origLine = origLineAcc;
            rec.origCol = origColAcc;
            rec.name = nameAcc;
          }
          segments.push(rec);
        } catch {
          // 坏段隔离：跳过该段，不影响同行/其他行
        }
      }
    }
    lines.push(segments);
  }
  return lines;
}

function lookupMappedSegment(lines, gLine0, gCol0) {
  const segs = lines[gLine0];
  if (!segs || segs.length === 0) return null;
  let chosen = null;
  for (const s of segs) {
    if (s.col <= gCol0) chosen = s;
    else break;
  }
  if (!chosen || chosen.source === undefined) return null;
  return chosen;
}

function loadMapJsonFile(abs, visited) {
  if (visited.has(abs)) return null; // 环保护
  visited.add(abs);
  let text;
  try { text = readFileSync(abs, 'utf8'); } catch { return null; }
  try { return JSON.parse(text); } catch { return null; }
}

/** 解析含可选 charset 的内联 base64（或百分号编码）SourceMap data URI。 */
function parseInlineDataMap(raw) {
  const m = /^data:([^,]*),([\s\S]*)$/i.exec(raw);
  if (!m) return null;
  const meta = m[1] || '';
  let payload = m[2];
  try {
    if (/;base64/i.test(meta)) {
      payload = Buffer.from(payload.replace(/\s+/g, ''), 'base64').toString('utf8');
    } else {
      payload = decodeURIComponent(payload);
    }
    return JSON.parse(payload);
  } catch { return null; }
}

/** 选取脚本中最末条 sourceMappingURL 指令（支持 // 与 /* 两种注释形态）。 */
function findLastSourceMapDirective(content) {
  let best = null;
  const lineRe = /\/\/[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\r\n]+)/g;
  let m;
  while ((m = lineRe.exec(content)) !== null) best = { index: m.index, raw: m[1].trim() };
  const blockRe = /\/\*[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([\s\S]*?)\*\//g;
  while ((m = blockRe.exec(content)) !== null) {
    if (!best || m.index > best.index) best = { index: m.index, raw: m[1].trim() };
  }
  return best;
}

function resolveScriptMap(directiveRaw, scriptAbs) {
  const visited = new Set();
  if (directiveRaw.startsWith('data:')) {
    const map = parseInlineDataMap(directiveRaw);
    return map ? { map, baseDir: dirname(scriptAbs), visited } : null;
  }
  const url = directiveRaw.split('#')[0].split('?')[0];
  const mapAbs = resolve(dirname(scriptAbs), url);
  const map = loadMapJsonFile(mapAbs, visited);
  return map ? { map, baseDir: dirname(mapAbs), visited } : null;
}

/** 处理分级索引 sections（每段可为内联 map 或外部 url），把生成坐标映射到源坐标。 */
function mapGeneratedPosition(ctx, gLine0, gCol0) {
  if (!ctx) return null;
  let map = ctx.map;
  let baseDir = ctx.baseDir;
  let localLine = gLine0;
  let localCol = gCol0;
  if (Array.isArray(map.sections) && map.sections.length > 0) {
    let chosen = null;
    for (const sec of map.sections) {
      const off = sec && sec.offset ? sec.offset : { line: 0, column: 0 };
      const ol = Number(off.line) || 0;
      const oc = Number(off.column) || 0;
      if (ol < gLine0 || (ol === gLine0 && oc <= gCol0)) {
        if (!chosen || ol > chosen.ol || (ol === chosen.ol && oc > chosen.oc)) chosen = { sec, ol, oc };
      }
    }
    if (!chosen) chosen = { sec: map.sections[0], ol: 0, oc: 0 };
    localLine = gLine0 - chosen.ol;
    localCol = gLine0 === chosen.ol ? gCol0 - chosen.oc : gCol0;
    const sec = chosen.sec;
    if (isPlainObject(sec.map)) {
      map = sec.map;
    } else if (typeof sec.url === 'string') {
      const subUrl = sec.url.split('#')[0].split('?')[0];
      const subAbs = resolve(baseDir, subUrl);
      const sub = loadMapJsonFile(subAbs, ctx.visited);
      if (!sub) return null;
      map = sub;
      baseDir = dirname(subAbs);
    } else {
      return null;
    }
  }
  const lines = parseSourceMapMappings(map.mappings);
  const seg = lookupMappedSegment(lines, localLine, localCol);
  return seg ? { map, seg } : null;
}

/** sourceRoot 路径拼接归并（词法规范化，兼容 POSIX 与 URL 形态根）。 */
function mergeSourcePath(sourceRoot, source) {
  if (typeof source !== 'string') return null;
  if (!sourceRoot) return source;
  const root = String(sourceRoot).replace(/\\/g, '/');
  const src = source.replace(/\\/g, '/');
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(root)) {
    const m = /^([a-zA-Z][a-zA-Z0-9+.-]*:)(?:\/\/([^/]*))?(.*)$/.exec(root);
    if (m) return m[1] + (m[2] ? `//${m[2]}` : '') + lexicalNormalize((m[3] || '') + '/' + src);
    return src;
  }
  if (src.startsWith('/')) return lexicalNormalize(src);
  return lexicalNormalize(root.replace(/\/+$/, '') + '/' + src);
}

export function auditThermalDist(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'district-ops-manifest.json'), 'utf8'));
  const chunks = isPlainObject(manifest) && isPlainObject(manifest.chunks) ? manifest.chunks : {};

  const allFiles = walkRegularFiles(root);
  const fileSet = new Set(allFiles);
  const referenced = new Set(['district-ops-manifest.json']);
  const broken_refs = [];
  const sri_issues = [];
  const chunkMetas = [];

  // 递归核验每个 chunk 的 file 与 assets（嵌套子目录 / 越界 / 缺失）
  for (const [id, spec] of Object.entries(chunks)) {
    if (!isPlainObject(spec)) continue;
    const refs = [];
    if (typeof spec.file === 'string') refs.push({ raw: spec.file, kind: 'file' });
    if (Array.isArray(spec.assets)) {
      for (const asset of spec.assets) {
        if (typeof asset === 'string') refs.push({ raw: asset, kind: 'asset' });
        else if (isPlainObject(asset)) {
          const p = asset.path || asset.file || asset.src || asset.url;
          if (typeof p === 'string') refs.push({ raw: p, kind: 'asset' });
        }
      }
    }
    let fileRaw = null;
    let fileRel = null;
    let fileAbs = null;
    let fileExists = false;
    for (const ref of refs) {
      const abs = resolve(root, ref.raw);
      const rel = relative(root, abs).split(sep).join('/');
      const inside = abs === root || abs.startsWith(root + sep);
      const exists = inside && fileSet.has(rel);
      if (!exists) {
        broken_refs.push({ chunk: id, path: ref.raw }); // 断链仅记一次，不再触发 SRI
      } else {
        referenced.add(rel);
      }
      if (ref.kind === 'file') {
        fileRaw = ref.raw;
        fileRel = rel;
        fileAbs = abs;
        fileExists = exists;
      }
    }
    chunkMetas.push({ id, spec, fileRaw, fileRel, fileAbs, fileExists });
  }

  // 严格 SRI 校验 + 凭据逆向溯源（每个存在的脚本只读一次）
  const credential_locations = [];
  for (const cm of chunkMetas) {
    if (!cm.fileExists) continue;
    let buf;
    let content;
    try {
      buf = readFileSync(cm.fileAbs);
      content = buf.toString('utf8');
    } catch { continue; }
    verifyIntegrity(cm.id, cm.fileRaw, cm.spec.integrity, buf, sri_issues);

    const secretRe = /HEAT_SEC_[A-Z0-9]{16,}/g;
    const hits = [];
    let hm;
    while ((hm = secretRe.exec(content)) !== null) hits.push({ text: hm[0], index: hm.index });
    if (hits.length === 0) continue;

    const directive = findLastSourceMapDirective(content);
    const mapCtx = directive ? resolveScriptMap(directive.raw, cm.fileAbs) : null;
    for (const hit of hits) {
      const { line, column } = lineColAt(content, hit.index);
      let source = null;
      let source_line = null;
      let source_column = null;
      let confirmed = false;
      const mapped = mapCtx ? mapGeneratedPosition(mapCtx, line - 1, column - 1) : null;
      if (mapped) {
        const { map, seg } = mapped;
        source = mergeSourcePath(Array.isArray(map.sourceRoot) ? map.sourceRoot[0] : map.sourceRoot,
          Array.isArray(map.sources) ? map.sources[seg.source] : null);
        source_line = seg.origLine + 1;
        source_column = seg.origCol + 1;
        const sourcesContent = Array.isArray(map.sourcesContent) ? map.sourcesContent[seg.source] : null;
        if (typeof sourcesContent === 'string') {
          const srcLines = sourcesContent.split(/\r?\n/);
          const lineText = srcLines[seg.origLine] ?? '';
          confirmed = lineText.includes(hit.text); // 对照内嵌源码原位核实
        }
      }
      credential_locations.push({ file: cm.fileRel, line, column, source, source_line, source_column, confirmed });
    }
  }

  // 孤儿资源：递归全量文件，排除清单自身与全部 .map 伴生源映射
  const orphan_assets = allFiles
    .filter((f) => f !== 'district-ops-manifest.json'
      && !/\.map$/i.test(f)
      && !referenced.has(f))
    .sort(cmpStr);

  // 脚本模块依赖环（imports 规范化后枚举全部有向简单环）
  const moduleAdj = new Map();
  for (const cm of chunkMetas) {
    if (!Array.isArray(cm.spec.imports)) continue;
    const fromNode = cm.fileRel || lexicalNormalize(cm.fileRaw || '');
    if (!moduleAdj.has(fromNode)) moduleAdj.set(fromNode, new Set());
    for (const imp of cm.spec.imports) {
      const spec = typeof imp === 'string' ? imp
        : (isPlainObject(imp) ? (imp.path || imp.specifier || imp.file || imp.module) : null);
      if (typeof spec !== 'string') continue;
      const node = normalizeImportRef(fromNode, spec, fileSet, referenced);
      if (!moduleAdj.has(node)) moduleAdj.set(node, new Set());
      moduleAdj.get(fromNode).add(node);
    }
  }
  const module_cycles = enumerateDirectedCycles(moduleAdj);

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}


export function benchmark(cfg, dir) {
  let src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  let stats;
  {
    const c = cleanHeatingPolicies(src);
    stats = {
      policies: (c.config.policies || []).length,
      removed: c.removed,
      duplicate_stations: c.duplicate_stations.length,
      thermal_cycles: c.thermal_cycles.length,
    };
  }
  src = null; // 释放输入树与净化结果大对象，再执行审计以压低峰值常驻内存
  const a = auditThermalDist(dir);
  return {
    ok: true,
    policies: stats.policies,
    removed: stats.removed,
    duplicate_stations: stats.duplicate_stations,
    thermal_cycles: stats.thermal_cycles,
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
  if (cmd === 'clean') return cleanHeatingPolicies(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditThermalDist(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node heatguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
