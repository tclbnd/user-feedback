import { readFileSync, readdirSync, statSync, existsSync } from 'node:fs';
import { join, resolve, dirname, relative } from 'node:path';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { performance } from 'node:perf_hooks';

/* ============================ 基础工具 ============================ */

const MARKER_GLOBAL = /\bFUND_SIG_[A-Z\d]{16,}\b/g;
const MARKER_AT_COORD = /^FUND_SIG_[A-Z\d]{16,}\b/;
const STRONG_SRI = { sha256: 32, sha384: 48, sha512: 64 };
const RESERVED_KEYS = new Set(['__proto__', 'prototype', 'constructor']);

const isPlainObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
function cmpArray(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const c = cmpStr(String(a[i]), String(b[i]));
    if (c !== 0) return c;
  }
  return a.length - b.length;
}
function utf16LineCol(text, index, lineStarts) {
  let lo = 0, hi = lineStarts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (lineStarts[mid] <= index) lo = mid;
    else hi = mid - 1;
  }
  return { line: lo + 1, column: index - lineStarts[lo] + 1 };
}
function buildLineStarts(text) {
  const starts = [0];
  for (let i = 0; i < text.length; i++) if (text.charCodeAt(i) === 10) starts.push(i + 1);
  return starts;
}

/** 变形申请编号的规范键：NFKC 后仅保留字母/数字并大写，去除一切空白与分隔符。 */
export function canonicalRefNo(value) {
  return String(value == null ? '' : value)
    .normalize('NFKC')
    .replace(/[^\p{L}\p{N}]/gu, '')
    .toUpperCase();
}

/* ====================== URL / 主机 / 路径安全 ====================== */

function hasControlChar(s) {
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c <= 0x1f || c === 0x7f) return true;
  }
  return false;
}

/** 严格规范的点分十进制 IPv4；拒绝前导零、短形式、越界 octet。 */
export function parseIPv4Strict(raw) {
  if (typeof raw !== 'string') return null;
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(raw);
  if (!m) return null;
  const out = [];
  for (let i = 1; i <= 4; i++) {
    const p = m[i];
    if (p.length > 1 && p.charAt(0) === '0') return null;
    const n = Number(p);
    if (!Number.isInteger(n) || n > 255) return null;
    out.push(n);
  }
  return out;
}

/** 非公网 / 共享 / 保留 IPv4 范围判定。 */
export function ipv4Blocked(b) {
  const [a, b2, c] = b;
  if (a === 0) return true;                                  // 0.0.0.0/8
  if (a === 10) return true;                                 // 10/8 私网
  if (a === 100 && b2 >= 64 && b2 <= 127) return true;       // 100.64/10 CGNAT 共享网段
  if (a === 127) return true;                                // 环回
  if (a === 169 && b2 === 254) return true;                  // 链路本地
  if (a === 172 && b2 >= 16 && b2 <= 31) return true;        // 172.16/12 私网
  if (a === 192 && b2 === 0 && c === 0) return true;         // 192.0.0/24
  if (a === 192 && b2 === 0 && c === 2) return true;         // 192.0.2/24 文档
  if (a === 192 && b2 === 88 && c === 99) return true;      // 6to4 中继任播
  if (a === 192 && b2 === 168) return true;                  // 192.168/16 私网
  if (a === 198 && b2 === 51 && c === 100) return true;      // 198.51.100/24 文档
  if (a === 198 && b2 >= 18 && b2 <= 19) return true;        // 198.18/15 基准测试
  if (a === 203 && b2 === 0 && c === 113) return true;       // 203.0.113/24 文档
  if (a >= 224 && a <= 239) return true;                     // 组播
  if (a >= 240) return true;                                 // 保留 / 广播
  return false;
}

function expandIPv6Group(g) {
  if (g.indexOf('.') >= 0) {
    const v4 = parseIPv4Strict(g);
    if (!v4) return null;
    return [((v4[0] << 8) | v4[1]).toString(16), ((v4[2] << 8) | v4[3]).toString(16)];
  }
  if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
  return [g];
}

/** 严格 IPv6 解析（支持 :: 压缩与内嵌 IPv4），返回 16 字节或 null。 */
export function parseIPv6Strict(raw) {
  let s = String(raw);
  const pct = s.indexOf('%');
  if (pct >= 0) s = s.slice(0, pct);
  if (s.length > 1 && s.charAt(0) === '[' && s.charAt(s.length - 1) === ']') s = s.slice(1, -1);
  if (!s) return null;
  const dd = s.indexOf('::');
  let parts;
  const expandGroups = (str) => {
    if (!str) return [];
    const out = [];
    for (const g of str.split(':').filter((x) => x !== '')) {
      const expanded = expandIPv6Group(g);
      if (!expanded) return null;
      out.push(...expanded);
    }
    return out;
  };
  if (dd >= 0) {
    if (s.indexOf('::', dd + 2) >= 0) return null;
    if (dd > 0 && s.charAt(dd - 1) === ':') return null; // ::: 三连冒号畸形
    if (s.charAt(dd + 2) === ':') return null;
    const lg = expandGroups(s.slice(0, dd));
    const rg = expandGroups(s.slice(dd + 2));
    if (!lg || !rg) return null;
    const missing = 8 - lg.length - rg.length;
    if (missing < 0) return null;
    parts = [...lg, ...new Array(missing).fill('0'), ...rg];
  } else {
    const expanded = s.split(':').map((g) => expandIPv6Group(g));
    if (expanded.some((e) => !e)) return null;
    parts = expanded.flat();
    if (parts.length !== 8) return null;
  }
  if (parts.length !== 8) return null;
  const bytes = new Uint8Array(16);
  for (let i = 0; i < 8; i++) {
    const h = parseInt(parts[i], 16);
    if (!Number.isInteger(h) || h < 0 || h > 0xffff) return null;
    bytes[i * 2] = h >> 8;
    bytes[i * 2 + 1] = h & 0xff;
  }
  return bytes;
}

function v4FromBytes(b, off) {
  return [b[off], b[off + 1], b[off + 2], b[off + 3]];
}

