import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, existsSync } from 'node:fs';
import { join, resolve, relative, sep, dirname } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';

/* =========================================================================
 * 1. 端点（链接）边界校验
 * ========================================================================= */

const FORBIDDEN_CHARS = new RegExp(
  '[\\x00-\\x1f\\x7f\\x80-\\x9f\\u200b-\\u200f\\u2028\\u2029\\u202a-\\u202e\\u2060\\ufeff]'
);
const HEADER_CTRL_RE = /[\x00-\x1f\x7f]/;

const IPV4_SPECIAL = (b) => {
  const [a, b1, c] = b;
  if (a === 0) return true; // 0.0.0.0/8 未指定/零网段
  if (a === 10) return true; // 10.0.0.0/8 私网
  if (a === 100 && b1 >= 64 && b1 <= 127) return true; // 100.64.0.0/10 CGNAT
  if (a === 127) return true; // 回环
  if (a === 169 && b1 === 254) return true; // 链路本地
  if (a === 172 && b1 >= 16 && b1 <= 31) return true; // 172.16/12 私网
  if (a === 192 && b1 === 0 && c === 0) return true; // 192.0.0.0/24
  if (a === 192 && b1 === 0 && c === 2) return true; // 192.0.2.0/24 文档保留
  if (a === 192 && b1 === 168) return true; // 192.168/16 私网
  if (a === 198 && b1 >= 18 && b1 <= 19) return true; // 198.18.0.0/15 基准测试
  if (a === 198 && b1 === 51 && c === 100) return true; // 198.51.100.0/24
  if (a === 203 && b1 === 0 && c === 113) return true; // 203.0.113.0/24
  if (a >= 224) return true; // 组播 224/4 与保留 240/4（含广播）
  return false;
};

/**
 * 判定主机是否为 IPv4 字面量及其类别。
 * 返回 'public' | 'special' | 'variant'（八进制/十六进制/缩略/单整数等非规范写法）| null（域名）
 */
function classifyIPv4Host(host) {
  if (!host || host.length > 64) return null;
  if (!/^[0-9a-fA-FxX.]+$/.test(host)) return null;
  const parts = host.split('.');
  if (parts.length === 1) {
    const p = parts[0];
    if (/^\d+$/.test(p)) return 'variant'; // 单整数十进制（如 2130706433）
    if (/^0[xX][0-9a-fA-F]+$/.test(p)) return 'variant'; // 单整数十六进制
    if (/^0[0-7]+$/.test(p) && p.length > 1) return 'variant'; // 单整数八进制
    return null;
  }
  if (parts.length > 4) return null;
  let canonical = parts.length === 4;
  const bytes = [];
  for (const p of parts) {
    if (p === '') return null;
    if (/^(0|[1-9]\d*)$/.test(p)) {
      bytes.push(Number(p));
    } else if (/^0[xX][0-9a-fA-F]+$/.test(p)) {
      canonical = false;
    } else if (/^0[0-7]+$/.test(p) && p.length > 1) {
      canonical = false; // 前导零八进制
    } else if (/^\d+$/.test(p)) {
      canonical = false;
    } else {
      return null;
    }
  }
  if (!canonical) return 'variant';
  if (bytes.some((x) => x > 255)) return 'variant';
  return IPV4_SPECIAL(bytes) ? 'special' : 'public';
}

function ipv4BytesOf(g6, g7) {
  return [(g6 >> 8) & 255, g6 & 255, (g7 >> 8) & 255, g7 & 255];
}

/** 解析并判定 IPv6 字面量（不含方括号，可含 zone）。合规公网返回 true。 */
function isAllowedIPv6(raw) {
  if (typeof raw !== 'string' || raw.length > 64) return false;
  let s = raw;
  const pct = s.indexOf('%');
  if (pct !== -1) s = s.slice(0, pct); // zone id（链路本地等本就拦截）

  // 先把内嵌 IPv4 尾（如 ::ffff:127.0.0.1、64:ff9b::10.0.0.1）转成两个 hextet，
  // 同时按 IPv4 规则分类。
  const v4Tail = /:(\d{1,3}(?:\.\d{1,3}){3})$/.exec(s);
  if (v4Tail) {
    const cls = classifyIPv4Host(v4Tail[1]);
    if (cls === null || cls === 'variant' || cls === 'special') return false;
    const b = v4Tail[1].split('.').map(Number);
    if (b.some((x) => x > 255)) return false;
    const hi = ((b[0] << 8) | b[1]) >>> 0;
    const lo = ((b[2] << 8) | b[3]) >>> 0;
    s = s.slice(0, v4Tail.index) + ':' + hi.toString(16) + ':' + lo.toString(16);
  }

  let groups;
  if (s.includes('::')) {
    const idx = s.indexOf('::');
    const left = s.slice(0, idx) ? s.slice(0, idx).split(':') : [];
    const right = s.slice(idx + 2) ? s.slice(idx + 2).split(':') : [];
    const missing = 8 - left.length - right.length;
    if (missing < 0) return false;
    groups = [...left, ...new Array(missing).fill('0'), ...right];
  } else {
    groups = s.split(':');
  }
  if (groups.length !== 8) return false;
  const g = [];
  for (const p of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(p)) return false;
    g.push(parseInt(p, 16));
  }

  const allZero = g.every((x) => x === 0);
  if (allZero) return false; // :: 未指定
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0 && g[6] === 0 && g[7] === 1) {
    return false; // ::1 回环
  }
  if ((g[0] & 0xff00) === 0xff00) return false; // ff00::/8 组播
  if ((g[0] & 0xffc0) === 0xfe80) return false; // fe80::/10 链路本地
  if ((g[0] & 0xfe00) === 0xfc00) return false; // fc00::/7 ULA
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
    return !IPV4_SPECIAL(ipv4BytesOf(g[6], g[7])); // ::ffff: 映射，仅拦私网/保留
  }
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return !IPV4_SPECIAL(ipv4BytesOf(g[6], g[7])); // IPv4 兼容 ::a.b.c.d
  }
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return !IPV4_SPECIAL(ipv4BytesOf(g[6], g[7])); // 64:ff9b::/96 NAT64  well-known，仅拦映射私网
  }
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0001) return false; // 64:ff9b:1::/48 本地前缀
  if (g[0] === 0x2002) return false; // 2002::/16 6to4 封装
  if (g[0] === 0x2001 && g[1] === 0x0000) return false; // 2001::/32 Teredo 封装
  if (g[0] === 0x0100 && g[1] === 0 && g[2] === 0 && g[3] === 0) return false; // 100::/64 丢弃前缀
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false; // 2001:db8::/32 文档
  if (g[0] === 0x2001 && g[1] === 0x0002 && g[2] === 0) return false; // 2001:2::/48 基准
  if (g[0] === 0x2001 && (g[1] & 0xfff0) === 0x0010) return false; // 2001:10::/28 ORCHID
  if (g[0] === 0x2001 && (g[1] & 0xfff0) === 0x0020) return false; // 2001:20::/28 ORCHIDv2
  if (g[0] === 0x3ffe) return false; // 3ffe::/16 旧 6bone
  return (g[0] & 0xe000) === 0x2000; // 仅保留 2000::/3 全球单播
}

