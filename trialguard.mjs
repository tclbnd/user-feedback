// trialguard — 跨境临床试验 EDC 策略净化器与随访门户静态分包审计工具
// Node.js 20+，无第三方依赖。所有需要宿主能力（fs/crypto/path）的入口都经过
// HOST 抽象，便于在无 Node 的环境下注入桩函数进行同构逻辑测试。
import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';
/* ------------------------------------------------------------------ */
/* 宿主抽象（可通过 globalThis.__TRIALGUARD_HOST__ 注入替身用于测试）   */
/* ------------------------------------------------------------------ */
const HOST = (globalThis.__TRIALGUARD_HOST__) || {
  readFile(path, enc) {
    return readFileSync(path, enc);
  },
  readBuffer(path) {
    return readFileSync(path);
  },
  walkFiles(root) {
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
      for (const ent of entries) {
        if (ent.name === '.' || ent.name === '..') continue;
        const full = join(dir, ent.name);
        if (ent.isDirectory()) stack.push(full);
        else if (ent.isFile()) out.push(relative(root, full).split(sep).join('/'));
      }
    }
    return out.sort();
  },
  isFile(path) {
    try {
      return statSync(path).isFile();
    } catch {
      return false;
    }
  },
  digest(alg, buf) {
    return createHash(alg).update(buf).digest('base64');
  },
  b64ToBytes(b64) {
    return new Uint8Array(Buffer.from(b64, 'base64'));
  },
  bytesToB64(bytes) {
    return Buffer.from(bytes).toString('base64');
  },
  resolvePath(base, p) {
    return resolve(base, p);
  },
  dirName(p) {
    return dirname(p);
  },
  joinPath(...parts) {
    return join(...parts);
  },
};

/* ================================================================== */
/* 1. 临床试验表单策略净化                                             */
/* ================================================================== */

const PHASES = new Set(['PHASE_I', 'PHASE_II', 'PHASE_III', 'PHASE_IV', 'PILOT']);
const ESIGN_ALGS = new Set(['ed25519', 'es256', 'rsa-pss-sha256']);
const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

/* -------------------- 1.1 端点安全校验 -------------------- */

const RE_BAD_CHARS = /[\\\u0000-\u001F\u007F\u200B-\u200D\u2060-\u2064\uFEFF\s]/;
const RE_PCT_DOT = /%2[Ee]/;
const RE_PCT_SLASH = /%2[Ff]|%5[Cc]/;
// \u8D85\u957F UTF-8 \u7F16\u7801\u4F2A\u88C5\uFF08%c0%af=/\u3001%c1%9c=\\u3001%c0%ae=.\u3001%e0%80%xx\u3001%f0%80%80%xx\uFF09
const RE_OVERLONG = /%(?:c0|c1|e0%80|f0%80%80)[%0-9A-Fa-f]/i;
const LOCAL_SUFFIX = new Set(['localhost', 'local', 'internal', 'home', 'lan', 'test', 'example', 'invalid']);
const LOCAL_EXACT = new Set(['localhost', 'ip6-localnet', 'ip6-loopback', 'ip6-localhost']);

function hasBadChars(s) {
  return RE_BAD_CHARS.test(s);
}

function decodePct(s) {
  let out = '';
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c !== '%') {
      out += c;
      continue;
    }
    const hex = s.substr(i + 1, 2);
    if (!/^[0-9A-Fa-f]{2}$/.test(hex)) return null;
    const code = parseInt(hex, 16);
    out += String.fromCodePoint(code);
    i += 2;
  }
  return out;
}

// 检查某层路径字符串中是否存在目录穿越/反斜杠/`//`。
function pathHasTraversal(p) {
  if (p.indexOf('\\') !== -1) return true;
  if (p.indexOf('//') !== -1) return true;
  const segs = p.split('/');
  for (const segRaw of segs) {
    if (segRaw === '..' || segRaw === '.') return true;
    // Tomcat/路径参数伪装：..; 与 .; 形式
    if (segRaw === '..;' || segRaw === '.;' || segRaw.startsWith('..;') || segRaw.startsWith('.;')) return true;
  }
  // 解码后的百分号编码穿越，如 %2e%2e、%2f、%5c
  if (RE_PCT_DOT.test(p)) return true;
  if (RE_PCT_SLASH.test(p)) return true;
  // 超长 UTF-8 编码（%c0%af=/、%c1%9c=\、%c0%ae=. 等）属于非法伪装，一律拒绝
  if (RE_OVERLONG.test(p)) return true;
  return false;
}


function decodeLayersOf(s) {
  const layers = [s];
  let cur = s;
  for (let i = 0; i < 6; i++) {
    if (cur.indexOf('%') === -1) break;
    const next = decodePct(cur);
    if (next === null || next === cur) break;
    layers.push(next);
    cur = next;
  }
  return layers;
}

function isPrivateIPv4(parts) {
  const [a, b] = parts;
  if (a === 0) return true;                     // 0.0.0.0/8 零网段/本网络
  if (a === 10) return true;                    // 10/8 私网
  if (a === 127) return true;                   // 127/8 回环
  if (a === 169 && b === 254) return true;      // 169.254/16 链路本地
  if (a === 172 && b >= 16 && b <= 31) return true; // 172.16/12 私网
  if (a === 192 && b === 0 && parts[2] === 0) return true; // 192.0.0/24 保留
  if (a === 192 && b === 168) return true;      // 192.168/16 私网
  if (a === 100 && b >= 64 && b <= 127) return true; // 100.64/10 CGNAT
  if (a === 192 && b === 0 && parts[2] === 2) return true; // 192.0.2/24 TEST-NET-1
  if (a === 198 && (b === 18 || b === 19)) return true;   // 198.18/15 基准测试
  if (a === 198 && b === 51 && parts[2] === 100) return true; // 198.51.100/24
  if (a === 203 && b === 0 && parts[2] === 113) return true; // 203.0.113/24
  if (a >= 224) return true;                    // 224/4 组播 + 240/4 保留
  if (a === 192 && b === 88 && parts[2] === 99) return true; // 192.88.99/24 中继任播
  return false;
}