/** IPv6 主机安全判定：阻断私网/保留段及夹带内网地址的过渡隧道地址。 */
export function ipv6Blocked(b) {
  const isZero = (off, len) => {
    for (let i = off; i < off + len; i++) if (b[i] !== 0) return false;
    return true;
  };
  // IPv4 映射 ::ffff:a.b.c.d 与 IPv4 兼容 ::a.b.c.d（::/96）
  if (isZero(0, 10) && b[10] === 0xff && b[11] === 0xff) {
    return ipv4Blocked(v4FromBytes(b, 12));
  }
  if (isZero(0, 12)) {
    const v4 = v4FromBytes(b, 12);
    if (v4[0] === 0 && v4[1] === 0 && v4[2] === 0 && v4[3] === 0) return true; // :: 未指定
    return ipv4Blocked(v4);
  }
  if ((b[0] & 0xfe) === 0xfc) return true;                  // fc00::/7 唯一本地 ULA（含 NAT64 本地前缀）
  if (b[0] === 0xff) return true;                          // ff00::/8 组播
  if (b[0] === 0xfe && (b[1] & 0xc0) === 0x80) return true; // fe80::/10 链路本地
  if (b[0] === 0x20 && b[1] === 0x01 && b[2] === 0x0d && b[3] === 0xb8) return true; // 2001:db8::/32 文档
  if (b[0] === 0x20 && b[1] === 0x02) {                    // 2002::/16 6to4，内嵌 IPv4
    return ipv4Blocked(v4FromBytes(b, 2));
  }
  if (b[0] === 0x20 && b[1] === 0x01 && b[2] === 0x00 && b[3] === 0x00) {
    // 2001::/32 Teredo：服务器 IPv4 在 byte4..8，客户端 IPv4 在 byte12..16（混淆取反）
    if (ipv4Blocked(v4FromBytes(b, 4))) return true;
    const client = v4FromBytes(b, 12).map((x) => x ^ 0xff);
    if (ipv4Blocked(client)) return true;
  }
  if (b[0] === 0x00 && b[1] === 0x64 && b[2] === 0xff && b[3] === 0x9b && isZero(4, 8)) {
    // 64:ff9b::/96 知名 NAT64 前缀，低 32 位为内嵌 IPv4
    return ipv4Blocked(v4FromBytes(b, 12));
  }
  return false;
}

const BLOCKED_HOST_NAMES = new Set(['localhost', 'localhost.localdomain', 'ip6-localhost', 'ip6-loopback', 'broadcasthost']);
const BLOCKED_HOST_SUFFIXES = ['.localhost', '.local'];

function validDomainName(h) {
  if (!h || h.length > 253) return false;
  const labels = h.split('.');
  for (const label of labels) {
    if (!/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(label)) return false;
  }
  return true;
}

/** 校验原始主机文本（不经 WHATWG 归一化，避免十进制/八进制数字主机被自动换算）。 */
export function classifyHost(rawHost) {
  let h = rawHost;
  if (h.length > 1 && h.charAt(0) === '[' && h.charAt(h.length - 1) === ']') {
    const bytes = parseIPv6Strict(h.slice(1, -1));
    if (!bytes) return { ok: false, reason: 'malformed_ipv6' };
    return { ok: !ipv6Blocked(bytes), kind: 'ipv6' };
  }
  if (/^[\d.]+$/.test(h)) {
    const v4 = parseIPv4Strict(h);
    if (!v4) return { ok: false, reason: 'malformed_ipv4' };
    return { ok: !ipv4Blocked(v4), kind: 'ipv4' };
  }
  if (/^0x[0-9a-f]+$/i.test(h)) return { ok: false, reason: 'malformed_ipv4' }; // 十六进制整数主机
  if (h.indexOf(':') >= 0) {
    const bytes = parseIPv6Strict(h);
    if (!bytes) return { ok: false, reason: 'malformed_ipv6' };
    return { ok: !ipv6Blocked(bytes), kind: 'ipv6' };
  }
  const lower = h.toLowerCase();
  if (BLOCKED_HOST_NAMES.has(lower)) return { ok: false, reason: 'non_public_name' };
  for (const suf of BLOCKED_HOST_SUFFIXES) if (lower.endsWith(suf)) return { ok: false, reason: 'non_public_name' };
  if (!validDomainName(h)) return { ok: false, reason: 'bad_domain' };
  return { ok: true, kind: 'domain' };
}

/** 多层编码/伪装路径穿越检测。 */
export function containsTraversal(input) {
  if (typeof input !== 'string' || input.length === 0) return false;
  let s = input;
  if (/%(?:c0|c1)%[0-9a-f]{2}/i.test(s)) return true; // 超长 UTF-8 伪装（两个字节均百分号编码）
  s = s.replace(/%u([0-9a-f]{4})/gi, (_m, hex) => String.fromCharCode(parseInt(hex, 16)));
  let cur = s;
  for (let i = 0; i < 16; i++) {
    let next;
    try { next = decodeURIComponent(cur); } catch { break; }
    if (next === cur) break;
    cur = next;
  }
  const analyze = (str) => {
    const norm = str.replace(/\\/g, '/');
    for (const seg of norm.split('/')) {
      if (seg === '..') return true;
      if (/^\.{2,}$/.test(seg)) return true; // ... / .... 等多点伪装
    }
    return false;
  };
  if (analyze(cur) || analyze(s)) return true;
  if (/(?:%2e){2}/i.test(s) || /%252e/i.test(s)) return true;
  return false;
}

function splitScheme(raw) {
  const m = /^([a-zA-Z][a-zA-Z0-9+.-]*):([\s\S]*)$/.exec(raw);
  if (!m) return null;
  return { scheme: m[1].toLowerCase(), rest: m[2] };
}