function isValidDomain(host) {
  if (!host || host.length > 253) return false;
  const labels = host.split('.');
  for (let i = 0; i < labels.length; i++) {
    let label = labels[i];
    if (i === labels.length - 1 && label === '') continue; // 末尾点 FQDN
    if (label.length === 0 || label.length > 63) return false;
    if (!/^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$/.test(label)) return false;
  }
  return true;
}

function isIntranetDomain(host) {
  const h = host.toLowerCase().replace(/\.$/, '');
  if (h === 'localhost' || h === 'ip6-localhost' || h === 'ip6-loopback' || h === 'broadcasthost') return true;
  if (h === 'local' || h === 'internal' || h === 'home.arpa' || h === 'localdomain') return true;
  return h.endsWith('.localhost') || h.endsWith('.local') || h.endsWith('.internal') || h.endsWith('.home.arpa');
}

function validateAuthorityHost(host) {
  if (host.includes(':')) return isAllowedIPv6(host);
  const ipCls = classifyIPv4Host(host);
  if (ipCls === 'variant' || ipCls === 'special') return false;
  if (ipCls === 'public') return true;
  if (!isValidDomain(host)) return false;
  return !isIntranetDomain(host);
}

/** 多层百分号解码至不动点（按字节还原，足以识别 ASCII 穿越段）。 */
function decodePercentToFixed(s) {
  let cur = s;
  for (let round = 0; round < 12; round++) {
    const next = cur.replace(/%([0-9a-fA-F]{2})/g, (_m, h) => String.fromCharCode(parseInt(h, 16)));
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function pathHasTraversal(pathPart) {
  const decoded = decodePercentToFixed(pathPart).replace(/\\/g, '/');
  for (const seg of decoded.split('/')) {
    if (seg === '.' || seg === '..') return true;
  }
  return false;
}

function splitPathTail(tail) {
  const q = tail.search(/[?#]/);
  return q === -1 ? tail : tail.slice(0, q);
}

/** 安全站内相对路径：单斜杠开头、无 //、无反斜杠、无控制/零宽字符、无多层编码穿越。 */
export function isSafeRelativePath(s) {
  if (typeof s !== 'string' || s === '' || s.length > 4096) return false;
  if (FORBIDDEN_CHARS.test(s)) return false;
  if (!s.startsWith('/') || s.startsWith('//')) return false;
  if (s.includes('\\')) return false;
  const pathPart = splitPathTail(s);
  if (pathPart.includes('//')) return false;
  if (pathHasTraversal(pathPart)) return false;
  return true;
}

/** 合规公网加密地址：仅 https（允许大写协议），无凭据/内网/特殊 IP/穿越。 */
export function isSafeHttpsUrl(s) {
  if (typeof s !== 'string' || s.length === 0 || s.length > 4096) return false;
  if (FORBIDDEN_CHARS.test(s)) return false;
  if (!/^https:\/\//i.test(s)) return false;
  if (s.includes('\\')) return false;
  const rest = s.slice(8);
  let i = 0;
  while (i < rest.length && rest[i] !== '/' && rest[i] !== '?' && rest[i] !== '#') i++;
  const authority = rest.slice(0, i);
  const tail = rest.slice(i);
  if (!authority) return false;
  if (authority.includes('@')) return false; // 内嵌凭据
  let host;
  let port = null;
  if (authority[0] === '[') {
    const close = authority.indexOf(']');
    if (close === -1) return false;
    host = authority.slice(1, close);
    const after = authority.slice(close + 1);
    if (after === '') port = null;
    else if (after[0] === ':') port = after.slice(1);
    else return false;
  } else {
    const colon = authority.lastIndexOf(':');
    if (colon !== -1) {
      host = authority.slice(0, colon);
      port = authority.slice(colon + 1);
    } else {
      host = authority;
    }
  }
  if (port !== null && !/^\d{1,5}$/.test(port)) return false;
  if (port !== null && Number(port) > 65535) return false;
  if (!validateAuthorityHost(host)) return false;
  const pathPart = splitPathTail(tail);
  if (pathPart && pathHasTraversal(pathPart)) return false;
  return true;
}

/** 研报正文 / 分析师履历：安全站内路径 或 合规公网 https。 */
export function isSafeSiteOrHttps(s) {
  return isSafeRelativePath(s) || isSafeHttpsUrl(s);
}

function isSafeAnchorHref(s) {
  return /^#[\w.-]+$/.test(s) || isSafeSiteOrHttps(s);
}

/* =========================================================================
 * 2. 富文本 HTML 净化（多轮实体解码 + 标签子树剥离 + 白名单属性）
 * ========================================================================= */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©',
  reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”', sbquo: '‚',
  bdquo: '„', laquo: '«', raquo: '»', middot: '·', bull: '•',
  deg: '°', plus: '+', minus: '−', times: '×', divide: '÷',
  le: '≤', ge: '≥', ne: '≠', asymp: '≈', sum: '∑', prod: '∏',
  sqrt: '√', infinity: '∞', euro: '€', pound: '£', yen: '¥',
  cent: '¢', frac12: '½', frac14: '¼', frac34: '¾', dagger: '†',
  Dagger: '‡', permil: '‰', prime: '′', Prime: '″', larr: '←',
  rarr: '→', uarr: '↑', darr: '↓', harr: '↔', check: '✓',
  cross: '✗', ensp: ' ', emsp: ' ', thinsp: ' ', shy: '­',
  zwj: '‍', zwnj: '‌', lrm: '‎', rlm: '‏', micro: 'µ',
  para: '¶', sect: '§', not: '¬', ordm: 'º', ordf: 'ª',
  iexcl: '¡', iquest: '¿', oelig: 'œ', OElig: 'Œ',
};

function decodeEntitiesOnce(s) {
  return s.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]+);/g, (m, name) => {
    if (name[0] === '#') {
      const hex = name[1] === 'x' || name[1] === 'X';
      const cp = parseInt(hex ? name.slice(2) : name.slice(1), hex ? 16 : 10);
      if (!Number.isInteger(cp) || cp < 0 || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) return m;
      try { return String.fromCodePoint(cp); } catch { return m; }
    }
    return Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, name) ? NAMED_ENTITIES[name] : m;
  });
}