const RE_IPV4_LIKE = /^[0-9A-Fa-fx.]+$/;

function checkIPv4(host) {
  // 非标准十进制伪装（八进制 0177、十六进制 0x7f、整数 2130706433 等）一律拒绝
  if (!RE_IPV4_LIKE.test(host)) return false;
  const parts = host.split('.');
  if (parts.length !== 4) return false;
  const nums = [];
  for (const p of parts) {
    if (p === '' || !/^\d+$/.test(p)) return false;
    if (p.length > 1 && p[0] === '0') return false; // 前导零（八进制伪装）
    const n = Number(p);
    if (n > 255) return false;
    nums.push(n);
  }
  if (isPrivateIPv4(nums)) return false;
  return true;
}

function parseIPv6(body) {
  if (body === '' || body.indexOf('[') !== -1 || body.indexOf(']') !== -1) return null;
  if (/%|\//.test(body)) return null;
  let v4Tail = null;
  let head = body;
  const lastColon = body.lastIndexOf(':');
  if (lastColon !== -1 && body.indexOf('.', lastColon) !== -1) {
    const v4 = body.slice(lastColon + 1);
    const v4parts = v4.split('.');
    if (v4parts.length !== 4 || v4parts.some((p) => !/^\d{1,3}$/.test(p) || Number(p) > 255)) return null;
    v4Tail = v4parts.map(Number);
    head = body.slice(0, lastColon + 1);
  }
  const doubleColon = head.split('::');
  if (doubleColon.length > 2) return null;
  let groups = [];
  if (doubleColon.length === 1) {
    groups = head.split(':');
    if (groups.length !== (v4Tail ? 6 : 8)) return null;
  } else {
    const left = doubleColon[0] === '' ? [] : doubleColon[0].split(':');
    const right = doubleColon[1] === '' ? [] : doubleColon[1].split(':');
    if (left.length + right.length > (v4Tail ? 6 : 8)) return null;
    groups = left.concat(new Array((v4Tail ? 6 : 8) - left.length - right.length).fill('0')).concat(right);
  }
  const words = [];
  for (const g of groups) {
    if (!/^[0-9A-Fa-f]{1,4}$/.test(g)) return null;
    words.push(parseInt(g, 16));
  }
  if (v4Tail) {
    if (isPrivateIPv4(v4Tail)) return null;
    words.push((v4Tail[0] << 8) | v4Tail[1]);
    words.push((v4Tail[2] << 8) | v4Tail[3]);
  }
  if (words.length !== 8) return null;
  return words;
}

function isPublicIPv6(words) {
  if (words.length !== 8) return false;
  const w0 = words[0];
  if (w0 === 0 && words[1] === 0 && words[2] === 0 && words[3] === 0 && words[4] === 0 && words[5] === 0) {
    if (words[6] === 0 && words[7] === 0) return false; // :: 未指定
    if (words[6] === 0 && words[7] === 1) return false; // ::1 回环
  }
  if ((w0 & 0xffc0) === 0xfe80) return false; // fe80::/10 链路本地
  if ((w0 & 0xfe00) === 0xfc00) return false; // fc00::/7 ULA
  if ((w0 & 0xff00) === 0x2000) {
    if (words[1] === 0x0000) return false; // 2001:0000::/32 TEREDO 前缀
    if ((w0 & 0xffff) === 0x2002) return false; // 2002::/16 6to4
    if (words[1] === 0x0db8) return false; // 2001:db8::/32 文档
  }
  if (w0 === 0x0100 && words[1] === 0x0000 && words[2] === 0 && words[3] === 0 && words[4] === 0 && words[5] === 0) return false; // 100::/64 丢弃
  if (w0 === 0) {
    // ::ffff:a.b.c.d IPv4 映射 / ::a.b.c.d 兼容（含 NAT64 前缀族 ::/96）
    if (words[1] === 0 && words[2] === 0 && words[3] === 0 && words[4] === 0 && (words[5] === 0xffff || words[5] === 0)) return false;
    return false; // 其余 ::/8 保留
  }
  if ((w0 & 0xff00) === 0xff00) return false; // 多播
  if ((w0 & 0xff00) === 0x0200) return false; // 200::/7 保留
  return true;
}

function checkHost(host) {
  if (host === '' || host.length > 253) return false;
  if (host[0] === '[' && host[host.length - 1] === ']') {
    const words = parseIPv6(host.slice(1, -1));
    if (!words) return false;
    return isPublicIPv6(words);
  }
  if (host.indexOf(':') !== -1) return false; // 裸 IPv6 必须带方括号
  // 看起来像 IP 字面量（数字/点/十六进制）的主机走严格 IPv4 校验
  if (RE_IPV4_LIKE.test(host) && host.indexOf('.') !== -1) return checkIPv4(host);
  if (/^\d+$/.test(host)) return false; // 纯整数十进制伪装
  // 域名
  const labels = host.split('.');
  for (const lab of labels) {
    if (lab === '' || lab.length > 63) return false;
    if (!/^[A-Za-z0-9-]+$/.test(lab)) return false;
    if (lab[0] === '-' || lab[lab.length - 1] === '-') return false;
  }
  if (labels.length === 1) return false; // 拒绝单标签本地名
  const tld = labels[labels.length - 1].toLowerCase();
  if (LOCAL_SUFFIX.has(tld)) return false;
  if (LOCAL_EXACT.has(host.toLowerCase())) return false;
  return true;
}

function checkAuthority(auth) {
  if (auth === '' || auth.indexOf('@') !== -1) return false; // 禁止凭据/空权威段
  let host = auth;
  const portIdx = auth.lastIndexOf(':');
  const bracketEnd = auth.indexOf(']');
  if (bracketEnd !== -1) {
    // [IPv6] 或 [IPv6]:port
    if (auth[0] !== '[') return false;
    host = auth.slice(0, bracketEnd + 1);
    const rest = auth.slice(bracketEnd + 1);
    if (rest !== '') {
      if (rest[0] !== ':' || !/^\d{1,5}$/.test(rest.slice(1))) return false;
      const port = Number(rest.slice(1));
      if (port < 1 || port > 65535) return false;
    }
  } else if (portIdx !== -1) {
    host = auth.slice(0, portIdx);
    const portStr = auth.slice(portIdx + 1);
    if (!/^\d{1,5}$/.test(portStr)) return false;
    const port = Number(portStr);
    if (port < 1 || port > 65535) return false;
  }
  return checkHost(host);
}

// 端点主校验。allowRelative=true 时接受站内安全相对路径（consent/visit 入口）。
function checkEndpoint(value, allowRelative) {
  if (typeof value !== 'string' || value === '') return false;
  if (hasBadChars(value)) return false;
  if (value[0] === '/') {
    if (!allowRelative) return false;            // EDC 回调禁止站内相对路径
    if (value[1] === '/' || value[1] === '\\') return false; // 协议相对 URL
    const q = value.search(/[?#]/);
    const path = q === -1 ? value : value.slice(0, q);
    if (path === '') return false;
    for (const layer of decodeLayersOf(path)) {
      if (pathHasTraversal(layer)) return false;
    }
    return true;
  }
  // 绝对地址：仅 https://，拒绝明文 http(s) 之外的一切协议
  const m = /^([A-Za-z][A-Za-z0-9+.-]*):\/\//.exec(value);
  if (!m) return false;
  if (m[1].toLowerCase() !== 'https') return false;
  const rest = value.slice(m[0].length);
  const slash = rest.indexOf('/');
  const auth = slash === -1 ? rest : rest.slice(0, slash);
  const tail = slash === -1 ? '' : rest.slice(slash);
  if (!checkAuthority(auth)) return false;
  // 路径多层编码穿越检查（decodeLayersOf 第一层即原始路径）
  const q = tail.search(/[?#]/);
  const path = q === -1 ? tail : tail.slice(0, q);
  for (const layer of decodeLayersOf(path)) {
    if (pathHasTraversal(layer)) return false;
  }
  return true;
}

/* -------------------- 1.2 HTML 实体解码 -------------------- */

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”', laquo: '«', raquo: '»',
  times: '×', divide: '÷', plus: '+', minus: '−', deg: '°', micro: 'µ',
  para: '¶', sect: '§', middot: '·', bull: '•', dagger: '†', Dagger: '‡',
  cent: '¢', pound: '£', yen: '¥', euro: '€', sum: '∑', forall: '∀',
  part: '∂', exist: '∃', empty: '∅', nabla: '∇', isin: '∈', notin: '∉',
  ni: '∋', prod: '∏', radic: '√', infin: '∞', ang: '∠', and: '∧',
  or: '∨', cap: '∩', cup: '∪', int: '∫', there4: '∴', sim: '∼',
  cong: '≅', asymp: '≈', ne: '≠', equiv: '≡', le: '≤', ge: '≥',
  sub: '⊂', sup: '⊃', sube: '⊆', supe: '⊇', oline: '‾', permil: '‰',
  alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', epsilon: 'ε', zeta: 'ζ',
  eta: 'η', theta: 'θ', iota: 'ι', kappa: 'κ', lambda: 'λ', mu: 'μ',
  nu: 'ν', xi: 'ξ', pi: 'π', rho: 'ρ', sigma: 'σ', tau: 'τ',
  upsilon: 'υ', phi: 'φ', chi: 'χ', psi: 'ψ', omega: 'ω',
  Alpha: 'Α', Beta: 'Β', Gamma: 'Γ', Delta: 'Δ', Epsilon: 'Ε', Zeta: 'Ζ',
  Eta: 'Η', Theta: 'Θ', Iota: 'Ι', Kappa: 'Κ', Lambda: 'Λ', Mu: 'Μ',
  Nu: 'Ν', Xi: 'Ξ', Pi: 'Π', Rho: 'Ρ', Sigma: 'Σ', Tau: 'Τ',
  Upsilon: 'Υ', Phi: 'Φ', Chi: 'Χ', Psi: 'Ψ', Omega: 'Ω',
  laquo2: '«', raquo2: '»',
};

function decodeEntitiesOnce(s) {
  if (s.indexOf('&') === -1) return s;
  return s.replace(/&(#x?[0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]{0,24});?/g, (full, code) => {
    if (code[0] === '#') {
      let n;
      if (code[1] === 'x' || code[1] === 'X') n = parseInt(code.slice(2), 16);
      else n = parseInt(code.slice(1), 10);
      if (!Number.isFinite(n) || n < 0 || n > 0x10ffff || (n >= 0xd800 && n <= 0xdfff)) return '\uFFFD';
      try {
        return String.fromCodePoint(n);
      } catch {
        return '\uFFFD';
      }
    }
    const named = NAMED_ENTITIES[code] || NAMED_ENTITIES[code.toLowerCase()];
    return named === undefined ? full : named;
  });
}

function decodeEntitiesFixed(s) {
  let cur = s;
  for (let i = 0; i < 10; i++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

/* -------------------- 1.3 富文本净化 -------------------- */

const VOID_TAGS = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr']);
const DANGEROUS_TAGS = new Set(['script', 'style', 'iframe', 'object', 'embed', 'link', 'meta', 'base', 'form', 'frame', 'frameset', 'title', 'svg', 'math', 'noscript', 'template', 'applet']);
const ALLOWED_TAGS = new Set(['p', 'br', 'b', 'i', 'u', 'em', 'strong', 's', 'sub', 'sup', 'small', 'span', 'div', 'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption', 'colgroup', 'col', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'a', 'img', 'blockquote', 'pre', 'code', 'hr', 'mark', 'abbr', 'address', 'article', 'aside', 'section', 'header', 'footer', 'figure', 'figcaption', 'time', 'cite', 'kbd', 'q']);
const SAFE_ATTRS = new Set(['href', 'src', 'alt', 'title', 'class', 'id', 'rel', 'colspan', 'rowspan', 'start', 'type', 'width', 'height', 'datetime']);
const RE_ANCHOR = /^#[\w.-]+$/;
const RE_ATTR = /([^\s=/>]+)(\s*=\s*("([^"]*)"|'([^']*)'|[^\s>]+))?/g;
const RE_TAG_NAME = /^([A-Za-z][A-Za-z0-9:-]*)/;
const RE_LEAD_WS = /^\s/;

function parseAttrs(raw) {
  const attrs = [];
  RE_ATTR.lastIndex = 0;
  let m;
  while ((m = RE_ATTR.exec(raw)) !== null) {
    if (!m[1]) continue;
    const name = m[1].toLowerCase();
    let val = '';
    if (m[2] !== undefined) val = m[4] !== undefined ? m[4] : (m[5] !== undefined ? m[5] : m[3] || '');
    attrs.push([name, val]);
  }
  return attrs;
}

const RE_ESC_AMP = /&/g;
const RE_ESC_LT = /</g;
const RE_ESC_GT = />/g;
const RE_ESC_QUOT = /"/g;
function escapeText(s) {
  return s.replace(RE_ESC_AMP, '&amp;').replace(RE_ESC_LT, '&lt;').replace(RE_ESC_GT, '&gt;');
}
function escapeAttr(s) {
  return escapeText(s).replace(RE_ESC_QUOT, '&quot;');
}

function sanitizeHtml(input) {
  const html = decodeEntitiesFixed(String(input));
  const root = { tag: '#root', attrs: [], children: [] };
  const stack = [root];
  let skipDepth = 0;
  let i = 0;
  const n = html.length;
  while (i < n) {
    const lt = html.indexOf('<', i);
    if (lt === -1) {
      if (!skipDepth) stack[stack.length - 1].children.push({ text: html.slice(i) });
      break;
    }
    if (lt > i) {
      const text = html.slice(i, lt);
      if (!skipDepth) stack[stack.length - 1].children.push({ text });
    }
    const gt = html.indexOf('>', lt + 1);
    if (gt === -1) break;
    const tagSrc = html.slice(lt + 1, gt);
    i = gt + 1;
    if (tagSrc === '' || RE_LEAD_WS.test(tagSrc)) {
      if (!skipDepth) stack[stack.length - 1].children.push({ text: html.slice(lt, gt + 1) });
      continue;
    }
    // 注释 / CDATA / 声明 / 处理指令：整体剥离
    if (tagSrc[0] === '!' || tagSrc[0] === '?') continue;
    const isClose = tagSrc[0] === '/';
    const body = isClose ? tagSrc.slice(1) : tagSrc;
    const nameMatch = RE_TAG_NAME.exec(body);
    if (!nameMatch) continue;
    const name = nameMatch[1].toLowerCase();
    if (isClose) {
      if (DANGEROUS_TAGS.has(name)) {
        if (skipDepth > 0) skipDepth--;
        continue;
      }
      if (skipDepth) continue;
      for (let d = stack.length - 1; d > 0; d--) {
        if (stack[d].tag === name) {
          stack.length = d;
          break;
        }
      }
      continue;
    }
    const selfClose = body[body.length - 1] === '/';
    if (DANGEROUS_TAGS.has(name)) {
      if (!VOID_TAGS.has(name) && !selfClose) skipDepth++;
      continue;
    }
    if (skipDepth) continue;
    if (!ALLOWED_TAGS.has(name)) {
      // 未知标签：展开保留子节点（不入栈），自闭/void 直接丢弃
      continue;
    }
    const node = { tag: name, attrs: parseAttrs(body.slice(nameMatch[0].length).replace(/\/$/, '')), children: [] };
    stack[stack.length - 1].children.push(node);
    if (!VOID_TAGS.has(name) && !selfClose) stack.push(node);
  }

  const serialize = (node) => {
    if (node.text !== undefined) return escapeText(node.text);
    if (node.tag === '#root') return node.children.map(serialize).join('');
    const kept = [];
    for (const [an, av] of node.attrs) {
      if (!SAFE_ATTRS.has(an)) continue;
      if (an === 'href') {
        if (node.tag !== 'a') continue;
        if (!(RE_ANCHOR.test(av) || checkEndpoint(av, true))) continue;
      } else if (an === 'src') {
        if (node.tag !== 'img') continue;
        if (!checkEndpoint(av, true)) continue;
      }
      kept.push(an + '="' + escapeAttr(av) + '"');
    }
    const attrStr = kept.length ? ' ' + kept.join(' ') : '';
    if (VOID_TAGS.has(node.tag)) return '<' + node.tag + attrStr + '>';
    return '<' + node.tag + attrStr + '>' + node.children.map(serialize).join('') + '</' + node.tag + '>';
  };
  return root.children.map(serialize).join('');
}

/* -------------------- 1.4 表单样式净化 -------------------- */

const CSS_WHITELIST = new Set([
  'color', 'background-color', 'background', 'font-size', 'font-family', 'font-weight',
  'font-style', 'line-height', 'text-align', 'text-decoration', 'text-indent',
  'text-transform', 'letter-spacing', 'word-spacing', 'white-space', 'vertical-align',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'border', 'border-width', 'border-style', 'border-color', 'border-radius',
  'border-top', 'border-right', 'border-bottom', 'border-left',
  'width', 'height', 'min-width', 'max-width', 'min-height', 'max-height',
  'display', 'visibility', 'opacity', 'overflow', 'position', 'top', 'right',
  'bottom', 'left', 'z-index', 'float', 'clear', 'table-layout', 'border-collapse',
  'border-spacing', 'caption-side', 'empty-cells', 'list-style', 'list-style-type',
  'list-style-position', 'content', 'quotes', 'page-break-after', 'page-break-before',
  'cursor', 'box-sizing',
]);
const CSS_BANNED_VALUE = /url\s*\(|image-set\s*\(|expression\s*\(|behavior\b|-moz-binding|javascript:|vbscript:|data:|@import|[<>\\]/i;

function stripCssEscapes(s) {
  if (s.indexOf('\\') === -1) return s;
  // 反斜杠十六进制转义（\6a 等）与普通反斜杠转义统一还原
  return s.replace(/\\([0-9A-Fa-f]{1,6})\s?/g, (m, hex) => {
    const cp = parseInt(hex, 16);
    return cp > 0x10ffff ? m : String.fromCodePoint(cp);
  }).replace(/\\(.)/g, '$1');
}

function splitDeclarations(css) {
  // 常见情形：无引号/括号，直接按分号切分
  if (css.indexOf('"') === -1 && css.indexOf("'") === -1 && css.indexOf('(') === -1) {
    return css.split(';');
  }
  const decls = [];
  let depth = 0;
  let quote = '';
  let start = 0;
  for (let i = 0; i < css.length; i++) {
    const c = css[i];
    if (quote) {
      if (c === quote && css[i - 1] !== '\\') quote = '';
      continue;
    }
    if (c === '"' || c === "'") {
      quote = c;
      continue;
    }
    if (c === '(') depth++;
    else if (c === ')') depth = Math.max(0, depth - 1);
    else if (c === ';' && depth === 0) {
      decls.push(css.slice(start, i));
      start = i + 1;
    }
  }
  decls.push(css.slice(start));
  return decls;
}

function sanitizeCss(input) {
  let css = String(input);
  if (css.indexOf('/*') !== -1) css = css.replace(/\/\*[\s\S]*?\*\//g, ''); // 注释混淆
  css = stripCssEscapes(css);                    // 十六进制/反斜杠转义
  if (css.indexOf('@') !== -1) {
    css = css.replace(/@import[^;]*;?/gi, '');   // 外部引用
    css = css.replace(/@(?!import)[A-Za-z-]+[^{}]*\{/gi, '').replace(/[{}]/g, ''); // 其余 at 块去壳
  }
  const kept = [];
  for (const raw of splitDeclarations(css)) {
    const decl = raw.trim();
    if (decl === '' || decl[0] === '@') continue;
    const colon = decl.indexOf(':');
    if (colon === -1) continue;
    const prop = decl.slice(0, colon).trim().toLowerCase();
    const val = decl.slice(colon + 1).trim();
    if (prop === '' || !/^[a-z-]+$/.test(prop)) continue;
    if (!CSS_WHITELIST.has(prop)) continue;
    if (CSS_BANNED_VALUE.test(val)) continue;
    kept.push(prop + ': ' + val);
  }
  return kept.join('; ');
}

/* -------------------- 1.5 递归净化 -------------------- */

function sanitizeHeaders(input, rem) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) return {};
  const seen = new Map();
  const entries = [];
  for (const k of Object.getOwnPropertyNames(input)) {
    const v = input[k];
    if (RESERVED_KEYS.has(k)) {
      rem.keys++;
      continue;
    }
    if (typeof v !== 'string' || /[\r\n\0]/.test(v)) {
      rem.headers++;
      continue;
    }
    const low = k.toLowerCase();
    if (seen.has(low)) {
      // 大小写冲突：先前已保留的同名头一并剔除
      const prev = seen.get(low);
      if (prev !== -1) {
        for (let e = entries.length - 1; e >= 0; e--) {
          if (entries[e][0] === prev) {
            entries.splice(e, 1);
            break;
          }
        }
        seen.set(low, -1);
      }
      rem.headers++;
      continue;
    }
    seen.set(low, k);
    entries.push([k, v]);
  }
  const out = {};
  for (const [k, v] of entries) out[k] = v;
  return out;
}

function walk(value, rem) {
  if (Array.isArray(value)) {
    const out = [];
    for (const item of value) out.push(walk(item, rem));
    return out;
  }
  if (value === null || typeof value !== 'object') return value;
  const out = {};
  // 使用 getOwnPropertyNames 以捕获 JSON.parse 产生的自有 "__proto__" 键
  for (const k of Object.getOwnPropertyNames(value)) {
    const v = value[k];
    if (RESERVED_KEYS.has(k)) {
      rem.keys++;
      continue;
    }
    if (k === 'edcWebhookUrl') {
      if (checkEndpoint(v, false)) out[k] = v;
      else rem.endpoints++;
    } else if (k === 'consentViewUrl' || k === 'visitGuideUrl') {
      if (checkEndpoint(v, true)) out[k] = v;
      else rem.endpoints++;
    } else if (k === 'trialPhases' && Array.isArray(v)) {
      const ordered = [];
      const seen = new Set();
      for (const item of v) {
        const norm = typeof item === 'string' ? item.trim().toUpperCase() : '';
        if (PHASES.has(norm)) {
          if (!seen.has(norm)) {
            seen.add(norm);
            ordered.push(norm);
          }
        } else {
          rem.phases++;
        }
      }
      out[k] = ordered;
    } else if (k === 'eSignAlg') {
      if (typeof v === 'string') {
        const norm = v.replace(/\s+/g, '').toLowerCase();
        if (ESIGN_ALGS.has(norm)) out[k] = norm;
        else rem.policies++;
      } else rem.policies++;
    } else if (k === 'edcHeaders') {
      out[k] = sanitizeHeaders(v, rem);
    } else if (k === 'consentHtml' || k === 'visitNoteHtml') {
      if (typeof v === 'string') out[k] = sanitizeHtml(v);
      else out[k] = walk(v, rem);
    } else if (k === 'formCss') {
      if (typeof v === 'string') out[k] = sanitizeCss(v);
      else out[k] = walk(v, rem);
    } else {
      out[k] = walk(v, rem);
    }
  }
  return out;
}

/* -------------------- 1.6 申办方拓扑核查 -------------------- */

function normalizeCrf(code) {
  return String(code).trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function extractDeps(dep) {
  const edges = [];
  if (Array.isArray(dep)) {
    for (const d of dep) {
      if (Array.isArray(d) && d.length >= 2 && (typeof d[0] === 'string' || typeof d[0] === 'number') && (typeof d[1] === 'string' || typeof d[1] === 'number')) {
        edges.push([String(d[0]), String(d[1])]);
      }
    }
  } else if (dep && typeof dep === 'object') {
    for (const [from, tos] of Object.entries(dep)) {
      if (Array.isArray(tos)) {
        for (const to of tos) {
          if (typeof to === 'string' || typeof to === 'number') edges.push([String(from), String(to)]);
        }
      }
    }
  }
  return edges;
}

// 枚举有向图中全部简单环；每个环仅在其最小节点作为起点时被发现一次，并旋转为最小节点开头。
function findCycles(adj) {
  const nodes = [...adj.keys()].sort();
  const cycles = new Set();
  const result = [];
  const dfs = (start, u, path, onPath) => {
    for (const v of adj.get(u) || []) {
      if (v === start && path.length >= 1) {
        const cyc = path.slice();
        let minIdx = 0;
        for (let k = 1; k < cyc.length; k++) if (cyc[k] < cyc[minIdx]) minIdx = k;
        const rotated = cyc.slice(minIdx).concat(cyc.slice(0, minIdx));
        const key = rotated.join('>');
        if (!cycles.has(key)) {
          cycles.add(key);
          result.push(rotated);
        }
      } else if (!onPath.has(v) && v >= start) {
        // 仅遍历不小于起点的节点：环只会在其最小节点处被完整枚举一次
        onPath.add(v);
        path.push(v);
        dfs(start, v, path, onPath);
        path.pop();
        onPath.delete(v);
      }
    }
  };
  for (const s of nodes) {
    const onPath = new Set([s]);
    dfs(s, s, [s], onPath);
  }
  result.sort((a, b) => {
    const len = Math.min(a.length, b.length);
    for (let i = 0; i < len; i++) if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
    return a.length - b.length;
  });
  return result;
}

function topology(trials) {
  const crfGroups = new Map();
  const sponsorEdges = new Map();
  for (const t of trials) {
    if (!t || typeof t !== 'object') continue;
    const sponsor = t.sponsor === undefined || t.sponsor === null ? '' : String(t.sponsor);
    const trialId = t.trialId === undefined || t.trialId === null ? '' : String(t.trialId);
    if (t.crfCode !== undefined && t.crfCode !== null) {
      const norm = normalizeCrf(t.crfCode);
      const key = sponsor + '#' + norm;
      if (!crfGroups.has(key)) crfGroups.set(key, { sponsor, crfCode: norm, trialIds: [] });
      const g = crfGroups.get(key);
      if (g.trialIds.indexOf(trialId) === -1) g.trialIds.push(trialId);
    }
    if (t.visitDeps !== undefined) {
      if (!sponsorEdges.has(sponsor)) sponsorEdges.set(sponsor, new Map());
      const adj = sponsorEdges.get(sponsor);
      for (const [from, to] of extractDeps(t.visitDeps)) {
        if (!adj.has(from)) adj.set(from, new Set());
        if (!adj.has(to)) adj.set(to, new Set());
        adj.get(from).add(to);
      }
    }
  }
  const duplicate_crfs = [...crfGroups.values()]
    .filter((g) => g.trialIds.length > 1)
    .map((g) => ({ sponsor: g.sponsor, crfCode: g.crfCode, trialIds: g.trialIds.slice().sort() }))
    .sort((a, b) => (a.sponsor === b.sponsor ? (a.crfCode < b.crfCode ? -1 : a.crfCode > b.crfCode ? 1 : 0) : a.sponsor < b.sponsor ? -1 : 1));

  const visit_cycles = [];
  for (const sponsor of [...sponsorEdges.keys()].sort()) {
    const adj = sponsorEdges.get(sponsor);
    for (const [u, set] of adj) adj.set(u, [...set].sort());
    for (const cyc of findCycles(adj)) visit_cycles.push({ sponsor, cycle: cyc });
  }
  visit_cycles.sort((a, b) => (a.sponsor === b.sponsor
    ? (a.cycle.length === b.cycle.length ? (a.cycle.join('>') < b.cycle.join('>') ? -1 : 1) : a.cycle.length - b.cycle.length)
    : a.sponsor < b.sponsor ? -1 : 1));
  return { duplicate_crfs, visit_cycles };
}

export function cleanTrialConfig(val) {
  const removed = { endpoints: 0, phases: 0, headers: 0, keys: 0, policies: 0 };
  const config = walk(val === null || val === undefined ? {} : val, removed);
  const trials = Array.isArray(val && val.trials) ? val.trials : [];
  const topo = topology(trials);
  return { ok: true, config, removed, duplicate_crfs: topo.duplicate_crfs, visit_cycles: topo.visit_cycles };
}

/* ================================================================== */
/* 2. 随访门户静态分包审计                                             */
/* ================================================================== */

const SRI_ALGS = new Set(['sha256', 'sha384', 'sha512']);
const RE_B64 = /^[A-Za-z0-9+/]+={0,2}$/;
const SRI_LENGTHS = { sha256: 32, sha384: 48, sha512: 64 };

function normalizeRel(p) {
  const segs = String(p).split('\\').join('/').split('/');
  const stack = [];
  for (const seg of segs) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      if (stack.length === 0) return null;
      stack.pop();
    } else stack.push(seg);
  }
  return stack.join('/');
}

function classifyIntegrity(integrity, buf) {
  const str = String(integrity);
  if (/[\s,]/.test(str)) return 'malformed';
  const dash = str.indexOf('-');
  if (dash <= 0) return 'malformed';
  const alg = str.slice(0, dash);
  const b64 = str.slice(dash + 1);
  if (!SRI_ALGS.has(alg)) return 'weak_algorithm';
  if (b64 === '' || !RE_B64.test(b64) || b64.length % 4 !== 0) return 'malformed';
  let bytes;
  try {
    bytes = HOST.b64ToBytes(b64);
  } catch {
    return 'malformed';
  }
  if (bytes.length !== SRI_LENGTHS[alg]) return 'mismatch';
  const actual = HOST.digest(alg, buf);
  return actual === b64 ? null : 'mismatch';
}

function findModuleCycles(chunks) {
  const adj = new Map();
  const ensure = (id) => {
    if (!adj.has(id)) adj.set(id, new Set());
  };
  for (const [id, spec] of Object.entries(chunks)) {
    ensure(id);
    if (spec && Array.isArray(spec.imports)) {
      for (const imp of spec.imports) {
        if (typeof imp !== 'string' || imp === '') continue;
        ensure(imp);
        adj.get(id).add(imp);
      }
    }
  }
  return findCycles(adj);
}

/* -------------------- 2.1 SourceMap VLQ 解码 -------------------- */

const B64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_INDEX = (() => {
  const m = new Map();
  for (let i = 0; i < B64_CHARS.length; i++) m.set(B64_CHARS[i], i);
  return m;
})();
const VLQ_BASE_SHIFT = 5;
const VLQ_BASE = 1 << 5;
const VLQ_CONT = 1 << 5;
const VLQ_SIGN = 1;

function decodeVlqSegment(seg) {
  const values = [];
  let shift = 0;
  let cont = true;
  let acc = 0;
  for (const ch of seg) {
    const digit = B64_INDEX.get(ch);
    if (digit === undefined) throw new Error('bad vlq char');
    cont = (digit & VLQ_CONT) !== 0;
    const data = digit & (VLQ_BASE - 1);
    acc += data << shift;
    if (!cont) {
      const neg = (acc & VLQ_SIGN) === 1;
      acc >>= 1;
      values.push(neg ? -acc : acc);
      shift = 0;
      acc = 0;
    } else {
      shift += VLQ_BASE_SHIFT;
    }
  }
  if (cont) throw new Error('unterminated vlq');
  return values;
}

function decodeDataUrl(url) {
  const m = /^data:application\/json(?:;[^,;=]+(?:=[^,;]+)?)*;base64,(.*)$/i.exec(url);
  if (!m) return null;
  try {
    const bin = HOST.b64ToBytes(m[1]);
    let s = '';
    for (const b of bin) s += String.fromCharCode(b);
    return s;
  } catch {
    return null;
  }
}

function loadMapText(mapRef, baseDir, seen) {
  const key = mapRef;
  if (seen.has(key)) return null;
  seen.add(key);
  if (mapRef.startsWith('data:')) return decodeDataUrl(mapRef);
  const full = HOST.resolvePath(baseDir, mapRef);
  if (!HOST.isFile(full)) return null;
  try {
    return HOST.readFile(full, 'utf8');
  } catch {
    return null;
  }
}

// 返回 { lines, sources, sourcesContent }，坏行隔离：单行损坏不牵连其他行定位。
function buildLineIndex(map) {
  const lines = [];
  const rawLines = String(map.mappings).split(';');
  // VLQ 的源文件/源行/源列/名称游标跨行持续有效，仅生成列在每个 ';' 处归零
  let srcFile = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  for (let li = 0; li < rawLines.length; li++) {
    const line = rawLines[li];
    const segs = [];
    let genCol = 0;
    // 行内使用局部游标，整行成功后才提交到跨行状态，保证坏行隔离且不污染后续行
    let lSrcFile = srcFile;
    let lSrcLine = srcLine;
    let lSrcCol = srcCol;
    let lName = nameIdx;
    let ok = true;
    if (line !== '') {
      try {
        for (const seg of line.split(',')) {
          if (seg === '') throw new Error('empty segment');
          const v = decodeVlqSegment(seg);
          if (v.length < 1) throw new Error('short segment');
          genCol += v[0];
          const rec = [genCol];
          if (v.length >= 4) {
            lSrcFile += v[1];
            lSrcLine += v[2];
            lSrcCol += v[3];
            rec.push(lSrcFile, lSrcLine, lSrcCol);
            if (v.length >= 5) {
              lName += v[4];
              rec.push(lName);
            }
          }
          segs.push(rec);
        }
      } catch {
        ok = false; // 坏行隔离：该行标记不可定位
      }
    }
    if (ok) {
      srcFile = lSrcFile;
      srcLine = lSrcLine;
      srcCol = lSrcCol;
      nameIdx = lName;
      lines[li] = segs;
    } else {
      lines[li] = null;
    }
  }
  return {
    lines,
    sources: Array.isArray(map.sources) ? map.sources : [],
    sourcesContent: Array.isArray(map.sourcesContent) ? map.sourcesContent : [],
  };
}

// 解析（可能分级的）SourceMap，返回可用于定位的扁平化映射视图。
// indexBaseDir 为索引映射自身所在目录，用于解析其 sections[].url。
function resolveMapView(mapRef, baseDir, seen, indexBaseDir) {
  const text = loadMapText(mapRef, baseDir, seen);
  if (text === null) return null;
  // 外链映射自身所在目录，作为其内部 sections[].url 的解析基准
  const selfDir = mapRef.startsWith('data:') ? (indexBaseDir || baseDir) : HOST.dirName(HOST.resolvePath(baseDir, mapRef));
  let map;
  try {
    map = JSON.parse(text);
  } catch {
    return null;
  }
  if (map.version !== 3 || (map.mappings === undefined && !Array.isArray(map.sections))) return null;
  if (Array.isArray(map.sections) && map.mappings === undefined) {
    // 分级索引映射
    const views = [];
    for (const section of map.sections) {
      if (!section || !section.offset || typeof section.offset.line !== 'number' || typeof section.offset.column !== 'number') continue;
      let sub;
      if (section.map && section.map.version === 3) {
        sub = section.map;
      } else if (typeof section.url === 'string') {
        const subText = loadMapText(section.url, selfDir, seen);
        if (subText === null) continue;
        try {
          sub = JSON.parse(subText);
        } catch {
          continue;
        }
      } else continue;
      if (sub.mappings === undefined) continue;
      const view = buildLineIndex(sub);
      views.push({ offsetLine: section.offset.line, offsetColumn: section.offset.column, view });
    }
    views.sort((a, b) => (a.offsetLine === b.offsetLine ? a.offsetColumn - b.offsetColumn : a.offsetLine - b.offsetLine));
    return { sections: views };
  }
  if (typeof map.mappings !== 'string') return null;
  return { sections: [{ offsetLine: 0, offsetColumn: 0, view: buildLineIndex(map) }] };
}

function locateInView(viewObj, genLine0, genCol0) {
  // sections 按 offset 升序；归属段为最后一个偏移不超过目标位置的 section
  const secs = viewObj.sections;
  let chosen = -1;
  for (let si = 0; si < secs.length; si++) {
    const offLine = secs[si].offsetLine;
    const offCol = secs[si].offsetColumn;
    if (offLine < genLine0 || (offLine === genLine0 && offCol <= genCol0)) chosen = si;
  }
  if (chosen === -1) return null;
  const sec = secs[chosen];
  const relLine = genLine0 - sec.offsetLine;
  const lineSegs = sec.view.lines[relLine];
  if (!lineSegs || lineSegs.length === 0) return null; // 目标行无映射，不得回退到其他行
  const colAdj = relLine === 0 ? genCol0 - sec.offsetColumn : genCol0;
  let best = null;
  for (const seg of lineSegs) {
    if (seg[0] <= colAdj) best = seg;
    else break;
  }
  if (best && best.length >= 4) {
    return {
      sourceIndex: best[1],
      sourceLine0: best[2],
      sourceColumn0: best[3],
      sources: sec.view.sources,
      sourcesContent: sec.view.sourcesContent,
    };
  }
  return null;
}

const RE_CREDENTIAL = /EDC_KEY_[A-Z0-9]{16,}/g;
const RE_SMURL = /\/\/[#@]\s*sourceMappingURL=([^\s'"]*)\s*/g;

function extractCredentials(fileRel, content, baseDir) {
  const locs = [];
  const lines = String(content).split('\n');
  // 以最后一个 sourceMappingURL 为准
  let mapRef = null;
  RE_SMURL.lastIndex = 0;
  let mm;
  while ((mm = RE_SMURL.exec(content)) !== null) mapRef = mm[1];
  const seen = new Set();
  const view = mapRef ? resolveMapView(mapRef, baseDir, seen, baseDir) : null;
  for (let li = 0; li < lines.length; li++) {
    const line = lines[li];
    RE_CREDENTIAL.lastIndex = 0;
    let cm;
    while ((cm = RE_CREDENTIAL.exec(line)) !== null) {
      const genCol0 = cm.index;
      let entry = {
        file: fileRel,
        line: li + 1,
        column: genCol0 + 1,
        source: null,
        source_line: null,
        source_column: null,
        confirmed: false,
      };
      if (view) {
        const hit = locateInView(view, li, genCol0);
        if (hit) {
          const src = hit.sources[hit.sourceIndex];
          if (typeof src === 'string') {
            entry.source = src;
            entry.source_line = hit.sourceLine0 + 1;
            entry.source_column = hit.sourceColumn0 + 1;
            const content2 = hit.sourcesContent[hit.sourceIndex];
            if (typeof content2 === 'string') {
              const srcLines = content2.split('\n');
              const srcLineText = srcLines[hit.sourceLine0];
              // 原位确认：sourcesContent 对应行列坐标处必须正好是该凭据
              if (srcLineText !== undefined && srcLineText.substr(hit.sourceColumn0, cm[0].length) === cm[0]) {
                entry.confirmed = true;
              }
            }
          }
        }
      }
      locs.push(entry);
    }
  }
  return locs;
}

export function auditTrialUi(dir) {
  const root = HOST.resolvePath('.', dir);
  const manifestPath = HOST.joinPath(root, 'trial-ui-manifest.json');
  const manifest = JSON.parse(HOST.readFile(manifestPath, 'utf8'));
  const chunks = (manifest && typeof manifest === 'object' && manifest.chunks && typeof manifest.chunks === 'object') ? manifest.chunks : {};

  const diskFiles = new Set(HOST.walkFiles(root));
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set(['trial-ui-manifest.json']);

  const checkRef = (chunkId, refPath) => {
    if (typeof refPath !== 'string' || refPath === '') {
      broken_refs.push({ chunk: chunkId, path: refPath });
      return false;
    }
    const normalized = refPath.split('\\').join('/');
    if (normalized.startsWith('/') || normalizeRel(normalized) === null || !diskFiles.has(normalized)) {
      broken_refs.push({ chunk: chunkId, path: refPath });
      return false;
    }
    referenced.add(normalized);
    return true;
  };

  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || typeof spec !== 'object' || typeof spec.file !== 'string' || spec.file === '') continue;
    const fileOk = checkRef(id, spec.file);
    if (Array.isArray(spec.assets)) {
      for (const asset of spec.assets) checkRef(id, asset);
    }
    if (!fileOk) continue; // 缺失文件不得重复报入 sri_issues
    const fileRel = spec.file.split('\\').join('/');
    const buf = HOST.readBuffer(HOST.joinPath(root, fileRel));
    if (spec.integrity === undefined || spec.integrity === null || spec.integrity === '') {
      sri_issues.push({ chunk: id, path: fileRel, reason: 'missing' });
      continue;
    }
    const reason = classifyIntegrity(spec.integrity, buf);
    if (reason) sri_issues.push({ chunk: id, path: fileRel, reason });
  }

  const orphan_assets = [...diskFiles]
    .filter((f) => !referenced.has(f) && !f.endsWith('.map'))
    .sort();

  const module_cycles = findModuleCycles(chunks);

  const credential_locations = [];
  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || typeof spec.file !== 'string') continue;
    const fileRel = spec.file.split('\\').join('/');
    if (!diskFiles.has(fileRel)) continue;
    const full = HOST.joinPath(root, fileRel);
    let text;
    try {
      text = HOST.readFile(full, 'utf8');
    } catch {
      continue;
    }
    for (const loc of extractCredentials(fileRel, text, HOST.dirName(full))) credential_locations.push(loc);
  }

  return { ok: true, broken_refs, sri_issues, orphan_assets, module_cycles, credential_locations };
}

/* ================================================================== */
/* 3. 基准与 CLI                                                       */
/* ================================================================== */

export function benchmark(cfg, dir) {
  const src = JSON.parse(HOST.readFile(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanTrialConfig(src);
  const a = auditTrialUi(dir);
  return {
    ok: true,
    trials: (c.config.trials || []).length,
    removed: c.removed,
    duplicate_crfs: c.duplicate_crfs.length,
    visit_cycles: c.visit_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main(args) {
  const [cmd, a, b] = args;
  if (cmd === 'clean') return cleanTrialConfig(JSON.parse(HOST.readFile(a, 'utf8')));
  if (cmd === 'audit') return auditTrialUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node trialguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(HOST.resolvePath('.', process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
