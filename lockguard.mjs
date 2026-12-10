import { createHash } from 'node:crypto';
import { lstatSync, readdirSync, readFileSync } from 'node:fs';
import { join, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ================================================================== */
/* 通用小工具                                                          */
/* ================================================================== */

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const CONTROL_RE = /[\x00-\x1f\x7f]/;
const FORMAT_RE = /\p{Cf}/u;
const WS_OR_BS_RE = /[\s\\]/;

function compareTuples(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return a.length - b.length;
}

function tryDecodeURIComponent(s) {
  try {
    return decodeURIComponent(s);
  } catch {
    return null;
  }
}

/* 多轮 decodeURIComponent 至不动点；超过 48 轮视为异常 */
function decodeToFixpoint(path) {
  let cur = path;
  for (let i = 0; i < 48; i++) {
    const next = tryDecodeURIComponent(cur);
    if (next === null) return null;
    if (next === cur) return cur;
    cur = next;
  }
  const next = tryDecodeURIComponent(cur);
  if (next === null || next !== cur) return null;
  return cur;
}

/* ================================================================== */
/* 端点校验：站内根相对路径 + 安全公网 https                           */
/* ================================================================== */

const BLOCKED_IPV4 = (a, b, c) => {
  if (a === 0 || a === 10 || a === 127 || a >= 224) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return true;
  if (a === 192 && b === 168) return true;
  if (a === 198 && (b === 18 || b === 19)) return true;
  if (a === 198 && b === 51 && c === 100) return true;
  if (a === 203 && b === 0 && c === 113) return true;
  return false;
};

function isPublicIpv4(a, b, c, d) {
  if (a > 255 || b > 255 || c > 255 || d > 255) return false;
  return !BLOCKED_IPV4(a, b, c);
}

/* 标准无前导零四段十进制；返回 [a,b,c,d] 或 null */
function parseStrictIpv4(host) {
  if (!/^[0-9.]+$/.test(host)) return null;
  const parts = host.split('.');
  if (parts.length !== 4) return null;
  const nums = [];
  for (const p of parts) {
    if (!/^(0|[1-9][0-9]{0,2})$/.test(p)) return null;
    const n = Number(p);
    if (n > 255) return null;
    nums.push(n);
  }
  return nums;
}

/* 解析 IPv6 为 8 个 16 位组；失败返回 null */
function parseIpv6Groups(str) {
  if (typeof str !== 'string' || str.length === 0) return null;
  if (str.includes('%')) return null;
  if (str.split('::').length > 2) return null;
  const hasComp = str.includes('::');
  const headStr = hasComp ? str.slice(0, str.indexOf('::')) : str;
  const tailStr = hasComp ? str.slice(str.indexOf('::') + 2) : null;
  const parsePart = (s) => {
    if (s === '') return [];
    const toks = s.split(':');
    const out = [];
    for (let i = 0; i < toks.length; i++) {
      const t = toks[i];
      if (t.includes('.')) {
        if (i !== toks.length - 1) return null;
        const quad = parseStrictIpv4(t);
        if (!quad) return null;
        out.push((quad[0] << 8) | quad[1], (quad[2] << 8) | quad[3]);
      } else {
        if (!/^[0-9A-Fa-f]{1,4}$/.test(t)) return null;
        out.push(parseInt(t, 16));
      }
    }
    return out;
  };
  const head = parsePart(headStr);
  if (head === null) return null;
  if (tailStr === null) {
    return head.length === 8 ? head : null;
  }
  const tail = parsePart(tailStr);
  if (tail === null) return null;
  const fill = 8 - head.length - tail.length;
  if (fill < 1) return null;
  return [...head, ...new Array(fill).fill(0), ...tail];
}

function isPublicIpv6(g) {
  /* ::/96（含 :: 与 ::1） */
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) return false;
  /* ::ffff:0:0/96 IPv4 映射：校验嵌入 IPv4 */
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
    return isPublicIpv4(g[6] >> 8, g[6] & 255, g[7] >> 8, g[7] & 255);
  }
  /* NAT64 64:ff9b::/96：校验嵌入 IPv4 */
  if (g[0] === 0x64 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return isPublicIpv4(g[6] >> 8, g[6] & 255, g[7] >> 8, g[7] & 255);
  }
  /* NAT64 本地使用前缀 64:ff9b:1::/48 一律拒绝 */
  if (g[0] === 0x64 && g[1] === 0xff9b && g[2] === 1) return false;
  /* 6to4 2002::/16：校验嵌入 IPv4 */
  if (g[0] === 0x2002) {
    return isPublicIpv4(g[1] >> 8, g[1] & 255, g[2] >> 8, g[2] & 255);
  }
  /* Teredo 2001:0000::/32：服务端与取反客户端 IPv4 均须公网 */
  if (g[0] === 0x2001 && g[1] === 0) {
    const c6 = ~g[6] & 0xffff;
    const c7 = ~g[7] & 0xffff;
    return (
      isPublicIpv4(g[2] >> 8, g[2] & 255, g[3] >> 8, g[3] & 255) &&
      isPublicIpv4(c6 >> 8, c6 & 255, c7 >> 8, c7 & 255)
    );
  }
  /* 文档段 2001:db8::/32 */
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false;
  /* 基准段 2001:2::/48 */
  if (g[0] === 0x2001 && g[1] === 0x2 && g[2] === 0) return false;
  /* ULA fc00::/7 */
  if ((g[0] & 0xfe00) === 0xfc00) return false;
  /* 链路本地 fe80::/10 */
  if ((g[0] & 0xffc0) === 0xfe80) return false;
  /* 组播 ff00::/8 */
  if ((g[0] & 0xff00) === 0xff00) return false;
  /* 仅接受全球单播 2000::/3 */
  if ((g[0] & 0xe000) !== 0x2000) return false;
  return true;
}

const RESERVED_HOST_SUFFIXES = [
  'localhost',
  'local',
  'internal',
  'lan',
  'test',
  'invalid',
  'home.arpa',
  'onion',
];

function isValidPublicHostname(host) {
  if (!host || host.length > 253) return false;
  const lower = host.toLowerCase();
  const labels = lower.split('.');
  if (labels.length < 2) return false;
  for (const label of labels) {
    if (!/^[a-z0-9]([a-z0-9-]*[a-z0-9])?$/.test(label)) return false;
    if (label.length > 63) return false;
    if (/^0x[0-9a-f]+$/i.test(label)) return false;
  }
  for (const suf of RESERVED_HOST_SUFFIXES) {
    if (lower === suf || lower.endsWith('.' + suf)) return false;
  }
  return true;
}

function splitHostPort(authority) {
  if (authority.startsWith('[')) {
    const close = authority.indexOf(']');
    if (close === -1) return null;
    const host = authority.slice(1, close);
    const rest = authority.slice(close + 1);
    if (rest !== '') {
      if (!/^:[0-9]+$/.test(rest)) return null;
      if (Number(rest.slice(1)) > 65535) return null;
    }
    return { host, isV6: true };
  }
  const colons = authority.split(':').length - 1;
  if (colons > 1) return null;
  if (colons === 1) {
    const idx = authority.lastIndexOf(':');
    const host = authority.slice(0, idx);
    const port = authority.slice(idx + 1);
    if (!/^[0-9]+$/.test(port) || Number(port) > 65535) return null;
    return { host, isV6: false };
  }
  return { host: authority, isV6: false };
}