/** 多轮递归解码 HTML 实体至不动点，使多层编码的危险标签显形。 */
export function decodeHtmlEntitiesToFixed(s) {
  let cur = String(s);
  for (let round = 0; round < 16; round++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const DANGEROUS_HTML_TAGS = new Set([
  'script', 'style', 'svg', 'iframe', 'math', 'template', 'object', 'embed', 'link',
  'meta', 'base', 'frame', 'frameset', 'noscript', 'noembed', 'noframes', 'portal',
  'fencedframe', 'applet', 'xml',
]);

const SAFE_HTML_TAGS = new Set([
  'a', 'abbr', 'address', 'article', 'aside', 'b', 'bdi', 'bdo', 'blockquote', 'br',
  'caption', 'cite', 'code', 'col', 'colgroup', 'data', 'dd', 'del', 'dfn', 'div',
  'dl', 'dt', 'em', 'figcaption', 'figure', 'footer', 'h1', 'h2', 'h3', 'h4', 'h5',
  'h6', 'header', 'hr', 'i', 'ins', 'kbd', 'li', 'main', 'mark', 'nav', 'ol', 'p',
  'pre', 'q', 'rp', 'rt', 'ruby', 's', 'samp', 'section', 'small', 'span', 'strong',
  'sub', 'sup', 'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'time', 'tr', 'u',
  'ul', 'var', 'wbr', 'img',
]);

const VOID_HTML_TAGS = new Set(['br', 'hr', 'img', 'col', 'wbr']);

function readHtmlTag(raw, i) {
  // raw[i] === '<'；标签名必须紧随 '<' 或 '</'，否则该 '<' 按文本处理
  let p = i + 1;
  let closing = false;
  if (raw[p] === '/') { closing = true; p++; }
  const nameStart = p;
  if (!/[A-Za-z]/.test(raw[p] || '')) return null; // 标签名必须以字母开头，否则 '<' 按文本
  while (p < raw.length && /[A-Za-z0-9:-]/.test(raw[p])) p++;
  if (p === nameStart) return null;
  const name = raw.slice(nameStart, p).toLowerCase();
  const attrs = [];
  let selfClosing = false;
  let terminated = false;
  while (p < raw.length) {
    while (p < raw.length && /\s/.test(raw[p])) p++;
    if (raw[p] === '>') { p++; terminated = true; break; }
    if (raw[p] === '/') {
      p++;
      while (p < raw.length && /\s/.test(raw[p])) p++;
      if (raw[p] === '>') { selfClosing = true; p++; terminated = true; break; }
      continue;
    }
    const anStart = p;
    while (p < raw.length && !/[\s=/>]/.test(raw[p])) p++;
    const an = raw.slice(anStart, p);
    while (p < raw.length && /\s/.test(raw[p])) p++;
    let value = '';
    if (raw[p] === '=') {
      p++;
      while (p < raw.length && /\s/.test(raw[p])) p++;
      if (raw[p] === '"' || raw[p] === "'") {
        const q = raw[p];
        p++;
        const vStart = p;
        while (p < raw.length && raw[p] !== q) p++;
        value = raw.slice(vStart, p);
        if (raw[p] === q) p++;
      } else {
        const vStart = p;
        while (p < raw.length && !/[\s>]/.test(raw[p])) p++;
        value = raw.slice(vStart, p);
      }
    }
    if (an) attrs.push({ name: an.toLowerCase(), value });
  }
  if (!terminated) return null; // 缺少 '>' 的残缺尖括号按文本保留
  return { closing, name, attrs, selfClosing, end: p };
}

function parseHtmlTree(raw) {
  const root = { type: 'root', children: [] };
  const stack = [root];
  let i = 0;
  while (i < raw.length) {
    if (raw[i] !== '<') {
      const j = raw.indexOf('<', i);
      const end = j === -1 ? raw.length : j;
      const top = stack[stack.length - 1];
      top.children.push({ type: 'text', value: raw.slice(i, end) });
      i = end;
      continue;
    }
    if (raw.startsWith('<!--', i)) {
      const end = raw.indexOf('-->', i + 4);
      i = end === -1 ? raw.length : end + 3;
      continue;
    }
    if (raw.startsWith('<![CDATA[', i)) {
      const end = raw.indexOf(']]>', i + 9);
      i = end === -1 ? raw.length : end + 3;
      continue;
    }
    if (raw[i + 1] === '!' || raw[i + 1] === '?') {
      const end = raw.indexOf('>', i);
      i = end === -1 ? raw.length : end + 1;
      continue;
    }
    const tag = readHtmlTag(raw, i);
    if (!tag) {
      const top = stack[stack.length - 1];
      top.children.push({ type: 'text', value: '<' });
      i++;
      continue;
    }
    i = tag.end;
    if (tag.closing) {
      for (let k = stack.length - 1; k >= 1; k--) {
        if (stack[k].tag === tag.name) { stack.length = k; break; }
      }
      continue;
    }
    const node = { type: 'element', tag: tag.name, attrs: tag.attrs, children: [] };
    stack[stack.length - 1].children.push(node);
    if (!tag.selfClosing && !VOID_HTML_TAGS.has(tag.name)) stack.push(node);
  }
  return root;
}

function escapeHtmlText(s) {
  return String(s)
    .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function escapeHtmlAttr(s) {
  return String(s)
    .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, '')
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;');
}

function filterHtmlAttr(tag, attr) {
  const { name, value } = attr;
  if (name === 'class' || name === 'lang' || name === 'title') return { name, value };
  if (tag === 'img' && name === 'alt') return { name, value };
  if (tag === 'img' && name === 'src') return isSafeSiteOrHttps(value) ? { name, value } : null;
  if (tag === 'a' && name === 'href') return isSafeAnchorHref(value) ? { name, value } : null;
  return null; // 事件属性、style、id、data-* 等一律剔除
}

function serializeHtml(node) {
  if (node.type === 'text') return escapeHtmlText(node.value);
  if (node.type === 'root') return node.children.map(serializeHtml).join('');
  const tag = node.tag;
  if (DANGEROUS_HTML_TAGS.has(tag)) return ''; // 危险标签整棵子树剥离
  if (!SAFE_HTML_TAGS.has(tag)) {
    // 未知标签：去标签保留文本/安全子节点
    return node.children.map(serializeHtml).join('');
  }
  let attrStr = '';
  for (const attr of node.attrs) {
    const kept = filterHtmlAttr(tag, attr);
    if (kept) attrStr += ` ${kept.name}="${escapeHtmlAttr(kept.value)}"`;
  }
  if (VOID_HTML_TAGS.has(tag)) return `<${tag}${attrStr}>`;
  return `<${tag}${attrStr}>${node.children.map(serializeHtml).join('')}</${tag}>`;
}

/** 免责声明 / 研究脚注富文本净化。 */
export function sanitizeRichHtml(input) {
  const decoded = decodeHtmlEntitiesToFixed(input);
  const tree = parseHtmlTree(decoded);
  return serializeHtml(tree);
}

/* =========================================================================
 * 3. 水印 CSS 净化（注释清除 + 反斜杠十六进制转义还原 + 危险声明剔除）
 * ========================================================================= */

const BLOCKED_CSS_PROPS = new Set(['behavior', '-moz-binding', 'moz-binding', 'binding']);

function unescapeCss(s) {
  return s
    .replace(/\\([0-9a-fA-F]{1,6})([ \t\n\r\f]?)/g, (_m, hex, ws) => {
      const cp = parseInt(hex, 16);
      if (!Number.isInteger(cp) || cp === 0 || cp > 0x10ffff) return '';
      try { return String.fromCodePoint(cp); } catch { return ''; }
    })
    .replace(/\\([^\s0-9a-fA-F\n\r\f])/g, '$1')
    .replace(/\\\r?\n/g, '');
}

function splitCssDeclarations(s) {
  const decls = [];
  let buf = '';
  let depth = 0;
  let quote = null;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (quote) {
      buf += c;
      if (c === quote && s[i - 1] !== '\\') quote = null;
      continue;
    }
    if (c === '"' || c === "'") { quote = c; buf += c; continue; }
    if (c === '(') { depth++; buf += c; continue; }
    if (c === ')') { depth = depth > 0 ? depth - 1 : 0; buf += c; continue; }
    if (c === ';' && depth === 0) { decls.push(buf); buf = ''; continue; }
    buf += c;
  }
  if (buf.trim()) decls.push(buf);
  return decls;
}

/** 水印样式净化：仅保留安全外观声明。 */
export function sanitizeWatermarkCss(input) {
  let t = String(input);
  t = t.replace(/\/\*[\s\S]*?\*\//g, ''); // 清除注释（含伪装分隔）
  t = unescapeCss(t); // 还原十六进制/反斜杠转义伪装
  const kept = [];
  for (const rawDecl of splitCssDeclarations(t)) {
    const d = rawDecl.trim();
    if (!d || d.startsWith('@')) continue; // @import / @charset / @media 等整条剔除
    const colon = d.indexOf(':');
    if (colon === -1) continue; // 选择器/括号碎片
    const prop = d.slice(0, colon).trim().toLowerCase();
    const val = d.slice(colon + 1).trim();
    if (BLOCKED_CSS_PROPS.has(prop)) continue;
    const dl = d.toLowerCase();
    if (/url\s*\(/.test(dl)) continue; // 任意位置的 url()（含伪装成无属性碎片）
    if (/image-set\s*\(/.test(dl)) continue;
    if (/expression\s*\(/.test(dl)) continue;
    if (/javascript\s*:/.test(dl) || /vbscript\s*:/.test(dl) || /data\s*:/.test(dl)) continue;
    if (/[-]?moz-binding/.test(dl)) continue;
    kept.push(`${prop}: ${val}`);
  }
  return kept.join('; ');
}

/* =========================================================================
 * 4. 配置递归净化与计数
 * ========================================================================= */

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const TIER_WHITELIST = ['RETAIL', 'PRO_INVESTOR', 'INSTITUTIONAL', 'SOVEREIGN', 'INTERNAL'];
const TIER_SET = new Set(TIER_WHITELIST);
const RATING_SCALES = new Set(['buy-hold-sell', 'outperform-3', 'conviction-5']);

function cleanTiers(val, rem) {
  if (!Array.isArray(val)) return cleanNode(val, rem);
  const kept = [];
  const seen = new Set();
  for (const c of val) {
    if (typeof c !== 'string') { rem.tiers++; continue; }
    const s = c.trim().toUpperCase();
    if (!TIER_SET.has(s)) { rem.tiers++; continue; }
    if (seen.has(s)) continue; // 保序去重，重复不计数
    seen.add(s);
    kept.push(s);
  }
  return kept;
}

function cleanHeaders(val, rem) {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return cleanNode(val, rem);
  const entries = Object.entries(val);
  const valid = [];
  const nameCounts = new Map();
  for (const [k, v] of entries) {
    if (RESERVED_KEYS.has(k)) { rem.keys++; continue; } // 原型链保留键分类计入 keys
    const lk = k.toLowerCase();
    nameCounts.set(lk, (nameCounts.get(lk) || 0) + 1); // 重名判定覆盖全部条目（含坏条目）
    if (HEADER_CTRL_RE.test(k) || typeof v !== 'string' || HEADER_CTRL_RE.test(v)) {
      rem.headers++;
      continue;
    }
    valid.push({ k, v, lk });
  }
  const out = {};
  for (const e of valid) {
    if (nameCounts.get(e.lk) > 1) { rem.headers++; continue; } // 大小写重名项全部剔除
    out[e.k] = e.v;
  }
  return out;
}

function cleanNode(v, rem) {
  if (Array.isArray(v)) return v.map((x) => cleanNode(x, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const k of Object.keys(v)) {
    if (RESERVED_KEYS.has(k)) { rem.keys++; continue; } // 任意层级原型链保留键剥离
    const val = v[k];
    if (k === 'complianceFeedUrl') {
      if (typeof val === 'string' && isSafeHttpsUrl(val)) out[k] = val;
      else rem.addresses++;
    } else if (k === 'reportPdfUrl' || k === 'analystBioUrl') {
      if (typeof val === 'string' && isSafeSiteOrHttps(val)) out[k] = val;
      else rem.addresses++;
    } else if (k === 'clientTiers') {
      out[k] = cleanTiers(val, rem);
    } else if (k === 'ratingScale') {
      if (typeof val === 'string') {
        const s = val.trim().toLowerCase();
        if (RATING_SCALES.has(s)) out[k] = s;
        else rem.policies++;
      } else {
        rem.policies++;
      }
    } else if (k === 'portalHeaders') {
      out[k] = cleanHeaders(val, rem);
    } else if (k === 'disclaimerHtml' || k === 'footnoteHtml') {
      out[k] = typeof val === 'string' ? sanitizeRichHtml(val) : val;
    } else if (k === 'watermarkCss') {
      out[k] = typeof val === 'string' ? sanitizeWatermarkCss(val) : val;
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

/* =========================================================================
 * 5. 投研台拓扑：研报编号规范化、跨策略重号、引用有向简单环
 * ========================================================================= */

export function normalizeReportCode(code) {
  return String(code)
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .toUpperCase();
}

function compareStringArrays(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return a.length - b.length;
}

/** 枚举有向图中全部简单环，每个环旋转为字典序最小节点开头并带闭合尾节点。 */
export function enumerateSimpleCycles(adj) {
  const nodes = [...adj.keys()].sort();
  const cycles = [];
  for (const start of nodes) {
    const path = [start];
    const seen = new Set([start]);
    const dfs = (cur) => {
      const nexts = adj.get(cur);
      if (!nexts) return;
      for (const nxt of nexts) {
        if (nxt === start) { cycles.push(path.concat(start)); continue; }
        if (nxt < start) continue; // 最小节点不是 start 的环由更小起点枚举
        if (seen.has(nxt)) continue;
        seen.add(nxt);
        path.push(nxt);
        dfs(nxt);
        path.pop();
        seen.delete(nxt);
      }
    };
    dfs(start);
  }
  cycles.sort(compareStringArrays);
  return cycles;
}

function citedCodesOf(container) {
  if (!container || !Array.isArray(container.citedReports)) return [];
  const out = [];
  for (const c of container.citedReports) {
    const raw = c && typeof c === 'object' ? c.reportCode : c;
    if (raw == null) continue;
    const code = normalizeReportCode(raw);
    if (code) out.push(code);
  }
  return out;
}

export function computeReportTopology(policies) {
  const desks = new Map(); // deskCode -> { membership: Map<code, Set<pid>>, adj: Map<code, Set<code>> }
  const deskOf = (desk) => {
    let d = desks.get(desk);
    if (!d) {
      d = { membership: new Map(), adj: new Map() };
      desks.set(desk, d);
    }
    return d;
  };
  const ensureNode = (d, code) => {
    if (!d.adj.has(code)) d.adj.set(code, new Set());
  };
  const addEdge = (d, from, to) => {
    ensureNode(d, from);
    ensureNode(d, to);
    d.adj.get(from).add(to);
  };

  policies.forEach((p, idx) => {
    if (!p || typeof p !== 'object') return;
    const desk = typeof p.deskCode === 'string' ? p.deskCode : String(p.deskCode ?? '');
    const d = deskOf(desk);
    const pid = p.id != null && p.id !== '' ? String(p.id) : `__policy_${idx}`;
    const ownCodes = new Set();
    if (Array.isArray(p.reports)) {
      for (const r of p.reports) {
        const raw = r && typeof r === 'object' ? r.reportCode : r;
        if (raw == null) continue;
        const code = normalizeReportCode(raw);
        if (!code) continue;
        ownCodes.add(code);
        if (!d.membership.has(code)) d.membership.set(code, new Set());
        d.membership.get(code).add(pid);
        for (const cited of citedCodesOf(r)) addEdge(d, code, cited);
      }
    }
    for (const cited of citedCodesOf(p)) {
      for (const own of ownCodes) addEdge(d, own, cited);
    }
  });

  const duplicate_reports = [];
  const citation_cycles = [];
  for (const [deskCode, d] of desks) {
    for (const [reportCode, pidSet] of d.membership) {
      if (pidSet.size >= 2) {
        duplicate_reports.push({ deskCode, reportCode, policies: [...pidSet].sort() });
      }
    }
    const adjSorted = new Map();
    for (const [node, tos] of d.adj) adjSorted.set(node, [...tos].sort());
    for (const cycle of enumerateSimpleCycles(adjSorted)) {
      citation_cycles.push({ deskCode, cycle });
    }
  }
  duplicate_reports.sort((a, b) =>
    a.deskCode < b.deskCode ? -1 : a.deskCode > b.deskCode ? 1 : a.reportCode < b.reportCode ? -1 : a.reportCode > b.reportCode ? 1 : 0);
  citation_cycles.sort((a, b) =>
    a.deskCode < b.deskCode ? -1 : a.deskCode > b.deskCode ? 1 : compareStringArrays(a.cycle, b.cycle));
  return { duplicate_reports, citation_cycles };
}

export function cleanResearchPolicies(val) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0, tiers: 0 };
  const config = cleanNode(val, removed);
  const policies = Array.isArray(val && val.policies) ? val.policies : [];
  const { duplicate_reports, citation_cycles } = computeReportTopology(policies);
  return { ok: true, config, removed, duplicate_reports, citation_cycles };
}


/* =========================================================================
 * 6. 机构端分包清单审计：递归遍历、断链/越界、多摘要 SRI、孤儿、模块环
 * ========================================================================= */

function walkFiles(root) {
  const out = [];
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop();
    let entries;
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const e of entries) {
      const full = join(dir, e.name);
      if (e.isDirectory()) stack.push(full);
      else if (e.isFile()) out.push(full);
    }
  }
  return out;
}

function normalizeRelPath(p) {
  const parts = [];
  for (const part of String(p).replace(/\\/g, '/').split('/')) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (parts.length && parts[parts.length - 1] !== '..') parts.pop();
      else parts.push('..');
    } else {
      parts.push(part);
    }
  }
  return parts.join('/');
}

/** 清单路径 -> 根内绝对路径；非法/越界返回 null。 */
function resolveManifestPath(root, p) {
  if (typeof p !== 'string' || p === '') return null;
  if (HEADER_CTRL_RE.test(p)) return null;
  if (p.includes('\\')) return null;
  let resolved;
  try {
    resolved = resolve(root, p);
  } catch {
    return null;
  }
  const r = resolve(root);
  if (resolved !== r && !resolved.startsWith(r + sep)) return null;
  return resolved;
}

const SRI_LENGTHS = { sha256: 32, sha384: 48, sha512: 64 };

/** 校验空白分隔的多摘要声明；返回 null 表示任一强摘要通过，否则返回归类原因。 */
function verifyIntegrity(buf, integrity) {
  if (typeof integrity !== 'string' || integrity.trim() === '') return 'missing';
  const tokens = integrity.trim().split(/\s+/);
  let reason = 'malformed';
  for (const token of tokens) {
    const m = /^(sha256|sha384|sha512)-(.+)$/.exec(token);
    if (!m) {
      const dash = token.indexOf('-');
      const alg = dash === -1 ? token : token.slice(0, dash);
      reason = Object.prototype.hasOwnProperty.call(SRI_LENGTHS, alg) ? 'malformed' : 'weak_algorithm';
      continue;
    }
    const alg = m[1];
    const b64 = m[2];
    if (!/^[A-Za-z0-9+/]+={0,2}$/.test(b64)) { reason = 'malformed'; continue; }
    let raw;
    try {
      raw = Buffer.from(b64, 'base64');
    } catch {
      reason = 'malformed';
      continue;
    }
    if (raw.length !== SRI_LENGTHS[alg] || raw.toString('base64') !== b64) {
      reason = 'malformed'; // 字节长度或标准 base64 不匹配
      continue;
    }
    const actual = createHash(alg).update(buf).digest('base64');
    if (actual === b64) return null; // 任一摘要命中即通过
    reason = 'mismatch';
  }
  return reason;
}

function collectModuleCycles(manifest) {
  const chunks = manifest && manifest.chunks && typeof manifest.chunks === 'object' ? manifest.chunks : {};
  const fileToId = new Map();
  for (const [id, spec] of Object.entries(chunks)) {
    if (spec && typeof spec === 'object' && typeof spec.file === 'string') {
      fileToId.set(normalizeRelPath(spec.file), id);
    }
  }
  const adj = new Map();
  const ensure = (n) => { if (!adj.has(n)) adj.set(n, new Set()); };
  for (const [id, spec] of Object.entries(chunks)) {
    ensure(id);
    const imports = spec && Array.isArray(spec.imports) ? spec.imports : [];
    for (const imp of imports) {
      if (typeof imp !== 'string' || imp === '') continue;
      const node = Object.prototype.hasOwnProperty.call(chunks, imp)
        ? imp
        : (fileToId.get(normalizeRelPath(imp)) || imp);
      ensure(id);
      ensure(node);
      adj.get(id).add(node);
    }
  }
  const adjSorted = new Map();
  for (const [n, tos] of adj) adjSorted.set(n, [...tos].sort());
  return enumerateSimpleCycles(adjSorted);
}

/* =========================================================================
 * 7. SourceMap v3 解析与凭据逆向定位
 * ========================================================================= */

const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_INDEX = new Map();
for (let i = 0; i < VLQ_ALPHABET.length; i++) VLQ_INDEX.set(VLQ_ALPHABET[i], i);

function decodeVlqSegment(seg) {
  const values = [];
  let pos = 0;
  while (pos < seg.length) {
    let digit = VLQ_INDEX.get(seg[pos++]);
    if (digit === undefined) throw new Error('bad vlq');
    let value = digit & 31;
    let shift = 5;
    while (digit & 32) {
      if (pos >= seg.length) throw new Error('truncated vlq');
      digit = VLQ_INDEX.get(seg[pos++]);
      if (digit === undefined) throw new Error('bad vlq');
      value += (digit & 31) * Math.pow(2, shift);
      shift += 5;
    }
    values.push(value & 1 ? -(value >> 1) : value >> 1);
  }
  return values;
}

/** 解码 mappings；跨段/跨行累计状态，负偏移原样保留，坏行隔离（回滚该行状态）。 */
function decodeMappings(mappings) {
  const byLine = new Map();
  const st = { srcIdx: 0, origLine: 0, origCol: 0, nameIdx: 0 };
  const lines = String(mappings || '').split(';');
  for (let li = 0; li < lines.length; li++) {
    const line = lines[li];
    if (!line) continue;
    const snapshot = { ...st };
    let genCol = 0;
    const segs = [];
    let bad = false;
    for (const seg of line.split(',')) {
      if (!seg) continue;
      try {
        const v = decodeVlqSegment(seg);
        if (v.length < 1) continue;
        genCol += v[0];
        const rec = { gc: genCol };
        if (v.length >= 4) {
          st.srcIdx += v[1];
          st.origLine += v[2];
          st.origCol += v[3];
          rec.si = st.srcIdx;
          rec.ol = st.origLine;
          rec.oc = st.origCol;
          if (v.length >= 5) st.nameIdx += v[4];
        }
        segs.push(rec);
      } catch {
        bad = true; // 局部坏行隔离：跳过本行并回滚累计状态，不影响其余行
        Object.assign(st, snapshot);
        break;
      }
    }
    if (!bad && segs.length) byLine.set(li, segs);
  }
  return byLine;
}

function mapPositionInLine(byLine, line1, col1) {
  const segs = byLine.get(line1 - 1);
  if (!segs) return null;
  const target = col1 - 1;
  let lo = 0;
  let hi = segs.length - 1;
  let ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (segs[mid].gc <= target) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  for (let k = ans; k >= 0; k--) {
    if (segs[k].si !== undefined) return segs[k];
  }
  return null;
}

function parseDataUriMap(url) {
  const comma = url.indexOf(',');
  if (comma === -1) return null;
  const meta = url.slice(5, comma);
  const payload = url.slice(comma + 1);
  let text;
  if (/;base64(?:;|$)/i.test(meta) || /^base64$/i.test(meta)) {
    try {
      text = Buffer.from(payload.replace(/\s+/g, ''), 'base64').toString('utf8');
    } catch {
      return null;
    }
  } else {
    try {
      text = decodeURIComponent(payload);
    } catch {
      text = payload;
    }
  }
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function normalizeMapObject(map, baseDir, root, seen) {
  if (!map || typeof map !== 'object') return null;
  if (map.version === 3 && Array.isArray(map.sections)) {
    const sections = [];
    for (const sec of map.sections) {
      if (!sec || typeof sec !== 'object') continue;
      const offset = sec.offset && typeof sec.offset === 'object'
        ? { line: Number(sec.offset.line) || 0, column: Number(sec.offset.column) || 0 }
        : { line: 0, column: 0 };
      let resolver = null;
      if (sec.map && typeof sec.map === 'object') {
        resolver = normalizeMapObject(sec.map, baseDir, root, seen);
      } else if (typeof sec.url === 'string') {
        resolver = loadMapUrl(sec.url, baseDir, root, seen);
      }
      if (resolver) sections.push({ offset, resolver });
    }
    return { kind: 'index', sections };
  }
  if (typeof map.mappings === 'string' || Array.isArray(map.sources)) {
    return { kind: 'raw', map, byLine: decodeMappings(map.mappings) };
  }
  return null;
}

function loadMapUrl(u, baseDir, root, seen) {
  if (typeof u !== 'string' || u === '') return null;
  if (u.startsWith('data:')) {
    const map = parseDataUriMap(u);
    return map ? normalizeMapObject(map, baseDir, root, seen) : null;
  }
  let file = u;
  if (/^file:\/\//i.test(u)) {
    try { file = fileURLToPath(u); } catch { return null; }
  } else if (/^https?:\/\//i.test(u)) {
    return null; // 离线审计不抓取远程映射
  } else {
    file = u.split(/[?#]/)[0];
    file = file.startsWith('/') ? join(root, file) : resolve(baseDir || root, file);
  }
  if (seen.has(file)) return null; // 循环保护
  seen.add(file);
  let text;
  try {
    text = readFileSync(file, 'utf8');
  } catch {
    return null;
  }
  let map;
  try {
    map = JSON.parse(text);
  } catch {
    return null;
  }
  return normalizeMapObject(map, dirname(file), root, seen);
}

/** 取脚本中末条可解析的 sourceMappingURL 指令对应的映射。 */
function findLastSourceMap(content, scriptDir, root) {
  const urls = [];
  const lineRe = /\/(?:\/|\*)\s*[#@]?\s*sourceMappingURL\s*=\s*(\S+)/gi;
  let m;
  while ((m = lineRe.exec(content)) !== null) {
    let u = m[1];
    u = u.replace(/\*\/$/, '').replace(/^['"]|['"]$/g, '').trim();
    if (u) urls.push(u);
  }
  const seen = new Set();
  for (let i = urls.length - 1; i >= 0; i--) {
    const info = loadMapUrl(urls[i], scriptDir, root, seen);
    if (info) return info;
  }
  return null;
}

function queryMap(info, line1, col1) {
  if (!info) return null;
  if (info.kind === 'raw') {
    const seg = mapPositionInLine(info.byLine, line1, col1);
    return seg ? { map: info.map, seg } : null;
  }
  let chosen = null;
  const gl0 = line1 - 1;
  const gc0 = col1 - 1;
  for (const sec of info.sections) {
    const o = sec.offset;
    if (gl0 > o.line || (gl0 === o.line && gc0 >= o.column)) chosen = sec;
    else break;
  }
  if (!chosen) return null;
  const localLine = gl0 - chosen.offset.line + 1;
  const localCol = gl0 === chosen.offset.line ? gc0 - chosen.offset.column + 1 : col1;
  return queryMap(chosen.resolver, localLine, localCol);
}

function joinSourceRoot(sourceRoot, source) {
  if (source == null) return null;
  const name = String(source);
  if (/^[a-z][a-z0-9+.-]*:/i.test(name) || name.startsWith('//')) return name;
  const base = typeof sourceRoot === 'string' && sourceRoot ? sourceRoot : '';
  const joined = base ? base.replace(/\/+$/, '') + '/' + name : name;
  const absolute = joined.startsWith('/');
  const parts = [];
  for (const part of joined.split('/')) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (parts.length && parts[parts.length - 1] !== '..') parts.pop();
      else if (!absolute) parts.push('..');
    } else {
      parts.push(part);
    }
  }
  return (absolute ? '/' : '') + parts.join('/');
}

function verifySourceContent(content, sourceLine1, sourceCol1, token) {
  if (typeof content !== 'string') return false;
  const lines = content.split(/\r\n|\n|\r/);
  const line = lines[sourceLine1 - 1];
  if (line === undefined) return false;
  const oc = sourceCol1 - 1;
  if (line.slice(oc, oc + token.length) === token) return true;
  const idx = line.indexOf(token);
  return idx !== -1 && idx <= oc && oc <= idx + token.length;
}

function lineColAt(content, index, starts) {
  let lo = 0;
  let hi = starts.length - 1;
  let k = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (starts[mid] <= index) { k = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return { line: k + 1, column: index - starts[k] + 1 };
}

const CRED_TOKEN_RE = /RES_TOK_[A-Z0-9]{16,}/g;
const SCRIPT_RE = /\.(mjs|cjs|js)$/i;

function locateCredentialLeaks(root, allFiles, readBuf) {
  const locations = [];
  const scriptFiles = allFiles
    .filter((f) => SCRIPT_RE.test(f))
    .map((f) => ({ full: f, rel: relative(root, f).split(sep).join('/') }))
    .sort((a, b) => (a.rel < b.rel ? -1 : a.rel > b.rel ? 1 : 0));
  for (const { full, rel } of scriptFiles) {
    let content;
    try {
      content = readBuf(full).toString('utf8');
    } catch {
      continue;
    }
    if (!content.includes('RES_TOK_')) continue;
    CRED_TOKEN_RE.lastIndex = 0;
    const matches = [];
    let m;
    while ((m = CRED_TOKEN_RE.exec(content)) !== null) {
      matches.push({ token: m[0], index: m.index });
      if (m.index === CRED_TOKEN_RE.lastIndex) CRED_TOKEN_RE.lastIndex++;
    }
    if (!matches.length) continue;
    const starts = [0];
    for (let i = 0; i < content.length; i++) if (content[i] === '\n') starts.push(i + 1);
    const mapInfo = findLastSourceMap(content, dirname(full), root);
    for (const hit of matches) {
      const { line, column } = lineColAt(content, hit.index, starts);
      const rec = {
        file: rel,
        line,
        column,
        source: null,
        source_line: null,
        source_column: null,
        confirmed: false,
      };
      const q = mapInfo ? queryMap(mapInfo, line, column) : null;
      if (q && q.seg.si !== undefined) {
        const map = q.map;
        const sourceName = Array.isArray(map.sources) ? map.sources[q.seg.si] : null;
        rec.source = joinSourceRoot(map.sourceRoot, sourceName);
        rec.source_line = q.seg.ol + 1;
        rec.source_column = q.seg.oc + 1;
        const sourcesContent = Array.isArray(map.sourcesContent) ? map.sourcesContent[q.seg.si] : undefined;
        rec.confirmed = verifySourceContent(sourcesContent, rec.source_line, rec.source_column, hit.token);
      }
      locations.push(rec);
    }
  }
  return locations;
}

export function auditPortalDist(dir) {
  const root = resolve(dir);
  const manifestPath = join(root, 'research-portal-manifest.json');
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  const chunks = manifest && manifest.chunks && typeof manifest.chunks === 'object' ? manifest.chunks : {};

  const allFiles = walkFiles(root);
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set(['research-portal-manifest.json']);
  const chunkFilesToHash = [];
  const readCache = new Map();
  const readBuf = (f) => {
    let buf = readCache.get(f);
    if (buf === undefined) {
      buf = readFileSync(f);
      readCache.set(f, buf);
    }
    return buf;
  };

  const noteRef = (chunkId, rawPath) => {
    const resolved = resolveManifestPath(root, rawPath);
    if (resolved === null || !existsSync(resolved)) {
      broken_refs.push({ chunk: chunkId, path: rawPath });
      return null; // 缺失/越界仅记断链，不进入 SRI
    }
    referenced.add(normalizeRelPath(rawPath));
    return resolved;
  };

  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || typeof spec !== 'object') continue;
    if (typeof spec.file === 'string') {
      const resolvedFile = noteRef(id, spec.file);
      if (resolvedFile) chunkFilesToHash.push({ id, path: spec.file, full: resolvedFile, integrity: spec.integrity });
    }
    const assets = Array.isArray(spec.assets) ? spec.assets : (typeof spec.asset === 'string' ? [spec.asset] : []);
    for (const asset of assets) {
      const p = typeof asset === 'string' ? asset : (asset && (asset.path || asset.file || asset.src || asset.url));
      if (typeof p === 'string') noteRef(id, p);
    }
  }

  for (const item of chunkFilesToHash) {
    let buf;
    try {
      buf = readBuf(item.full);
    } catch {
      broken_refs.push({ chunk: item.id, path: item.path });
      continue;
    }
    const reason = verifyIntegrity(buf, item.integrity);
    if (reason) sri_issues.push({ chunk: item.id, path: item.path, reason });
  }

  const orphan_assets = [];
  for (const full of allFiles) {
    const rel = relative(root, full).split(sep).join('/');
    if (rel === 'research-portal-manifest.json') continue; // 清单本身
    if (rel.endsWith('.map')) continue; // 源映射文件不报孤儿
    if (referenced.has(normalizeRelPath(rel))) continue;
    orphan_assets.push(rel);
  }
  orphan_assets.sort();

  const module_cycles = collectModuleCycles(manifest);
  const credential_locations = locateCredentialLeaks(root, allFiles, readBuf);

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanResearchPolicies(src);
  const a = auditPortalDist(dir);
  return {
    ok: true, policies: (c.config.policies || []).length, removed: c.removed,
    duplicate_reports: c.duplicate_reports.length, citation_cycles: c.citation_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanResearchPolicies(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditPortalDist(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node resguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