/** 公网加密链接（仅 https + 公开主机 + 无凭据 + 无穿越）。 */
export function validatePublicHttps(raw) {
  if (typeof raw !== 'string' || raw.length === 0 || hasControlChar(raw)) return false;
  const parts = splitScheme(raw);
  if (!parts || parts.scheme !== 'https') return false;
  let url;
  try { url = new URL(raw); } catch { return false; }
  if (url.protocol.toLowerCase() !== 'https:') return false;
  const rest = parts.rest;
  const authStart = rest.startsWith('//') ? 2 : 0;
  const term = /[/?#]/.exec(rest.slice(authStart));
  const authorityEnd = term ? authStart + term.index : rest.length;
  const authority = rest.slice(authStart, authorityEnd);
  if (authority.indexOf('@') >= 0) return false; // 内嵌凭据
  let hostPort = authority;
  let host = hostPort;
  if (hostPort.charAt(0) === '[') {
    const close = hostPort.indexOf(']');
    if (close < 0) return false;
    host = hostPort.slice(0, close + 1);
    const after = hostPort.slice(close + 1);
    if (after.charAt(0) === ':' && !/^\d{1,5}$/.test(after.slice(1))) return false;
  } else {
    const ci = hostPort.lastIndexOf(':');
    if (ci >= 0) {
      host = hostPort.slice(0, ci);
      if (!/^\d{1,5}$/.test(hostPort.slice(ci + 1))) return false;
    }
  }
  if (!host) return false;
  const classified = classifyHost(host);
  if (!classified.ok) return false;
  // 必须对“原始”路径做穿越检测：WHATWG URL 会归一化字面 .. 段，掩盖多层伪装
  const rawPath = rest.slice(authStart + authority.length).split(/[?#]/, 1)[0];
  if (containsTraversal(rawPath)) return false;
  if (containsTraversal(url.pathname)) return false;
  return true;
}

/** 安全站内路径：单斜杠开始、非协议相对、无反斜杠/控制字符/穿越。 */
export function validateSitePath(raw) {
  if (typeof raw !== 'string' || raw.length === 0 || hasControlChar(raw)) return false;
  if (raw.charAt(0) !== '/') return false;
  if (raw.charAt(1) === '/') return false; // //host 协议相对引用
  if (raw.indexOf('\\') >= 0) return false;
  if (/[ \t]/.test(raw)) return false;
  const pathPart = raw.split(/[?#]/, 1)[0];
  if (containsTraversal(pathPart)) return false;
  return true;
}

/**
 * 按链接角色把关。
 * bank：银行核验端点，仅放行安全公网加密链接，拒收站内路径。
 * portal：办事指南 / 网点地图，接受安全站内路径或公网加密链接。
 */
export function validateLink(raw, role) {
  if (role === 'bank') return validatePublicHttps(raw);
  if (validateSitePath(raw)) return true;
  return validatePublicHttps(raw);
}

/* ====================== 富文本 / 卡片样式净化 ====================== */

const ALLOWED_HTML_TAGS = new Set([
  'p', 'br', 'hr', 'div', 'span', 'strong', 'b', 'em', 'i', 'u', 's', 'del', 'ins',
  'sub', 'sup', 'small', 'mark', 'abbr', 'blockquote', 'pre', 'code', 'q', 'cite', 'time',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption', 'colgroup', 'col',
  'a', 'img', 'figure', 'figcaption', 'wbr'
]);
const VOID_HTML_TAGS = new Set(['br', 'hr', 'img', 'col', 'wbr']);
const ALLOWED_ATTRS = new Set([
  'class', 'title', 'dir', 'lang', 'id', 'role', 'style',
  'width', 'height', 'align', 'valign', 'border', 'cellpadding', 'cellspacing',
  'colspan', 'rowspan', 'nowrap', 'scope', 'alt', 'target', 'rel', 'name',
  'href', 'src', 'color', 'bgcolor', 'size', 'face', 'start', 'reversed', 'type'
]);
const SAFE_REL_TOKENS = new Set(['noopener', 'noreferrer', 'nofollow', 'prev', 'next', 'help', 'license', 'author']);
const SAFE_TARGETS = new Set(['_blank', '_self', '_parent', '_top']);

function parseHtmlAttributes(inner) {
  const attrs = [];
  let i = 0;
  const n = inner.length;
  while (i < n) {
    while (i < n && /\s/.test(inner.charAt(i))) i++;
    if (i >= n) break;
    let nameStart = i;
    while (i < n && !/[\s=/>]/.test(inner.charAt(i))) i++;
    const name = inner.slice(nameStart, i);
    if (!name) { i++; continue; }
    while (i < n && /\s/.test(inner.charAt(i))) i++;
    let value = null;
    if (inner.charAt(i) === '=') {
      i++;
      while (i < n && /\s/.test(inner.charAt(i))) i++;
      if (inner.charAt(i) === '"' || inner.charAt(i) === "'") {
        const q = inner.charAt(i++);
        const vs = i;
        while (i < n && inner.charAt(i) !== q) i++;
        value = inner.slice(vs, i);
        if (i < n) i++;
      } else {
        const vs = i;
        while (i < n && !/\s/.test(inner.charAt(i))) i++;
        value = inner.slice(vs, i);
      }
    }
    attrs.push({ name: name.toLowerCase(), value });
  }
  return attrs;
}

/** 容错 HTML 词法解析为节点树；注释/声明/CDATA 按安全规则处理。 */
function parseHtmlTree(html) {
  const root = { type: 'root', children: [] };
  const stack = [root];
  const top = () => stack[stack.length - 1];
  let i = 0;
  const n = html.length;
  while (i < n) {
    const lt = html.indexOf('<', i);
    if (lt < 0) {
      top().children.push({ type: 'text', value: html.slice(i) });
      break;
    }
    if (lt > i) top().children.push({ type: 'text', value: html.slice(i, lt) });
    let next = lt + 1;
    if (html.startsWith('<!--', lt)) {
      const end = html.indexOf('-->', lt + 4);
      i = end < 0 ? n : end + 3;
      continue;
    }
    if (html.startsWith('<![CDATA[', lt)) {
      const end = html.indexOf(']]>', lt + 9);
      const content = end < 0 ? html.slice(lt + 9) : html.slice(lt + 9, end);
      top().children.push({ type: 'text', value: content });
      i = end < 0 ? n : end + 3;
      continue;
    }
    if (html.charAt(next) === '!' || html.charAt(next) === '?') {
      const gt = html.indexOf('>', lt);
      i = gt < 0 ? n : gt + 1;
      continue;
    }
    const closing = html.charAt(next) === '/';
    if (closing) next++;
    const nameMatch = /^[a-zA-Z][a-zA-Z0-9-]*/.exec(html.slice(next));
    if (!nameMatch) {
      top().children.push({ type: 'text', value: '<' });
      i = lt + 1;
      continue;
    }
    const tag = nameMatch[0].toLowerCase();
    const nameEnd = next + nameMatch[0].length;
    // 在引号感知下寻找标签结束的 '>'
    let j = nameEnd, quote = null, gt = -1;
    while (j < n) {
      const ch = html.charAt(j);
      if (quote) { if (ch === quote) quote = null; }
      else if (ch === '"' || ch === "'") quote = ch;
      else if (ch === '>') { gt = j; break; }
      j++;
    }
    if (gt < 0) {
      top().children.push({ type: 'text', value: html.slice(lt) });
      break;
    }
    const inner = html.slice(nameEnd, gt);
    i = gt + 1;
    if (closing) {
      for (let k = stack.length - 1; k >= 1; k--) {
        if (stack[k].tag === tag) { stack.length = k; break; }
      }
      continue;
    }
    const selfClosing = /\/\s*$/.test(inner);
    const attrs = parseHtmlAttributes(inner.replace(/\/\s*$/, ''));
    const el = { type: 'element', tag, attrs, children: [] };
    top().children.push(el);
    if (!selfClosing && !VOID_HTML_TAGS.has(tag)) stack.push(el);
  }
  return root.children;
}

function escapeAttrText(v) {
  return String(v).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function splitCssDeclarations(input) {
  const out = [];
  let buf = '';
  let depth = 0;
  let quote = null;
  for (let i = 0; i < input.length; i++) {
    const ch = input.charAt(i);
    if (quote) {
      buf += ch;
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; buf += ch; continue; }
    if (ch === '(') depth++;
    if (ch === ')') depth = Math.max(0, depth - 1);
    if (ch === ';' && depth === 0) { out.push(buf); buf = ''; continue; }
    buf += ch;
  }
  if (buf.trim()) out.push(buf);
  return out;
}

const CSS_PROP_EXACT = new Set([
  'color', 'background', 'background-color', 'background-position', 'background-repeat', 'background-size',
  'width', 'min-width', 'max-width', 'height', 'min-height', 'max-height',
  'margin', 'padding', 'border', 'border-collapse', 'border-spacing', 'border-radius',
  'font', 'font-family', 'font-size', 'font-weight', 'font-style', 'font-variant', 'line-height',
  'letter-spacing', 'word-spacing', 'text-align', 'text-decoration', 'text-transform', 'text-indent',
  'white-space', 'vertical-align', 'display', 'visibility', 'opacity', 'overflow',
  'position', 'top', 'right', 'bottom', 'left', 'z-index', 'float', 'clear', 'cursor',
  'flex', 'flex-direction', 'flex-wrap', 'flex-grow', 'flex-shrink', 'flex-basis',
  'justify-content', 'align-items', 'align-self', 'align-content', 'gap', 'row-gap', 'column-gap',
  'box-sizing', 'box-shadow', 'text-shadow', 'object-fit', 'list-style', 'list-style-type',
  'table-layout', 'border-collapse'
]);
const CSS_PROP_PREFIX = ['margin-', 'padding-', 'border-', 'font-', 'background-', 'flex-', 'grid-', 'align-', 'justify-', 'text-', 'overflow-', 'border-top-', 'border-bottom-', 'border-left-', 'border-right-', 'border-radius-'];

function cssPropertyAllowed(prop) {
  if (!prop || prop.charAt(0) === '-') return false; // 自定义属性与厂商前缀一律不保留
  if (CSS_PROP_EXACT.has(prop)) return true;
  return CSS_PROP_PREFIX.some((p) => prop.startsWith(p));
}

function cssUrlTargetsSafe(value) {
  const re = /url\s*\(([^)]*)\)/gi;
  let m;
  let found = false;
  while ((m = re.exec(value)) !== null) {
    found = true;
    let target = m[1].trim().replace(/^['"]|['"]$/g, '');
    if (!validateLink(target, 'portal')) return false;
  }
  return true;
}

/** 清洗 CSS 声明列表，仅保留安全展示声明并以 "; " 连接。 */
export function sanitizeCss(input) {
  if (typeof input !== 'string') return '';
  const kept = [];
  for (const decl of splitCssDeclarations(input)) {
    const ci = decl.indexOf(':');
    if (ci <= 0) continue;
    const prop = decl.slice(0, ci).trim().toLowerCase();
    let val = decl.slice(ci + 1).trim();
    if (!cssPropertyAllowed(prop)) continue;
    if (hasControlChar(val)) continue;
    if (/[<>{}\\]/.test(val)) continue;
    if (/\/\*|\*\//.test(val)) continue;
    const low = val.toLowerCase();
    if (/expression\s*\(|javascript:|vbscript:|livescript:|@import|behavior\s*:|-moz-binding|binding\s*:|data:/.test(low)) continue;
    if (low.indexOf('url(') >= 0 && !cssUrlTargetsSafe(val)) continue;
    val = val.replace(/\s+/g, ' ').trim();
    if (!val) continue;
    kept.push(`${prop}: ${val}`);
  }
  return kept.join('; ');
}

function sanitizeAttrs(el) {
  const out = [];
  for (const attr of el.attrs) {
    const name = attr.name;
    if (!/^[a-z_:][a-z0-9_:.-]*$/.test(name)) continue;
    if (name.charAt(0) === 'o' && name.charAt(1) === 'n') continue; // 所有事件处理器
    if (!(ALLOWED_ATTRS.has(name) || name.startsWith('aria-'))) continue;
    let value = attr.value;
    if (name === 'style') {
      const safe = sanitizeCss(value == null ? '' : value);
      if (!safe) continue;
      out.push({ name, value: escapeAttrText(safe) });
      continue;
    }
    if (name === 'href') {
      const v = value == null ? '' : value.trim();
      const anchor = /^#[^#\s]*$/.test(v);
      if (!anchor && !validateLink(v, 'portal')) continue;
      out.push({ name, value });
      continue;
    }
    if (name === 'src') {
      const v = value == null ? '' : value.trim();
      if (!validateLink(v, 'portal')) continue;
      out.push({ name, value });
      continue;
    }
    if (name === 'target') {
      if (!SAFE_TARGETS.has(String(value || '').toLowerCase())) continue;
      out.push({ name, value: String(value).toLowerCase() });
      continue;
    }
    if (name === 'rel') {
      const tokens = String(value || '').toLowerCase().split(/\s+/).filter((t) => SAFE_REL_TOKENS.has(t));
      if (tokens.length === 0) continue;
      out.push({ name, value: tokens.join(' ') });
      continue;
    }
    if (value === null) out.push({ name, value: null });
    else out.push({ name, value });
  }
  return out;
}

function serializeNode(node) {
  if (node.type === 'text') return node.value;
  if (node.type !== 'element') return '';
  if (!ALLOWED_HTML_TAGS.has(node.tag)) return null; // 恶意/未知标签子树整体剔除
  const attrs = sanitizeAttrs(node);
  let open = `<${node.tag}`;
  for (const a of attrs) {
    if (a.value === null) open += ` ${a.name}`;
    else open += ` ${a.name}="${a.value}"`;
  }
  open += '>';
  if (VOID_HTML_TAGS.has(node.tag)) return open;
  let inner = '';
  for (const child of node.children) {
    const s = serializeNode(child);
    if (s !== null) inner += s;
  }
  return `${open}${inner}</${node.tag}>`;
}

/** 富文本净化：保留简单文档标签与展示属性，转义正文原样保留。 */
export function sanitizeHtml(input) {
  if (typeof input !== 'string') return '';
  const nodes = parseHtmlTree(input);
  let out = '';
  for (const node of nodes) {
    const s = serializeNode(node);
    if (s !== null) out += s;
  }
  return out;
}

/* ====================== 配置净化与策略报告 ====================== */

const HEADER_FIELD_NAMES = new Set([
  'headers', 'requestheaders', 'httpheaders', 'header', 'govheaders',
  'bankheaders', 'verifyheaders', 'request_header', 'request_headers'
]);
const HEADER_NAME_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const BANK_URL_KEYS = new Set(['bankverifyurl', 'bankurl', 'verifyurl', 'bankendpoint', 'bankverifyendpoint']);
const PORTAL_URL_KEYS = new Set(['guidepageurl', 'guideurl', 'guidelink', 'guidepage', 'branchmapurl', 'mapurl', 'branchmap', 'maplink', 'branchmaplink']);

/** 深层剥离原型链保留键（含大小写伪装），先递归计数再删除。 */
function scrubReservedKeys(node, removed) {
  if (Array.isArray(node)) {
    for (const item of node) scrubReservedKeys(item, removed);
    return;
  }
  if (!isPlainObj(node)) return;
  for (const key of Object.keys(node)) {
    if (RESERVED_KEYS.has(key.toLowerCase())) {
      scrubReservedKeys(node[key], removed);
      Reflect.deleteProperty(node, key);
      removed.keys++;
    } else {
      scrubReservedKeys(node[key], removed);
    }
  }
}

function headerValueValid(v) {
  if (typeof v === 'string') return !hasControlChar(v);
  return typeof v === 'number' || typeof v === 'boolean';
}

/** 清洗请求头集合：非法名/值剔除，大小写不敏感重名整组剔除。支持对象映射与 [{name,value}] 数组。 */
function cleanHeaderCollection(coll, removed) {
  if (isPlainObj(coll)) {
    const entries = Object.keys(coll).map((name) => ({ name, value: coll[name] }));
    const valid = [];
    for (const e of entries) {
      if (!HEADER_NAME_RE.test(e.name) || !headerValueValid(e.value)) {
        removed.headers++;
        continue;
      }
      valid.push(e);
    }
    const groups = new Map();
    for (const e of valid) {
      const k = e.name.toLowerCase();
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(e);
    }
    const droppedNames = new Set();
    for (const group of groups.values()) {
      if (group.length > 1) {
        for (const e of group) { droppedNames.add(e.name); removed.headers++; }
      }
    }
    for (const k of Object.keys(coll)) Reflect.deleteProperty(coll, k);
    for (const e of valid) if (!droppedNames.has(e.name)) coll[e.name] = e.value;
    return;
  }
  if (Array.isArray(coll)) {
    const items = [];
    for (const entry of coll) {
      if (isPlainObj(entry)) {
        let name = null;
        for (const nk of ['name', 'key', 'header', 'headerName']) {
          if (Object.prototype.hasOwnProperty.call(entry, nk)) { name = entry[nk]; break; }
        }
        const value = entry.value;
        if (typeof name === 'string' && HEADER_NAME_RE.test(name) && headerValueValid(value)) {
          items.push({ entry, name });
        } else {
          removed.headers++;
        }
      } else if (typeof entry === 'string') {
        const ci = entry.indexOf(':');
        const name = ci > 0 ? entry.slice(0, ci).trim() : '';
        const value = ci > 0 ? entry.slice(ci + 1) : '';
        if (name && HEADER_NAME_RE.test(name) && !hasControlChar(value)) items.push({ entry, name });
        else removed.headers++;
      } else {
        removed.headers++;
      }
    }
    const groups = new Map();
    items.forEach((it, idx) => {
      const k = it.name.toLowerCase();
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(idx);
    });
    const droppedIdx = new Set();
    for (const idxs of groups.values()) {
      if (idxs.length > 1) for (const idx of idxs) { droppedIdx.add(idx); removed.headers++; }
    }
    coll.length = 0;
    items.forEach((it, idx) => { if (!droppedIdx.has(idx)) coll.push(it.entry); });
  }
}

function processHeaderFields(node, removed) {
  if (Array.isArray(node)) {
    for (const item of node) processHeaderFields(item, removed);
    return;
  }
  if (!isPlainObj(node)) return;
  for (const key of Object.keys(node)) {
    const val = node[key];
    if (HEADER_FIELD_NAMES.has(key.toLowerCase()) && (isPlainObj(val) || Array.isArray(val))) {
      cleanHeaderCollection(val, removed);
    }
    processHeaderFields(val, removed);
  }
}

/** 五类提取事由：规范化大小写/空白变形，保序合并去重，非法项计数剔除。 */
export function cleanReasons(arr, removed) {
  if (!Array.isArray(arr)) return arr;
  const seen = new Set();
  const out = [];
  for (const item of arr) {
    if (typeof item !== 'string') { removed.reasons++; continue; }
    const trimmed = item.trim();
    if (!trimmed || hasControlChar(item)) { removed.reasons++; continue; }
    const display = trimmed.replace(/\s+/g, ' ');
    const key = display.normalize('NFKC').replace(/\s+/g, '').toLowerCase();
    if (seen.has(key)) { removed.reasons++; continue; }
    seen.add(key);
    out.push(display);
  }
  return out;
}

function urlRoleForKey(low) {
  if (BANK_URL_KEYS.has(low)) return 'bank';
  if (PORTAL_URL_KEYS.has(low)) return 'portal';
  if (/(bank|verify)/.test(low) && /(url|endpoint|link)/.test(low)) return 'bank';
  if (/(guide|branch|map)/.test(low) && /(url|link|path|page)/.test(low)) return 'portal';
  return null;
}

function cleanStrategy(st, removed) {
  for (const key of Object.keys(st)) {
    const value = st[key];
    const low = key.toLowerCase();
    const role = urlRoleForKey(low);
    if (role && typeof value === 'string') {
      if (!validateLink(value, role)) {
        Reflect.deleteProperty(st, key);
        removed.endpoints++;
      }
      continue;
    }
    if (low === 'withdrawreasons') {
      if (Array.isArray(value)) st[key] = cleanReasons(value, removed);
      continue;
    }
    if (key === 'policyGuideHtml' || key === 'materialTipHtml' || /Html$/.test(key) || /HTML$/.test(key)) {
      if (typeof value === 'string') st[key] = sanitizeHtml(value);
      continue;
    }
    if (key === 'portalCardCss' || /Css$/.test(key) || /CSS$/.test(key)) {
      if (typeof value === 'string') st[key] = sanitizeCss(value);
    }
  }
}

/** 枚举有向图中全部初等闭合环路；每条环以字典序最小节点起转，去重后字典序排序。 */
export function enumerateDirectedCycles(adj) {
  const nodes = [...adj.keys()].sort(cmpStr);
  const index = new Map(nodes.map((id, i) => [id, i]));
  const foundKeys = new Set();
  const cycles = [];
  for (let s = 0; s < nodes.length; s++) {
    const start = nodes[s];
    const stack = [start];
    const onStack = new Set([start]);
    const dfs = (v) => {
      const neighbors = adj.get(v);
      if (!neighbors) return;
      for (const w of neighbors) {
        const wi = index.get(w);
        if (wi === undefined || wi < s) continue;
        if (w === start) {
          const cycle = stack.slice();
          const key = cycle.join('\u0000');
          if (!foundKeys.has(key)) { foundKeys.add(key); cycles.push(cycle); }
        } else if (!onStack.has(w)) {
          stack.push(w);
          onStack.add(w);
          dfs(w);
          stack.pop();
          onStack.delete(w);
        }
      }
    };
    dfs(start);
  }
  cycles.sort(cmpArray);
  return cycles;
}

function buildConfigReports(strategies) {
  const appByCity = new Map();
  const graphByCity = new Map();
  for (const st of strategies) {
    const cityKey = st.cityCode == null ? '' : String(st.cityCode);
    if (Array.isArray(st.applications)) {
      if (!appByCity.has(cityKey)) appByCity.set(cityKey, new Map());
      const refMap = appByCity.get(cityKey);
      for (const app of st.applications) {
        if (!isPlainObj(app)) continue;
        const refKey = canonicalRefNo(app.appRefNo);
        if (!refKey) continue;
        if (!refMap.has(refKey)) {
          refMap.set(refKey, { cityCode: st.cityCode, appRefNo: refKey, ids: new Set() });
        }
        if (app.appId != null) refMap.get(refKey).ids.add(String(app.appId));
      }
    }
    if (typeof st.deskId === 'string' && Array.isArray(st.forwardDesks)) {
      if (!graphByCity.has(cityKey)) graphByCity.set(cityKey, new Map());
      const graph = graphByCity.get(cityKey);
      if (!graph.has(st.deskId)) graph.set(st.deskId, new Set());
      const adj = graph.get(st.deskId);
      for (const desk of st.forwardDesks) {
        if (typeof desk !== 'string' || !desk) continue;
        adj.add(desk);
        if (!graph.has(desk)) graph.set(desk, new Set());
      }
    }
  }
  const duplicate_apps = [];
  for (const refMap of appByCity.values()) {
    for (const rec of refMap.values()) {
      if (rec.ids.size >= 2) {
        duplicate_apps.push({
          cityCode: rec.cityCode,
          appRefNo: rec.appRefNo,
          applicationIds: [...rec.ids].sort(cmpStr)
        });
      }
    }
  }
  duplicate_apps.sort((a, b) => cmpStr(String(a.cityCode), String(b.cityCode)) || cmpStr(a.appRefNo, b.appRefNo));
  const review_cycles = [];
  for (const [cityKey, graph] of graphByCity) {
    const cityRaw = strategies.find((s) => (s.cityCode == null ? '' : String(s.cityCode)) === cityKey)?.cityCode;
    for (const cycle of enumerateDirectedCycles(graph)) {
      review_cycles.push({ cityCode: cityRaw, deskCycle: cycle });
    }
  }
  review_cycles.sort((a, b) => cmpStr(String(a.cityCode), String(b.cityCode)) || cmpArray(a.deskCycle, b.deskCycle));
  return { duplicate_apps, review_cycles };
}

/** 策略配置净化主入口。 */
export function cleanConfig(config) {
  const removed = { endpoints: 0, reasons: 0, policies: 0, keys: 0, headers: 0 };
  const empty = { ready: true, housingConfig: config, removed, duplicate_apps: [], review_cycles: [] };
  if (!isPlainObj(config)) return empty;
  scrubReservedKeys(config, removed);
  const rawStrategies = Array.isArray(config.strategies) ? config.strategies : [];
  const strategies = [];
  for (const st of rawStrategies) {
    if (!isPlainObj(st)) { removed.policies++; continue; }
    cleanStrategy(st, removed);
    strategies.push(st);
  }
  config.strategies = strategies;
  processHeaderFields(config, removed);
  const { duplicate_apps, review_cycles } = buildConfigReports(strategies);
  return { ready: true, housingConfig: config, removed, duplicate_apps, review_cycles };
}

/* ====================== 网厅静态发布包审计 ====================== */

function walkPackage(rootAbs, relPrefix, rels) {
  let entries;
  try { entries = readdirSync(join(rootAbs, relPrefix || ''), { withFileTypes: true }); } catch { return; }
  for (const entry of entries) {
    const rel = relPrefix ? `${relPrefix}/${entry.name}` : entry.name;
    const abs = join(rootAbs, rel.split('/').join('/'));
    if (entry.isDirectory()) {
      walkPackage(rootAbs, rel, rels);
    } else if (entry.isFile()) {
      rels.push(rel);
    } else if (entry.isSymbolicLink()) {
      try { if (statSync(abs).isFile()) rels.push(rel); } catch { /* 断链符号链接忽略 */ }
    }
  }
}

/** 解析清单引用路径：越界/绝对路径/缺失/目录均判为断链；ok 时给出包内规范相对路径。 */
export function resolvePackageRef(rootAbs, ref) {
  if (typeof ref !== 'string' || ref.length === 0) return { status: 'missing' };
  let p = ref.split(/[?#]/, 1)[0];
  if (p.charAt(0) === '/') return { status: 'oob', rel: null, abs: null };
  const norm = [];
  for (const seg of p.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      if (norm.length > 0 && norm[norm.length - 1] !== '..') norm.pop();
      else norm.push('..');
    } else norm.push(seg);
  }
  if (norm.length > 0 && norm[0] === '..') return { status: 'oob', rel: norm.join('/'), abs: null };
  const rel = norm.join('/');
  const abs = join(rootAbs, ...norm);
  let st;
  try { st = statSync(abs); } catch { return { status: 'missing', rel, abs }; }
  if (!st.isFile()) return { status: 'missing', rel, abs };
  return { status: 'ok', rel, abs };
}

/* ---------- SRI 多声明校验 ---------- */

function parseSriDeclarations(sri) {
  const list = [];
  if (Array.isArray(sri)) {
    for (const item of sri) if (typeof item === 'string') list.push(...item.split(/\s+/).filter(Boolean));
  } else if (typeof sri === 'string') {
    list.push(...sri.split(/\s+/).filter(Boolean));
  }
  return list;
}

function classifySriDeclaration(decl) {
  const m = /^([A-Za-z0-9][A-Za-z0-9-]*)-(.+)$/.exec(decl);
  if (!m) return { status: 'malformed' };
  const alg = m[1].toLowerCase();
  const b64 = m[2];
  if (!Object.prototype.hasOwnProperty.call(STRONG_SRI, alg)) return { status: 'weak_algorithm', alg };
  const expectedLen = STRONG_SRI[alg];
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(b64) || b64.length % 4 !== 0) return { status: 'malformed', alg };
  let buf;
  try { buf = Buffer.from(b64, 'base64'); } catch { return { status: 'malformed', alg }; }
  if (buf.length !== expectedLen || buf.toString('base64') !== b64) return { status: 'malformed', alg };
  return { status: 'strong', alg, digest: buf };
}

/* ---------- 第三版 Source Map 解码与坐标还原 ---------- */

const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map([...VLQ_ALPHABET].map((ch, i) => [ch, i]));
const decodedMaps = new WeakMap();

function decodeVlqSegment(seg) {
  const vals = [];
  let i = 0;
  while (i < seg.length) {
    let result = 0;
    let shift = 0;
    let digit;
    do {
      const ch = seg.charAt(i++);
      digit = VLQ_VALUE.get(ch);
      if (digit === undefined) throw new Error('bad vlq');
      result += (digit & 31) << shift;
      shift += 5;
      if (shift > 40) throw new Error('vlq overflow');
    } while (digit & 32);
    vals.push((result & 1) ? -(result >> 1) : (result >> 1));
  }
  return vals;
}

function decodeMappings(mappings) {
  const lines = [];
  let srcIdx = 0, origLine = 0, origCol = 0;
  for (const rawLine of String(mappings).split(';')) {
    let genCol = 0;
    const segs = [];
    if (rawLine.length > 0) {
      for (const rawSeg of rawLine.split(',')) {
        if (!rawSeg) continue;
        let v;
        try { v = decodeVlqSegment(rawSeg); } catch { continue; } // 坏段干扰：跳过
        if (v.length !== 1 && v.length !== 4 && v.length !== 5) continue;
        genCol += v[0];
        const seg = { genCol };
        if (v.length >= 4) {
          srcIdx += v[1];
          origLine += v[2];
          origCol += v[3];
          seg.srcIdx = srcIdx;
          seg.origLine = origLine;
          seg.origCol = origCol;
        }
        segs.push(seg);
      }
    }
    segs.sort((a, b) => a.genCol - b.genCol);
    lines.push(segs);
  }
  return lines;
}

function getDecodedLines(map) {
  let lines = decodedMaps.get(map);
  if (!lines) { lines = decodeMappings(map.mappings || ''); decodedMaps.set(map, lines); }
  return lines;
}

function composeSourcePath(sourceRoot, source) {
  if (!sourceRoot) return String(source);
  return String(sourceRoot).replace(/\/+$/, '') + '/' + source;
}

function locateInRegularMap(map, gLine1, gCol1) {
  const lines = getDecodedLines(map);
  const li = gLine1 - 1;
  if (li < 0 || li >= lines.length) return null;
  const segs = lines[li];
  const c0 = gCol1 - 1;
  let lo = 0, hi = segs.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (segs[mid].genCol <= c0) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  if (ans < 0) return null;
  const seg = segs[ans];
  if (seg.srcIdx === undefined) return null;
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const source = sources[seg.srcIdx];
  if (source == null) return null;
  const content = Array.isArray(map.sourcesContent) ? map.sourcesContent[seg.srcIdx] : null;
  return {
    sourcePath: composeSourcePath(map.sourceRoot, source),
    originalLine: seg.origLine + 1,
    originalColumn: seg.origCol + 1,
    sourceContent: typeof content === 'string' ? content : null
  };
}

/** 兼容普通 v3 映射与带 offset 的 sections 分级索引映射。 */
function locateInMap(map, gLine1, gCol1) {
  if (Array.isArray(map.sections)) {
    const gl0 = gLine1 - 1, gc0 = gCol1 - 1;
    let best = null;
    for (const sec of map.sections) {
      if (!isPlainObj(sec) || !isPlainObj(sec.offset) || !isPlainObj(sec.map)) continue;
      const ol = Number(sec.offset.line) || 0;
      const oc = Number(sec.offset.column) || 0;
      if (ol > gl0 || (ol === gl0 && oc > gc0)) continue;
      if (!best || ol > best.ol || (ol === best.ol && oc > best.oc)) best = { ol, oc, map: sec.map };
    }
    if (!best) return null;
    const localLine1 = gl0 - best.ol + 1;
    const localCol1 = gc0 - (best.ol === gl0 ? best.oc : 0) + 1;
    return locateInRegularMap(best.map, localLine1, localCol1);
  }
  return locateInRegularMap(map, gLine1, gCol1);
}

function parseDataMap(url) {
  const comma = url.indexOf(',');
  if (comma < 0) return null;
  const meta = url.slice(0, comma);
  const payload = url.slice(comma + 1);
  let text;
  if (/;base64(?:;|$)/i.test(meta)) text = Buffer.from(payload, 'base64').toString('utf8');
  else { try { text = decodeURIComponent(payload); } catch { text = payload; } }
  try { const map = JSON.parse(text); return isPlainObj(map) ? map : null; } catch { return null; }
}

function readMapFile(abs, cache) {
  if (cache.has(abs)) return cache.get(abs);
  let map = null;
  try { map = JSON.parse(readFileSync(abs, 'utf8')); if (!isPlainObj(map)) map = null; } catch { map = null; }
  cache.set(abs, map);
  return map;
}

const SOURCE_MAP_DIRECTIVE_RE = /\/\/[#@]\s*sourceMappingURL\s*=\s*([^\s*'">]+)/g;

function collectSourceMapUrls(text) {
  const urls = [];
  SOURCE_MAP_DIRECTIVE_RE.lastIndex = 0;
  let m;
  while ((m = SOURCE_MAP_DIRECTIVE_RE.exec(text)) !== null) urls.push(m[1]);
  return urls;
}

/** 解析脚本的 source map：外链、带参数 data 内联、同级伴生映射；坏链/循环不致异常。 */
function findMapForScript(scriptAbs, text, cache) {
  const urls = collectSourceMapUrls(text);
  for (let k = urls.length - 1; k >= 0; k--) {
    const url = urls[k];
    let map = null;
    try {
      if (/^data:/i.test(url)) map = parseDataMap(url);
      else {
        const clean = url.split('#')[0].split('?')[0];
        if (clean) map = readMapFile(resolve(dirname(scriptAbs), clean), cache);
      }
    } catch { map = null; }
    if (map && (typeof map.mappings === 'string' || Array.isArray(map.sections))) return map;
  }
  const sibling = `${scriptAbs}.map`;
  if (existsSync(sibling)) {
    const map = readMapFile(sibling, cache);
    if (map && (typeof map.mappings === 'string' || Array.isArray(map.sections))) return map;
  }
  return null;
}

function markerConfirmedAt(content, line1, col1) {
  if (typeof content !== 'string') return false;
  const starts = buildLineStarts(content);
  if (line1 < 1 || line1 > starts.length) return false;
  const li = line1 - 1;
  const lineStart = starts[li];
  const lineEnd = li + 1 < starts.length ? starts[li + 1] - 1 : content.length;
  const lineText = content.slice(lineStart, Math.max(lineStart, lineEnd));
  const col0 = col1 - 1;
  if (col0 < 0 || col0 > lineText.length) return false;
  if (MARKER_AT_COORD.test(lineText.slice(col0))) return true;
  const re = new RegExp(MARKER_GLOBAL.source, 'g');
  let mm;
  while ((mm = re.exec(lineText)) !== null) {
    if (col0 >= mm.index && col0 <= mm.index + mm[0].length) return true;
    if (mm.index > col0) break;
  }
  return false;
}

function extractSignatureHits(bundleRel, bundleAbs, text, mapCache) {
  const lineStarts = buildLineStarts(text);
  const hits = [];
  MARKER_GLOBAL.lastIndex = 0;
  let match;
  while ((match = MARKER_GLOBAL.exec(text)) !== null) {
    const pos = utf16LineCol(text, match.index, lineStarts);
    const hit = {
      bundlePath: bundleRel,
      generatedLine: pos.line,
      generatedColumn: pos.column,
      sourcePath: null,
      originalLine: null,
      originalColumn: null,
      confirmed: false
    };
    try {
      const map = findMapForScript(bundleAbs, text, mapCache);
      if (map) {
        const loc = locateInMap(map, pos.line, pos.column);
        if (loc) {
          hit.sourcePath = loc.sourcePath;
          hit.originalLine = loc.originalLine;
          hit.originalColumn = loc.originalColumn;
          hit.confirmed = markerConfirmedAt(loc.sourceContent, loc.originalLine, loc.originalColumn);
        }
      }
    } catch { /* 映射损坏只影响源定位，标记仍逐处报告 */ }
    hits.push(hit);
    if (MARKER_GLOBAL.lastIndex === match.index) MARKER_GLOBAL.lastIndex += 1;
  }
  return hits;
}

/** 发布包审计主入口。 */
export function auditRelease(rootDir) {
  const rootAbs = resolve(rootDir);
  const manifest = JSON.parse(readFileSync(join(rootAbs, 'housing-ui-manifest.json'), 'utf8'));
  const shards = isPlainObj(manifest) && isPlainObj(manifest.shards) ? manifest.shards : {};

  const rels = [];
  walkPackage(rootAbs, '', rels);
  rels.sort(cmpStr);

  const broken_refs = [];
  const sri_issues = [];
  const listedPaths = new Set();
  const companionPaths = new Set();
  const moduleAdj = new Map();
  const fund_signature_hits = [];
  const mapCache = new Map();

  for (const [shardId, shard] of Object.entries(shards)) {
    if (!isPlainObj(shard)) continue;
    if (!moduleAdj.has(shardId)) moduleAdj.set(shardId, new Set());
    const deps = Array.isArray(shard.dependencies) ? shard.dependencies : [];
    for (const dep of deps) {
      if (typeof dep !== 'string' || !dep) continue;
      moduleAdj.get(shardId).add(dep);
      if (!moduleAdj.has(dep)) moduleAdj.set(dep, new Set());
    }

    const refs = [];
    if (typeof shard.bundlePath === 'string') refs.push({ ref: shard.bundlePath, isBundle: true });
    if (Array.isArray(shard.resources)) {
      for (const r of shard.resources) if (typeof r === 'string') refs.push({ ref: r, isBundle: false });
    }

    for (const { ref, isBundle } of refs) {
      const resolved = resolvePackageRef(rootAbs, ref);
      if (resolved.status !== 'ok') {
        broken_refs.push({ shardId, refPath: ref });
        continue;
      }
      listedPaths.add(resolved.rel);
      companionPaths.add(`${resolved.rel}.map`); // 伴生映射默认排除孤儿
      if (!isBundle) continue;

      let bytes;
      try { bytes = readFileSync(resolved.abs); } catch {
        broken_refs.push({ shardId, refPath: ref });
        continue;
      }
      const scriptText = bytes.toString('utf8');

      // SRI：多声明，任一合法强摘要匹配即通过；缺失/弱档位/畸形长度/不匹配分类上报
      const declarations = parseSriDeclarations(shard.sri);
      if (declarations.length === 0) {
        sri_issues.push({ shardId, refPath: ref, diagnostic: 'missing' });
      } else {
        let anyMatch = false;
        let hasWeak = false;
        let hasMalformed = false;
        let strongMismatch = false;
        for (const decl of declarations) {
          const info = classifySriDeclaration(decl);
          if (info.status === 'weak_algorithm') hasWeak = true;
          else if (info.status === 'malformed') hasMalformed = true;
          else if (info.status === 'strong') {
            const actual = createHash(info.alg).update(bytes).digest();
            if (actual.equals(info.digest)) anyMatch = true;
            else strongMismatch = true;
          }
        }
        if (!anyMatch) {
          let diagnostic;
          if (hasMalformed) diagnostic = 'malformed';
          else if (strongMismatch || !hasWeak) diagnostic = 'mismatch';
          else diagnostic = 'weak_algorithm';
          sri_issues.push({ shardId, refPath: ref, diagnostic });
        }
      }

      // 核验特征标记逐处报告 + 源映射还原
      const hits = extractSignatureHits(resolved.rel, resolved.abs, scriptText, mapCache);
      fund_signature_hits.push(...hits);

      // 脚本指令显式外链的 map 同样视为伴生映射，排除孤儿
      for (const url of collectSourceMapUrls(scriptText)) {
        if (/^data:/i.test(url)) continue;
        const clean = url.split('#')[0].split('?')[0];
        if (!clean) continue;
        const mapAbs = resolve(dirname(resolved.abs), clean);
        const mapRel = relative(rootAbs, mapAbs).split(/[\\/]/).join('/');
        if (mapRel !== '..' && !mapRel.startsWith('../') && mapRel !== '.' && !mapRel.startsWith('/')) {
          companionPaths.add(mapRel);
        }
      }
    }
  }

  const unlisted_resources = rels.filter(
    (rel) => !listedPaths.has(rel) && !companionPaths.has(rel) && rel !== 'housing-ui-manifest.json'
  ).sort(cmpStr);

  const module_cycles = enumerateDirectedCycles(moduleAdj);

  broken_refs.sort((a, b) => cmpStr(a.shardId, b.shardId) || cmpStr(a.refPath, b.refPath));
  sri_issues.sort((a, b) => cmpStr(a.shardId, b.shardId) || cmpStr(a.refPath, b.refPath));
  fund_signature_hits.sort(
    (a, b) => cmpStr(a.bundlePath, b.bundlePath) || a.generatedLine - b.generatedLine || a.generatedColumn - b.generatedColumn
  );

  return {
    ready: true,
    broken_refs,
    sri_issues,
    unlisted_resources,
    module_cycles,
    fund_signature_hits
  };
}

/* ====================== 联合压测与命令行入口 ====================== */

/** bench：计时覆盖配置读取、净化与发布审计；输出各报告条数与资源占用。 */
export function runBench(configPath, releaseDir) {
  const started = performance.now();
  let configText = readFileSync(configPath, 'utf8');
  const config = JSON.parse(configText);
  configText = null; // 释放原始配置文本，压低峰值内存
  const strategyCount = Array.isArray(config.strategies) ? config.strategies.length : 0;
  const cleaned = cleanConfig(config);
  const audit = auditRelease(releaseDir);
  const elapsedSeconds = (performance.now() - started) / 1000;
  const peakRssBytes = process.resourceUsage().maxRSS * 1024; // Node 中 maxRSS 单位为 KiB

  return {
    ready: true,
    strategy_count: strategyCount,
    removed: cleaned.removed,
    duplicate_apps: cleaned.duplicate_apps.length,
    review_cycles: cleaned.review_cycles.length,
    broken_refs: audit.broken_refs.length,
    sri_issues: audit.sri_issues.length,
    unlisted_resources: audit.unlisted_resources.length,
    module_cycles: audit.module_cycles.length,
    signature_hits: audit.fund_signature_hits.length,
    elapsed_seconds: Number(elapsedSeconds.toFixed(6)),
    peak_rss_bytes: peakRssBytes
  };
}

function main() {
  const [mode, arg1, arg2] = process.argv.slice(2);
  if (mode === 'clean') {
    const config = JSON.parse(readFileSync(arg1, 'utf8'));
    process.stdout.write(`${JSON.stringify(cleanConfig(config))}\n`);
    return;
  }
  if (mode === 'audit') {
    process.stdout.write(`${JSON.stringify(auditRelease(arg1))}\n`);
    return;
  }
  if (mode === 'bench') {
    process.stdout.write(`${JSON.stringify(runBench(arg1, arg2))}\n`);
    return;
  }
  process.stdout.write(`${JSON.stringify({ ready: false, error: `unknown mode: ${String(mode)}` })}\n`);
  process.exitCode = 1;
}

const entryIsMain = process.argv[1]
  ? resolve(process.argv[1]) === fileURLToPath(import.meta.url)
  : false;

if (entryIsMain) {
  try {
    main();
  } catch (err) {
    process.stdout.write(`${JSON.stringify({ ready: false, error: String(err && err.message ? err.message : err) })}\n`);
    process.exitCode = 1;
  }
}