/* 多层编码路径穿越校验（用于 URL 路径段，不含 ?query 与 #hash） */
function isSafeUrlPath(path, rejectDoubleSlash) {
  if (path === '') return true;
  if (/%(?![0-9A-Fa-f]{2})/.test(path)) return false;
  const decoded = decodeToFixpoint(path);
  if (decoded === null) return false;
  if (rejectDoubleSlash && decoded.includes('//')) return false;
  if (CONTROL_RE.test(decoded) || FORMAT_RE.test(decoded)) return false;
  if (decoded.includes('\\')) return false;
  for (const seg of decoded.split('/')) {
    if (seg === '.' || seg === '..') return false;
  }
  return true;
}

function isSafeRootRelativePath(url) {
  if (typeof url !== 'string' || url.length === 0) return false;
  if (!url.startsWith('/') || url.startsWith('//')) return false;
  if (WS_OR_BS_RE.test(url)) return false;
  if (CONTROL_RE.test(url) || FORMAT_RE.test(url)) return false;
  const cut = url.search(/[?#]/);
  const path = cut === -1 ? url : url.slice(0, cut);
  return isSafeUrlPath(path, true);
}

function isSafePublicHttpsUrl(url) {
  if (typeof url !== 'string' || url.length === 0) return false;
  if (!/^https:\/\//i.test(url)) return false;
  if (WS_OR_BS_RE.test(url)) return false;
  if (CONTROL_RE.test(url) || FORMAT_RE.test(url)) return false;
  if (url.includes('*')) return false;
  const rest = url.replace(/^https:\/\//i, '');
  const m = /^([^/?#]*)([^?#]*)[\s\S]*$/.exec(rest);
  const authority = m[1];
  const path = m[2];
  if (!authority || authority.includes('@')) return false;
  const hp = splitHostPort(authority);
  if (!hp || !hp.host) return false;
  if (hp.isV6) {
    const groups = parseIpv6Groups(hp.host);
    if (!groups || !isPublicIpv6(groups)) return false;
  } else if (/^[0-9.]+$/.test(hp.host)) {
    const quad = parseStrictIpv4(hp.host);
    if (!quad || !isPublicIpv4(quad[0], quad[1], quad[2], quad[3])) return false;
  } else {
    if (!isValidPublicHostname(hp.host)) return false;
  }
  return isSafeUrlPath(path, false);
}

function isSafeEndpoint(value, allowRootRelative) {
  if (typeof value !== 'string') return false;
  if (/^https:\/\//i.test(value)) return isSafePublicHttpsUrl(value);
  if (allowRootRelative && value.startsWith('/')) return isSafeRootRelativePath(value);
  return false;
}

/* ================================================================== */
/* HTML 富文本净化                                                     */
/* ================================================================== */

const NAMED_ENTITIES = {
  amp: '&', AMP: '&', lt: '<', LT: '<', gt: '>', GT: '>', quot: '"', QUOT: '"', apos: "'",
  nbsp: '\u00a0', Tab: '\t', NewLine: '\n',
  colon: ':', semi: ';', sol: '/', bsol: '\\', equals: '=', num: '#', Dollar: '$',
  percnt: '%', ast: '*', plus: '+', comma: ',', period: '.', hyphen: '-', lpar: '(',
  rpar: ')', lcub: '{', rcub: '}', lsqb: '[', rsqb: ']', excl: '!', quest: '?',
  commat: '@', lowbar: '_', grave: '`', verbar: '|', vert: '|',
  copy: '©', COPY: '©', reg: '®', REG: '®', trade: '™', hellip: '…',
  mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”',
  laquo: '«', raquo: '»', times: '×', divide: '÷', plusmn: '±', deg: '°',
  micro: 'µ', para: '¶', sect: '§', middot: '·', bull: '•', dagger: '†',
  Dagger: '‡', permil: '‰', prime: '′', Prime: '″', euro: '€', pound: '£',
  yen: '¥', cent: '¢', curren: '¤', brvbar: '¦', uml: '¨', ordf: 'ª', ordm: 'º',
  iexcl: '¡', iquest: '¿', szlig: 'ß',
  agrave: 'à', aacute: 'á', acirc: 'â', atilde: 'ã', auml: 'ä', aring: 'å',
  aelig: 'æ', ccedil: 'ç', egrave: 'è', eacute: 'é', ecirc: 'ê', euml: 'ë',
  igrave: 'ì', iacute: 'í', icirc: 'î', iuml: 'ï', eth: 'ð', ntilde: 'ñ',
  ograve: 'ò', oacute: 'ó', ocirc: 'ô', otilde: 'õ', ouml: 'ö', oslash: 'ø',
  ugrave: 'ù', uacute: 'ú', ucirc: 'û', uuml: 'ü', yacute: 'ý', thorn: 'þ', yuml: 'ÿ',
  Agrave: 'À', Aacute: 'Á', Acirc: 'Â', Atilde: 'Ã', Auml: 'Ä', Aring: 'Å',
  AElig: 'Æ', Ccedil: 'Ç', Egrave: 'È', Eacute: 'É', Ecirc: 'Ê', Euml: 'Ë',
  Igrave: 'Ì', Iacute: 'Í', Icirc: 'Î', Iuml: 'Ï', ETH: 'Ð', Ntilde: 'Ñ',
  Ograve: 'Ò', Oacute: 'Ó', Ocirc: 'Ô', Otilde: 'Õ', Ouml: 'Ö', Oslash: 'Ø',
  Ugrave: 'Ù', Uacute: 'Ú', Ucirc: 'Û', Uuml: 'Ü', Yacute: 'Ý', THORN: 'Þ',
  alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', epsilon: 'ε', theta: 'θ',
  lambda: 'λ', mu: 'μ', pi: 'π', sigma: 'σ', phi: 'φ', omega: 'ω',
  Alpha: 'Α', Beta: 'Β', Gamma: 'Γ', Delta: 'Δ', Lambda: 'Λ', Pi: 'Π',
  Sigma: 'Σ', Phi: 'Φ', Omega: 'Ω',
  larr: '←', uarr: '↑', rarr: '→', darr: '↓', harr: '↔',
};

function decodeHtmlEntities(s) {
  if (!s.includes('&')) return s;
  return s.replace(/&(#(?:[xX][0-9a-fA-F]+|[0-9]+);?|[a-zA-Z][a-zA-Z0-9]*;)/g, (whole, body) => {
    if (body[0] === '#') {
      const core = body.endsWith(';') ? body.slice(1, -1) : body.slice(1);
      let cp;
      if (core[0] === 'x' || core[0] === 'X') cp = parseInt(core.slice(1), 16);
      else cp = parseInt(core, 10);
      if (!Number.isFinite(cp) || cp <= 0 || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) {
        cp = 0xfffd;
      }
      return String.fromCodePoint(cp);
    }
    const name = body.slice(0, -1);
    return Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, name) ? NAMED_ENTITIES[name] : whole;
  });
}

const DANGEROUS_TAGS = new Set([
  'applet', 'audio', 'base', 'button', 'embed', 'form', 'frame', 'frameset', 'iframe',
  'input', 'link', 'math', 'meta', 'noembed', 'noframes', 'noscript', 'object', 'option',
  'plaintext', 'script', 'select', 'style', 'svg', 'template', 'textarea', 'title',
  'video', 'xmp',
]);

const WHITELIST_TAGS = new Set([
  'a', 'b', 'blockquote', 'br', 'caption', 'code', 'dd', 'div', 'dl', 'dt', 'em',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'li', 'ol', 'p', 'pre',
  's', 'small', 'span', 'strong', 'sub', 'sup', 'table', 'tbody', 'td', 'th',
  'thead', 'tfoot', 'tr', 'u', 'ul',
]);

const VOID_TAGS = new Set(['br', 'hr', 'img']);

const WHITELIST_ATTRS = new Set([
  'alt', 'aria-label', 'class', 'colspan', 'dir', 'height', 'id', 'lang', 'role',
  'rowspan', 'scope', 'title', 'width',
]);

/* 解析起始标签；返回 { name, attrs, selfClosing, end } 或 null（未闭合） */
function parseStartTag(s, lt) {
  let i = lt + 1;
  const m = /^[a-zA-Z][a-zA-Z0-9]*/.exec(s.slice(i, i + 64));
  if (!m) return null;
  const name = m[0];
  i += name.length;
  const attrs = [];
  const n = s.length;
  while (i < n) {
    while (i < n && /[\t\n\f\r ]/.test(s[i])) i++;
    if (i >= n) return null;
    const c = s[i];
    if (c === '>') return { name, attrs, selfClosing: false, end: i + 1 };
    if (c === '/' && s[i + 1] === '>') return { name, attrs, selfClosing: true, end: i + 2 };
    if (c === '/') { i++; continue; }
    let j = i;
    while (j < n && !/[\t\n\f\r />=]/.test(s[j])) j++;
    const aname = s.slice(i, j);
    i = j;
    while (i < n && /[\t\n\f\r ]/.test(s[i])) i++;
    let aval = '';
    if (s[i] === '=') {
      i++;
      while (i < n && /[\t\n\f\r ]/.test(s[i])) i++;
      const q = s[i];
      if (q === '"' || q === "'") {
        const close = s.indexOf(q, i + 1);
        if (close === -1) return null;
        aval = s.slice(i + 1, close);
        i = close + 1;
      } else {
        let k = i;
        while (k < n && !/[\t\n\f\r >]/.test(s[k])) k++;
        aval = s.slice(i, k);
        i = k;
      }
    }
    if (aname) attrs.push([aname, aval]);
  }
  return null;
}

/* 原文扫描危险标签的匹配闭合（实体伪装闭合不算数），返回子树结束位置 */
function findDangerousEnd(s, pos, name) {
  let depth = 1;
  const re = new RegExp('</?' + name + '(?=[\\s/>])', 'gi');
  re.lastIndex = pos;
  let m;
  while ((m = re.exec(s)) !== null) {
    if (m[0][1] === '/') {
      const gt = s.indexOf('>', m.index);
      const end = gt === -1 ? s.length : gt + 1;
      depth--;
      if (depth === 0) return end;
      re.lastIndex = end;
    } else {
      const tag = parseStartTag(s, m.index);
      const end = tag ? tag.end : m.index + m[0].length;
      depth++;
      re.lastIndex = end;
    }
  }
  return s.length;
}

/* 单轮结构剥离：注释/CDATA/声明/处理指令、危险标签子树、非白名单标签 */
function stripHtmlRound(s) {
  let out = '';
  let i = 0;
  const n = s.length;
  while (i < n) {
    const lt = s.indexOf('<', i);
    if (lt === -1) {
      out += s.slice(i);
      break;
    }
    out += s.slice(i, lt);
    const c = s[lt + 1];
    if (c === '!') {
      if (s.startsWith('<!--', lt)) {
        if (s.startsWith('<!-->', lt)) { i = lt + 5; continue; }
        if (s.startsWith('<!--->', lt)) { i = lt + 6; continue; }
        const end = s.indexOf('-->', lt + 4);
        i = end === -1 ? n : end + 3;
        continue;
      }
      if (s.startsWith('<![CDATA[', lt)) {
        const end = s.indexOf(']]>', lt + 9);
        i = end === -1 ? n : end + 3;
        continue;
      }
      const gt = s.indexOf('>', lt + 2);
      i = gt === -1 ? n : gt + 1;
      continue;
    }
    if (c === '?') {
      const gt = s.indexOf('>', lt + 2);
      i = gt === -1 ? n : gt + 1;
      continue;
    }
    if (c === '/') {
      const m = /^<\/([a-zA-Z][a-zA-Z0-9]*)/.exec(s.slice(lt, lt + 48));
      if (!m) {
        const gt = s.indexOf('>', lt + 2);
        i = gt === -1 ? n : gt + 1;
        continue;
      }
      const name = m[1].toLowerCase();
      const gt = s.indexOf('>', lt + m[0].length);
      const end = gt === -1 ? n : gt + 1;
      if (DANGEROUS_TAGS.has(name) || !WHITELIST_TAGS.has(name)) {
        i = end;
        continue;
      }
      out += s.slice(lt, end);
      i = end;
      continue;
    }
    if (c !== undefined && /[a-zA-Z]/.test(c)) {
      const tag = parseStartTag(s, lt);
      if (!tag) {
        out += '<';
        i = lt + 1;
        continue;
      }
      const name = tag.name.toLowerCase();
      if (DANGEROUS_TAGS.has(name)) {
        i = findDangerousEnd(s, tag.end, name);
        continue;
      }
      if (!WHITELIST_TAGS.has(name)) {
        i = tag.end;
        continue;
      }
      out += s.slice(lt, tag.end);
      i = tag.end;
      continue;
    }
    out += '<';
    i = lt + 1;
  }
  return out;
}

const escapeTextNode = (s) =>
  s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const escapeAttrValue = (s) => escapeTextNode(s).replace(/"/g, '&quot;');

function filterAttr(tagName, attrName, attrValue) {
  if (CONTROL_RE.test(attrValue)) return false;
  if (WHITELIST_ATTRS.has(attrName)) return true;
  if (tagName === 'a' && attrName === 'href') {
    return (
      /^#[\w.-]+$/.test(attrValue) ||
      isSafeRootRelativePath(attrValue) ||
      isSafePublicHttpsUrl(attrValue)
    );
  }
  if (tagName === 'img' && attrName === 'src') {
    return isSafeRootRelativePath(attrValue) || isSafePublicHttpsUrl(attrValue);
  }
  return false;
}

/* 最终输出：白名单标签 + 白名单属性 + 文本转义 + 自动闭合 */
function emitHtml(s) {
  let out = '';
  const stack = [];
  let i = 0;
  const n = s.length;
  while (i < n) {
    const lt = s.indexOf('<', i);
    if (lt === -1) {
      out += escapeTextNode(s.slice(i));
      break;
    }
    out += escapeTextNode(s.slice(i, lt));
    const c = s[lt + 1];
    if (c === '/') {
      const m = /^<\/([a-zA-Z][a-zA-Z0-9]*)\s*>/.exec(s.slice(lt, lt + 48));
      if (!m) {
        out += '&lt;';
        i = lt + 1;
        continue;
      }
      const name = m[1].toLowerCase();
      if (WHITELIST_TAGS.has(name) && !VOID_TAGS.has(name)) {
        const idx = stack.lastIndexOf(name);
        if (idx !== -1) {
          while (stack.length > idx) out += '</' + stack.pop() + '>';
        }
      }
      i = lt + m[0].length;
      continue;
    }
    if (c !== undefined && /[a-zA-Z]/.test(c)) {
      const tag = parseStartTag(s, lt);
      if (!tag) {
        out += '&lt;';
        i = lt + 1;
        continue;
      }
      const name = tag.name.toLowerCase();
      if (!WHITELIST_TAGS.has(name)) {
        i = tag.end;
        continue;
      }
      const seen = new Set();
      let attrOut = '';
      for (const [rawName, rawVal] of tag.attrs) {
        const aname = rawName.toLowerCase();
        if (seen.has(aname)) continue;
        seen.add(aname);
        if (!filterAttr(name, aname, rawVal)) continue;
        attrOut += ' ' + aname + '="' + escapeAttrValue(rawVal) + '"';
      }
      out += '<' + name + attrOut + '>';
      if (!VOID_TAGS.has(name)) stack.push(name);
      i = tag.end;
      continue;
    }
    out += '&lt;';
    i = lt + 1;
  }
  while (stack.length) out += '</' + stack.pop() + '>';
  return out;
}

function sanitizeHtml(input) {
  let cur = String(input);
  for (let round = 0; round < 50; round++) {
    const next = decodeHtmlEntities(stripHtmlRound(cur));
    if (next === cur) break;
    cur = next;
  }
  return emitHtml(cur);
}

/* ================================================================== */
/* CSS 信号牌样式净化                                                  */
/* ================================================================== */

function decodeCssEscapes(s) {
  return s.replace(/\\([0-9a-fA-F]{1,6}\s?|\r\n|[\n\r\f]|.)/gs, (whole, esc) => {
    if (/^[0-9a-fA-F]/.test(esc)) {
      let cp = parseInt(esc.trimEnd(), 16);
      if (cp === 0 || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) cp = 0xfffd;
      return String.fromCodePoint(cp);
    }
    if (/^[\n\r\f]/.test(esc)) return '';
    return esc;
  });
}

const CSS_EXACT_PROPS = new Set([
  'align-items', 'background', 'background-color', 'border', 'border-top',
  'border-right', 'border-bottom', 'border-left', 'border-color', 'border-radius',
  'border-style', 'border-width', 'box-shadow', 'box-sizing', 'color', 'display',
  'gap', 'grid-template-columns', 'height', 'justify-content', 'letter-spacing',
  'line-height', 'list-style-type', 'max-height', 'max-width', 'min-height',
  'min-width', 'opacity', 'text-align', 'text-decoration', 'text-overflow',
  'text-transform', 'vertical-align', 'white-space', 'word-break',
]);
const CSS_PREFIX_PROPS = ['flex', 'font', 'margin', 'overflow', 'padding'];
const CSS_SAFE_FUNCS = new Set(['calc', 'clamp', 'hsl', 'hsla', 'max', 'min', 'repeat', 'rgb', 'rgba']);

function isAllowedCssProp(prop) {
  if (CSS_EXACT_PROPS.has(prop)) return true;
  for (const pre of CSS_PREFIX_PROPS) {
    if (prop === pre || prop.startsWith(pre + '-')) return true;
  }
  return false;
}

function isSafeCssValue(value) {
  if (!/^[\w\s#.,%()+\-*/'"]+$/.test(value)) return false;
  if (/expression|url|image-set|behavior|-moz-binding|javascript|vbscript/i.test(value)) return false;
  const re = /([A-Za-z-][A-Za-z0-9-]*)\s*\(/g;
  let m;
  while ((m = re.exec(value)) !== null) {
    if (!CSS_SAFE_FUNCS.has(m[1].toLowerCase())) return false;
  }
  return true;
}

function handleCssDecl(raw, out) {
  const decl = raw.trim();
  if (!decl || decl.startsWith('@')) return;
  const colon = decl.indexOf(':');
  if (colon === -1) return;
  const prop = decl.slice(0, colon).trim().toLowerCase();
  const value = decl.slice(colon + 1).trim();
  if (!prop || !value) return;
  if (!isAllowedCssProp(prop)) return;
  if (!isSafeCssValue(value)) return;
  out.push(prop + ': ' + value);
}

function sanitizeCss(input) {
  let s = String(input);
  s = s.replace(/\/\*[\s\S]*?(?:\*\/|$)/g, '');
  s = decodeCssEscapes(s);
  s = s.replace(/\/\*[\s\S]*?(?:\*\/|$)/g, '');
  const out = [];
  let buf = '';
  let i = 0;
  const n = s.length;
  const flush = () => {
    handleCssDecl(buf, out);
    buf = '';
  };
  while (i < n) {
    const ch = s[i];
    if (ch === '{') {
      let depth = 1;
      i++;
      while (i < n && depth > 0) {
        if (s[i] === '{') depth++;
        else if (s[i] === '}') depth--;
        i++;
      }
      buf = '';
      continue;
    }
    if (ch === ';') {
      flush();
      i++;
      continue;
    }
    if (ch === '"' || ch === "'") {
      const close = s.indexOf(ch, i + 1);
      if (close === -1) {
        buf += s.slice(i);
        i = n;
        continue;
      }
      buf += s.slice(i, close + 1);
      i = close + 1;
      continue;
    }
    buf += ch;
    i++;
  }
  flush();
  return out.join('; ');
}

/* ================================================================== */
/* 准入策略递归净化                                                    */
/* ================================================================== */

const VESSEL_WHITELIST = new Set([
  'BULK_CARRIER',
  'CONTAINER_BARGE',
  'HAZMAT_TANKER',
  'PASSENGER_FERRY',
  'PATROL_RESCUE',
]);
const PRIORITY_WHITELIST = new Set(['standard-queue', 'priority-convoy', 'emergency-express']);
const HEADER_TOKEN_RE = /^[A-Za-z0-9!#$%&'*+.^_`|~-]+$/;
const HEADER_BAD_VALUE_RE = /[\r\n\0]/;

function cleanHeaders(item, removed) {
  if (!item || typeof item !== 'object' || Array.isArray(item)) {
    removed.headers++;
    return undefined;
  }
  const entries = [];
  for (const [k, v] of Object.entries(item)) {
    if (RESERVED_KEYS.has(k)) {
      removed.keys++;
      continue;
    }
    entries.push([k, v]);
  }
  const counts = new Map();
  for (const [k] of entries) {
    const lk = k.toLowerCase();
    counts.set(lk, (counts.get(lk) || 0) + 1);
  }
  const out = {};
  for (const [k, v] of entries) {
    if (counts.get(k.toLowerCase()) > 1) {
      removed.headers++;
      continue;
    }
    if (!HEADER_TOKEN_RE.test(k)) {
      removed.headers++;
      continue;
    }
    if (typeof v !== 'string' || HEADER_BAD_VALUE_RE.test(v)) {
      removed.headers++;
      continue;
    }
    out[k] = v;
  }
  return out;
}

function cleanNode(value, removed) {
  if (Array.isArray(value)) return value.map((item) => cleanNode(item, removed));
  if (!value || typeof value !== 'object') return value;
  const out = {};
  for (const [key, item] of Object.entries(value)) {
    if (RESERVED_KEYS.has(key)) {
      removed.keys++;
      continue;
    }
    if (key === 'lockageCallbackUrl') {
      if (typeof item === 'string' && isSafePublicHttpsUrl(item)) out[key] = item;
      else removed.endpoints++;
    } else if (key === 'transitNoticeUrl' || key === 'chamberChartUrl') {
      if (typeof item === 'string' && isSafeEndpoint(item, true)) out[key] = item;
      else removed.endpoints++;
    } else if (key === 'vesselClasses') {
      if (!Array.isArray(item)) {
        removed.vessels++;
        continue;
      }
      const kept = [];
      for (const entry of item) {
        if (typeof entry !== 'string') {
          removed.vessels++;
          continue;
        }
        const cls = entry.trim().toUpperCase();
        if (!VESSEL_WHITELIST.has(cls)) {
          removed.vessels++;
          continue;
        }
        if (!kept.includes(cls)) kept.push(cls);
      }
      out[key] = kept;
    } else if (key === 'releasePriority') {
      if (typeof item !== 'string') {
        removed.priorities++;
        continue;
      }
      const p = item.trim().toLowerCase();
      if (!PRIORITY_WHITELIST.has(p)) {
        removed.priorities++;
        continue;
      }
      out[key] = p;
    } else if (key === 'lockageHeaders') {
      const cleaned = cleanHeaders(item, removed);
      if (cleaned !== undefined) out[key] = cleaned;
    } else if (key === 'transitNoticeHtml' || key === 'waterLevelAlertHtml') {
      if (typeof item !== 'string') continue;
      out[key] = sanitizeHtml(item);
    } else if (key === 'chamberSignalCss') {
      if (typeof item !== 'string') continue;
      out[key] = sanitizeCss(item);
    } else {
      out[key] = cleanNode(item, removed);
    }
  }
  return out;
}

/* ================================================================== */
/* 有向简单环枚举（泊位联动 / 模块依赖共用）                            */
/* ================================================================== */

function tarjanSCC(nodes, adj) {
  const index = new Map();
  const low = new Map();
  const onStack = new Set();
  const stack = [];
  const sccs = [];
  let counter = 0;
  for (const root of nodes) {
    if (index.has(root)) continue;
    index.set(root, counter);
    low.set(root, counter);
    counter++;
    stack.push(root);
    onStack.add(root);
    const work = [[root, 0]];
    while (work.length) {
      const top = work[work.length - 1];
      const v = top[0];
      const neighbors = adj.get(v) || [];
      if (top[1] < neighbors.length) {
        const w = neighbors[top[1]];
        top[1]++;
        if (!index.has(w)) {
          index.set(w, counter);
          low.set(w, counter);
          counter++;
          stack.push(w);
          onStack.add(w);
          work.push([w, 0]);
        } else if (onStack.has(w)) {
          low.set(v, Math.min(low.get(v), index.get(w)));
        }
      } else {
        work.pop();
        if (work.length) {
          const parent = work[work.length - 1][0];
          low.set(parent, Math.min(low.get(parent), low.get(v)));
        }
        if (low.get(v) === index.get(v)) {
          const scc = [];
          let w;
          do {
            w = stack.pop();
            onStack.delete(w);
            scc.push(w);
          } while (w !== v);
          sccs.push(scc);
        }
      }
    }
  }
  return sccs;
}

/* 枚举全部有向简单环（含自环），每条旋转至字典序最小节点起止闭合 */
function findAllSimpleCycles(nodeIds, adj) {
  const sorted = [...new Set(nodeIds)].sort();
  const nodeSet = new Set(sorted);
  const normAdj = new Map();
  for (const v of sorted) {
    const seenT = new Set();
    const list = [];
    for (const w of adj.get(v) || []) {
      if (typeof w !== 'string' || !nodeSet.has(w) || seenT.has(w)) continue;
      seenT.add(w);
      list.push(w);
    }
    normAdj.set(v, list);
  }
  const candidates = new Set();
  for (const scc of tarjanSCC(sorted, normAdj)) {
    if (scc.length >= 2) {
      for (const v of scc) candidates.add(v);
    } else if (normAdj.get(scc[0]).includes(scc[0])) {
      candidates.add(scc[0]);
    }
  }
  const cycles = [];
  const seen = new Set();
  for (let i = 0; i < sorted.length; i++) {
    const s = sorted[i];
    if (!candidates.has(s)) continue;
    const sub = sorted.slice(i);
    const subSet = new Set(sub);
    const subAdj = new Map();
    for (const v of sub) {
      subAdj.set(v, normAdj.get(v).filter((w) => subSet.has(w)));
    }
    if (subAdj.get(s).includes(s)) {
      const key = JSON.stringify([s, s]);
      if (!seen.has(key)) {
        seen.add(key);
        cycles.push([s, s]);
      }
    }
    let scc = null;
    for (const c of tarjanSCC(sub, subAdj)) {
      if (c.includes(s)) {
        scc = c;
        break;
      }
    }
    if (!scc || scc.length < 2) continue;
    const sccSet = new Set(scc);
    const cAdj = new Map();
    for (const v of scc) cAdj.set(v, subAdj.get(v).filter((w) => sccSet.has(w)));
    const path = [s];
    const onPath = new Set([s]);
    const dfs = (v) => {
      for (const w of cAdj.get(v)) {
        if (w === s) {
          const cyc = [...path, s];
          const key = JSON.stringify(cyc);
          if (!seen.has(key)) {
            seen.add(key);
            cycles.push(cyc);
          }
        } else if (!onPath.has(w)) {
          onPath.add(w);
          path.push(w);
          dfs(w);
          path.pop();
          onPath.delete(w);
        }
      }
    };
    dfs(s);
  }
  cycles.sort(compareTuples);
  return cycles;
}

/* ================================================================== */
/* 航段枢纽拓扑核查                                                    */
/* ================================================================== */

function normalizeBerthCode(code) {
  return code.trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function buildTopology(config) {
  const duplicate_berths = [];
  const cascade_cycles = [];
  const policies = config && Array.isArray(config.policies) ? config.policies : [];
  const hubs = new Map();
  for (const p of policies) {
    if (!p || typeof p !== 'object' || Array.isArray(p)) continue;
    if (typeof p.hubCode !== 'string' || p.hubCode === '') continue;
    if (typeof p.id !== 'string' || p.id === '') continue;
    if (!hubs.has(p.hubCode)) hubs.set(p.hubCode, []);
    hubs.get(p.hubCode).push(p);
  }
  for (const [hubCode, list] of hubs) {
    const byCode = new Map();
    for (const p of list) {
      if (!Array.isArray(p.berths)) continue;
      const seenNorm = new Set();
      for (const b of p.berths) {
        if (!b || typeof b !== 'object' || typeof b.berthCode !== 'string') continue;
        const norm = normalizeBerthCode(b.berthCode);
        if (!norm || seenNorm.has(norm)) continue;
        seenNorm.add(norm);
        if (!byCode.has(norm)) byCode.set(norm, new Set());
        byCode.get(norm).add(p.id);
      }
    }
    for (const [code, ids] of byCode) {
      if (ids.size >= 2) {
        duplicate_berths.push({ hubCode, berthCode: code, policies: [...ids].sort() });
      }
    }
    const adj = new Map();
    for (const p of list) {
      const targets = Array.isArray(p.cascadeLocks)
        ? p.cascadeLocks.filter((t) => typeof t === 'string')
        : [];
      adj.set(p.id, targets);
    }
    for (const cycle of findAllSimpleCycles(list.map((p) => p.id), adj)) {
      cascade_cycles.push({ hubCode, cycle });
    }
  }
  duplicate_berths.sort((a, b) => compareTuples([a.hubCode, a.berthCode], [b.hubCode, b.berthCode]));
  cascade_cycles.sort((a, b) => compareTuples([a.hubCode, ...a.cycle], [b.hubCode, ...b.cycle]));
  return { duplicate_berths, cascade_cycles };
}

export function cleanLockagePolicies(configObj) {
  const removed = { endpoints: 0, vessels: 0, priorities: 0, headers: 0, keys: 0 };
  const config = cleanNode(configObj, removed);
  const { duplicate_berths, cascade_cycles } = buildTopology(config);
  return { ok: true, config, removed, duplicate_berths, cascade_cycles };
}

/* ================================================================== */
/* 发布包审计：递归清点 / 断链越界 / SRI 强哈希                        */
/* ================================================================== */

function walkFiles(root) {
  const out = [];
  const stack = [''];
  while (stack.length) {
    const rel = stack.pop();
    let entries;
    try {
      entries = readdirSync(rel ? join(root, rel) : root, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const e of entries) {
      const relPath = rel ? rel + '/' + e.name : e.name;
      if (e.isDirectory()) stack.push(relPath);
      else if (e.isFile()) out.push(relPath);
    }
  }
  return out.sort();
}

function isValidRelPath(p) {
  if (typeof p !== 'string' || p.length === 0) return false;
  if (CONTROL_RE.test(p)) return false;
  if (/[\\<>:"|?*]/.test(p)) return false;
  if (p.startsWith('/')) return false;
  const segs = p.split('/');
  for (const s of segs) {
    if (s === '' || s === '.' || s === '..') return false;
  }
  return true;
}

const SRI_BYTES = { sha256: 32, sha384: 48, sha512: 64 };
const STRICT_B64_RE = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;

function checkSri(integrity, body) {
  if (integrity === undefined || integrity === null) return 'missing';
  if (typeof integrity !== 'string') return 'malformed';
  if (integrity.trim() === '') return 'missing';
  let sawMalformed = false;
  const strong = { sha256: [], sha384: [], sha512: [] };
  for (const entry of integrity.trim().split(/\s+/)) {
    const m = /^([A-Za-z0-9]+)-(\S+)$/.exec(entry);
    if (!m) {
      sawMalformed = true;
      continue;
    }
    const alg = m[1];
    const val = m[2];
    if (!(alg in SRI_BYTES)) continue; /* 弱算法 */
    if (!STRICT_B64_RE.test(val)) {
      sawMalformed = true;
      continue;
    }
    const buf = Buffer.from(val, 'base64');
    if (buf.length !== SRI_BYTES[alg] || buf.toString('base64') !== val) {
      sawMalformed = true;
      continue;
    }
    strong[alg].push(val);
  }
  for (const alg of ['sha512', 'sha384', 'sha256']) {
    if (strong[alg].length > 0) {
      const actual = createHash(alg).update(body).digest('base64');
      return strong[alg].includes(actual) ? null : 'mismatch';
    }
  }
  return sawMalformed ? 'malformed' : 'weak_algorithm';
}

/* ================================================================== */
/* SourceMap v3 逆向溯源                                               */
/* ================================================================== */

const CRED_RE = /\bLOCK_KEY_[A-Z0-9]{16,}\b/g;
const LINE_SPLIT_RE = /\r\n|\n|\r|\u2028|\u2029/g;

function skipJsString(code, i) {
  const q = code[i];
  i++;
  const n = code.length;
  while (i < n) {
    if (code[i] === '\\') {
      i += 2;
      continue;
    }
    if (code[i] === q) return i + 1;
    i++;
  }
  return i;
}

function skipJsTemplate(code, i) {
  i++;
  const n = code.length;
  while (i < n) {
    const c = code[i];
    if (c === '\\') {
      i += 2;
      continue;
    }
    if (c === '`') return i + 1;
    if (c === '$' && code[i + 1] === '{') {
      i = skipJsExpr(code, i + 2);
      continue;
    }
    i++;
  }
  return i;
}

function skipJsExpr(code, i) {
  let depth = 1;
  const n = code.length;
  while (i < n && depth > 0) {
    const c = code[i];
    if (c === '{') depth++;
    else if (c === '}') depth--;
    else if (c === '"' || c === "'") i = skipJsString(code, i) - 1;
    else if (c === '`') i = skipJsTemplate(code, i) - 1;
    i++;
  }
  return i;
}

/* 仅从代码注释提取最后一条有效 sourceMappingURL 指令 */
function extractSourceMapUrl(code) {
  let last = null;
  let i = 0;
  const n = code.length;
  const consider = (text) => {
    const re = /[#@]\s*sourceMappingURL\s*=\s*(\S+)\s*/g;
    let m;
    while ((m = re.exec(text)) !== null) {
      if (m[1]) last = m[1];
    }
  };
  while (i < n) {
    const c = code[i];
    if (c === '"' || c === "'") {
      i = skipJsString(code, i);
      continue;
    }
    if (c === '`') {
      i = skipJsTemplate(code, i);
      continue;
    }
    if (c === '/' && code[i + 1] === '/') {
      let end = code.indexOf('\n', i + 2);
      if (end === -1) end = n;
      consider(code.slice(i + 2, end));
      i = end + 1;
      continue;
    }
    if (c === '/' && code[i + 1] === '*') {
      const end = code.indexOf('*/', i + 2);
      const stop = end === -1 ? n : end;
      consider(code.slice(i + 2, stop));
      i = end === -1 ? n : end + 2;
      continue;
    }
    i++;
  }
  return last;
}

function posixDir(p) {
  const idx = p.lastIndexOf('/');
  return idx === -1 ? '' : p.slice(0, idx);
}

function normalizePosixPath(p) {
  const isAbs = p.startsWith('/');
  const out = [];
  for (const seg of p.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      if (out.length && out[out.length - 1] !== '..') out.pop();
      else if (!isAbs) out.push('..');
      continue;
    }
    out.push(seg);
  }
  const joined = out.join('/');
  if (isAbs) return '/' + joined;
  return joined === '' ? '.' : joined;
}

const URL_SCHEME_RE = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//;

function resolveSource(sourceRoot, source, baseDir) {
  if (URL_SCHEME_RE.test(source) || source.startsWith('/')) return source;
  if (sourceRoot) {
    if (URL_SCHEME_RE.test(sourceRoot)) {
      const joined = sourceRoot.replace(/\/*$/, '/') + source;
      const m = /^([a-zA-Z][a-zA-Z0-9+.-]*:\/\/[^/]*)([\s\S]*)$/.exec(joined);
      if (m) return m[1] + normalizePosixPath(m[2] === '' ? '/' : m[2]);
      return joined;
    }
    if (sourceRoot.startsWith('/')) {
      return normalizePosixPath(sourceRoot.replace(/\/*$/, '/') + source);
    }
    const base = (baseDir ? baseDir + '/' : '') + sourceRoot.replace(/\/*$/, '/') + source;
    return normalizePosixPath(base);
  }
  return source;
}

const DATA_URL_RE = /^data:application\/json(?:;[\w-]+=[\w.-]+)*;base64,([A-Za-z0-9+/]+={0,2})$/i;

function loadMapFromUrl(url, baseDir, ctx) {
  if (typeof url !== 'string' || url === '') return null;
  if (/^data:/i.test(url)) {
    const m = DATA_URL_RE.exec(url);
    if (!m) return null;
    const buf = Buffer.from(m[1], 'base64');
    if (buf.length === 0 || buf.toString('base64') !== m[1]) return null;
    try {
      return { map: JSON.parse(buf.toString('utf8')), baseDir };
    } catch {
      return null;
    }
  }
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(url)) return null;
  if (CONTROL_RE.test(url) || url.includes('\\')) return null;
  const rel = normalizePosixPath((baseDir ? baseDir + '/' : '') + url);
  if (rel === '..' || rel.startsWith('../') || rel.startsWith('/') || rel === '.') return null;
  const abs = resolve(ctx.root, rel);
  if (abs !== ctx.root && !abs.startsWith(ctx.root + sep)) return null;
  if (ctx.visited.has(rel)) return null;
  ctx.visited.add(rel);
  let st;
  try {
    st = lstatSync(abs);
  } catch {
    return null;
  }
  if (!st.isFile()) return null;
  let map;
  try {
    map = JSON.parse(readFileSync(abs, 'utf8'));
  } catch {
    return null;
  }
  ctx.referenced.add(rel);
  return { map, baseDir: posixDir(rel) };
}

const B64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_LOOKUP = new Map([...B64_CHARS].map((c, i) => [c, i]));

function decodeVlqFields(part) {
  const fields = [];
  let pos = 0;
  while (pos < part.length) {
    let shift = 0;
    let value = 0;
    for (;;) {
      if (pos >= part.length) return null;
      const digit = B64_LOOKUP.get(part[pos++]);
      if (digit === undefined) return null;
      value += (digit & 31) * 2 ** shift;
      shift += 5;
      if (!(digit & 32)) break;
    }
    fields.push(value & 1 ? -(value >> 1) : value >> 1);
  }
  return fields;
}

function decodeMappings(mappings, sources, contents, lineOff, colOff, lineMap) {
  if (typeof mappings !== 'string') return;
  const lines = mappings.split(';');
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  for (let li = 0; li < lines.length; li++) {
    const lineStr = lines[li];
    if (!lineStr) continue;
    const snap = [srcIdx, srcLine, srcCol, nameIdx];
    let ok = true;
    let genCol = 0;
    const segs = [];
    for (const part of lineStr.split(',')) {
      const fields = part ? decodeVlqFields(part) : null;
      if (!fields || (fields.length !== 1 && fields.length !== 4 && fields.length !== 5)) {
        ok = false;
        break;
      }
      genCol += fields[0];
      if (genCol < 0) {
        ok = false;
        break;
      }
      if (fields.length === 1) {
        segs.push({ col: genCol, src: null, srcLine: 0, srcCol: 0, content: null });
      } else {
        srcIdx += fields[1];
        srcLine += fields[2];
        srcCol += fields[3];
        if (fields.length === 5) nameIdx += fields[4];
        if (srcIdx < 0 || srcIdx >= sources.length || srcLine < 0 || srcCol < 0) {
          ok = false;
          break;
        }
        segs.push({
          col: genCol,
          src: sources[srcIdx],
          srcLine,
          srcCol,
          content: typeof contents[srcIdx] === 'string' ? contents[srcIdx] : null,
        });
      }
    }
    if (!ok) {
      [srcIdx, srcLine, srcCol, nameIdx] = snap;
      continue;
    }
    if (!segs.length) continue;
    const absLine = lineOff + li;
    const colBase = li === 0 ? colOff : 0;
    if (colBase) for (const s of segs) s.col += colBase;
    const existing = lineMap.get(absLine);
    if (existing) {
      existing.push(...segs);
      existing.sort((a, b) => a.col - b.col);
    } else {
      lineMap.set(absLine, segs);
    }
  }
}

function processMap(mapObj, baseDir, lineOff, colOff, lineMap, ctx, depth) {
  if (!mapObj || typeof mapObj !== 'object' || depth > 32) return;
  if (Array.isArray(mapObj.sections)) {
    let prevLine = -1;
    let prevCol = -1;
    for (const section of mapObj.sections) {
      if (!section || typeof section !== 'object') continue;
      const off = section.offset;
      if (!off || typeof off !== 'object') continue;
      const ol = off.line;
      const oc = off.column;
      if (!Number.isInteger(ol) || !Number.isInteger(oc) || ol < 0 || oc < 0) continue;
      if (ol < prevLine || (ol === prevLine && oc < prevCol)) continue;
      prevLine = ol;
      prevCol = oc;
      const nextLine = lineOff + ol;
      const nextCol = ol === 0 ? colOff + oc : oc;
      if (section.map && typeof section.map === 'object') {
        processMap(section.map, baseDir, nextLine, nextCol, lineMap, ctx, depth + 1);
      } else if (typeof section.url === 'string') {
        const loaded = loadMapFromUrl(section.url, baseDir, ctx);
        if (!loaded) continue;
        processMap(loaded.map, loaded.baseDir, nextLine, nextCol, lineMap, ctx, depth + 1);
      }
    }
    return;
  }
  const sources = Array.isArray(mapObj.sources) ? mapObj.sources : [];
  const contents = Array.isArray(mapObj.sourcesContent) ? mapObj.sourcesContent : [];
  const sourceRoot = typeof mapObj.sourceRoot === 'string' ? mapObj.sourceRoot : '';
  const resolved = sources.map((s) => (typeof s === 'string' ? resolveSource(sourceRoot, s, baseDir) : null));
  decodeMappings(mapObj.mappings, resolved, contents, lineOff, colOff, lineMap);
}

function buildLineMap(root, scriptRel, content, referenced) {
  const url = extractSourceMapUrl(content);
  if (!url) return null;
  const ctx = { root, referenced, visited: new Set() };
  const loaded = loadMapFromUrl(url, posixDir(scriptRel), ctx);
  if (!loaded) return null;
  const lineMap = new Map();
  try {
    processMap(loaded.map, loaded.baseDir, 0, 0, lineMap, ctx, 0);
  } catch {
    /* 局部损毁不阻断其余映射 */
  }
  return lineMap;
}

function computeLineStarts(content) {
  const starts = [0];
  const re = new RegExp(LINE_SPLIT_RE.source, 'g');
  let m;
  while ((m = re.exec(content)) !== null) starts.push(m.index + m[0].length);
  return starts;
}

function lineColAt(starts, idx) {
  let lo = 0;
  let hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= idx) lo = mid;
    else hi = mid - 1;
  }
  return [lo, idx - starts[lo]];
}

const WORD_CHAR_RE = /\w/;

function scanCredentials(root, scriptPaths, referenced) {
  const results = [];
  for (const rel of scriptPaths) {
    let content;
    try {
      content = readFileSync(join(root, rel), 'utf8');
    } catch {
      continue;
    }
    CRED_RE.lastIndex = 0;
    const matches = [];
    let m;
    while ((m = CRED_RE.exec(content)) !== null) matches.push([m.index, m[0]]);
    if (!matches.length) continue;
    const starts = computeLineStarts(content);
    const lineMap = buildLineMap(root, rel, content, referenced);
    for (const [idx, text] of matches) {
      const [line0, col0] = lineColAt(starts, idx);
      let source = null;
      let sourceLine = null;
      let sourceColumn = null;
      let confirmed = false;
      if (lineMap) {
        const segs = lineMap.get(line0);
        if (segs) {
          let best = null;
          for (const seg of segs) {
            if (seg.col <= col0) best = seg;
            else break;
          }
          if (best && best.src !== null && best.src !== undefined) {
            source = best.src;
            sourceLine = best.srcLine + 1;
            sourceColumn = best.srcCol + 1;
            if (best.content !== null) {
              const srcLines = best.content.split(LINE_SPLIT_RE);
              const lineText = srcLines[best.srcLine];
              if (lineText !== undefined) {
                const before = best.srcCol > 0 ? lineText[best.srcCol - 1] : '';
                const after = lineText[best.srcCol + text.length] || '';
                if (
                  lineText.slice(best.srcCol, best.srcCol + text.length) === text &&
                  !WORD_CHAR_RE.test(before) &&
                  !WORD_CHAR_RE.test(after)
                ) {
                  confirmed = true;
                }
              }
            }
          }
        }
      }
      results.push({
        file: rel,
        line: line0 + 1,
        column: col0 + 1,
        source,
        source_line: sourceLine,
        source_column: sourceColumn,
        confirmed,
      });
    }
  }
  results.sort((a, b) =>
    compareTuples(
      [a.file, a.line, a.column, a.source ?? '', a.source_line ?? -1, a.source_column ?? -1],
      [b.file, b.line, b.column, b.source ?? '', b.source_line ?? -1, b.source_column ?? -1],
    ),
  );
  return results;
}

/* ================================================================== */
/* 发布包审计入口                                                      */
/* ================================================================== */

export function auditLockDist(directory) {
  const root = resolve(directory);
  const manifestName = 'lock-ops-manifest.json';
  const manifest = JSON.parse(readFileSync(join(root, manifestName), 'utf8'));
  const chunks =
    manifest && typeof manifest === 'object' && manifest.chunks && typeof manifest.chunks === 'object'
      ? manifest.chunks
      : {};
  const allFiles = walkFiles(root);
  const referenced = new Set([manifestName]);
  const manifestRefs = new Set();
  const brokenMap = new Map();
  const sri_issues = [];
  const chunkIds = Object.keys(chunks);
  const validChunkFile = new Map();

  const isRegularFileRel = (p) => {
    if (!isValidRelPath(p)) return false;
    const abs = resolve(root, p);
    if (abs !== root && !abs.startsWith(root + sep)) return false;
    let st;
    try {
      st = lstatSync(abs);
    } catch {
      return false;
    }
    return st.isFile();
  };

  const addBroken = (chunk, path) => {
    const key = chunk + '\0' + (typeof path === 'string' ? path : JSON.stringify(path));
    if (!brokenMap.has(key)) brokenMap.set(key, { chunk, path });
  };

  for (const id of chunkIds) {
    const spec = chunks[id];
    if (!spec || typeof spec !== 'object' || Array.isArray(spec)) continue;
    if (spec.file !== undefined && spec.file !== null) {
      if (typeof spec.file === 'string' && isRegularFileRel(spec.file)) {
        validChunkFile.set(id, spec.file);
        referenced.add(spec.file);
        manifestRefs.add(spec.file);
      } else {
        addBroken(id, spec.file);
      }
    }
    if (Array.isArray(spec.assets)) {
      for (const a of spec.assets) {
        if (typeof a === 'string' && isRegularFileRel(a)) {
          referenced.add(a);
          manifestRefs.add(a);
        } else {
          addBroken(id, a);
        }
      }
    }
  }

  for (const [id, rel] of validChunkFile) {
    const reason = checkSri(chunks[id].integrity, readFileSync(join(root, rel)));
    if (reason) sri_issues.push({ chunk: id, path: rel, reason });
  }
  sri_issues.sort((a, b) => compareTuples([a.chunk, a.path], [b.chunk, b.path]));

  const moduleAdj = new Map();
  for (const id of chunkIds) {
    const spec = chunks[id];
    const targets =
      spec && typeof spec === 'object' && Array.isArray(spec.imports) ? spec.imports : [];
    moduleAdj.set(id, targets);
  }
  const module_cycles = findAllSimpleCycles(chunkIds, moduleAdj);

  const scriptPaths = [...manifestRefs].filter((p) => /\.(?:mjs|cjs|js)$/i.test(p)).sort();
  const credential_locations = scanCredentials(root, scriptPaths, referenced);

  const broken_refs = [...brokenMap.values()].sort((a, b) =>
    compareTuples([a.chunk, String(a.path)], [b.chunk, String(b.path)]),
  );
  const orphan_assets = allFiles
    .filter((p) => p !== manifestName && !referenced.has(p) && !/\.map$/i.test(p))
    .sort();

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}

export function benchmark(configPath, directory) {
  const start = process.hrtime.bigint();
  const src = JSON.parse(readFileSync(configPath, 'utf8'));
  const cleaned = cleanLockagePolicies(src);
  const audited = auditLockDist(directory);
  return {
    ok: true,
    policies: Array.isArray(cleaned.config?.policies) ? cleaned.config.policies.length : 0,
    removed: cleaned.removed,
    duplicate_berths: cleaned.duplicate_berths.length,
    cascade_cycles: cleaned.cascade_cycles.length,
    orphan_assets: audited.orphan_assets.length,
    broken_refs: audited.broken_refs.length,
    sri_issues: audited.sri_issues.length,
    module_cycles: audited.module_cycles.length,
    credentials: audited.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - start) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, first, second]) {
  if (cmd === 'clean') return cleanLockagePolicies(JSON.parse(readFileSync(first, 'utf8')));
  if (cmd === 'audit') return auditLockDist(first);
  if (cmd === 'bench') return benchmark(first, second);
  throw new Error('usage: node lockguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
