import { createHash } from 'node:crypto';
import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve, posix } from 'node:path';
import { pathToFileURL } from 'node:url';

const readJson = file => JSON.parse(readFileSync(file, 'utf8'));
const manifest = 'viewer-plugin-manifest.json';

const CONTROL = new RegExp('[\\x00-\\x1F\\x7F]');
const ZERO_WIDTH = new RegExp('[\\u00AD\\u180E\\u200B-\\u200F\\u202A-\\u202E\\u2060-\\u2064\\uFEFF]');
const BAD_URL_CHARS = new RegExp('[\\x00-\\x20\\x7F\\x80-\\x9F\\\\<>"]');

function safeDecode(value) {
  try { return decodeURIComponent(value); } catch { return null; }
}

function decodeDeep(value, rounds = 6) {
  let current = value;
  for (let i = 0; i < rounds; i++) {
    const next = safeDecode(current);
    if (next === null) return null;
    if (next === current) break;
    current = next;
  }
  return current;
}

const ENTITY_NAMED = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: '\u00A0', sol: '/', colon: ':' };

function decodeEntities(value, rounds = 3) {
  let current = value;
  for (let i = 0; i < rounds; i++) {
    const next = current.replace(/&#(?:x([0-9a-fA-F]+)|(\d+));?/g, (all, hex, dec) => {
      const code = hex ? parseInt(hex, 16) : parseInt(dec, 10);
      if (!Number.isFinite(code) || code > 0x10FFFF) return all;
      try { return String.fromCodePoint(code); } catch { return all; }
    }).replace(/&([A-Za-z][A-Za-z0-9]*);?/g, (all, name) => {
      const lower = name.toLowerCase();
      return Object.hasOwn(ENTITY_NAMED, lower) ? ENTITY_NAMED[lower] : all;
    });
    if (next === current) break;
    current = next;
  }
  return current;
}

function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function privateIpv4(octets) {
  const [a, b, c] = octets;
  if (a === 0) return true;
  if (a === 10) return true;
  if (a === 127) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 192 && b === 0 && c === 0) return true;
  if (a === 192 && b === 0 && c === 2) return true;
  if (a === 198 && (b === 18 || b === 19)) return true;
  if (a === 198 && b === 51 && c === 100) return true;
  if (a === 203 && b === 0 && c === 113) return true;
  if (a >= 240) return true;
  return false;
}

function parseIpv4Literal(text) {
  const parts = text.split('.');
  if (parts.length !== 4) return null;
  const octets = [];
  for (const part of parts) {
    if (!/^\d+$/.test(part)) return null;
    if (part.length > 1 && part[0] === '0') return null;
    const value = Number(part);
    if (value > 255) return null;
    octets.push(value);
  }
  return octets;
}

function ipv4FromGroups(hi, lo) {
  return [hi >> 8, hi & 0xFF, lo >> 8, lo & 0xFF];
}

function parseIpv6Literal(text) {
  const input = text.toLowerCase();
  if (!/^[0-9a-f:.]+$/.test(input)) return null;
  let body = input;
  let embedded = null;
  const v4 = /^(.+?:)(\d+\.\d+\.\d+\.\d+)$/.exec(body);
  if (v4) {
    const octets = parseIpv4Literal(v4[2]);
    if (!octets) return null;
    embedded = octets;
    const hi = (octets[0] << 8) | octets[1];
    const lo = (octets[2] << 8) | octets[3];
    body = v4[1] + hi.toString(16) + ':' + lo.toString(16);
  }
  let halves;
  if (body.includes('::')) {
    if (body.indexOf('::') !== body.lastIndexOf('::')) return null;
    halves = body.split('::');
  } else {
    halves = [body];
  }
  const left = halves[0] ? halves[0].split(':') : [];
  const right = halves.length > 1 ? (halves[1] ? halves[1].split(':') : []) : [];
  const total = left.length + right.length;
  if (halves.length > 1) {
    if (total > 7) return null;
  } else if (total !== 8) return null;
  const groups = [];
  const push = value => {
    if (!/^[0-9a-f]{1,4}$/.test(value)) return false;
    groups.push(parseInt(value, 16));
    return true;
  };
  if (halves.length > 1) {
    for (const value of left) if (!push(value)) return null;
    for (let i = total; i < 8; i++) groups.push(0);
    for (const value of right) if (!push(value)) return null;
  } else {
    for (const value of left) if (!push(value)) return null;
  }
  if (groups.length !== 8) return null;
  return { groups, embedded };
}

function ipv6Unsafe(parsed) {
  const { groups, embedded } = parsed;
  if (groups.every(value => value === 0)) return true;
  if (groups.slice(0, 7).every(value => value === 0) && groups[7] === 1) return true;
  if ((groups[0] & 0xFFC0) === 0xFE80) return true;
  if ((groups[0] & 0xFE00) === 0xFC00) return true;
  if ((groups[0] & 0xFF00) === 0xFF00) return true; // 组播/保留
  if (groups[0] === 0x2001 && groups[1] === 0x0DB8) return true; // 文档保留
  const mapped = groups.slice(0, 5).every(value => value === 0) && groups[5] === 0xFFFF;
  const compat = groups.slice(0, 6).every(value => value === 0);
  const nat64 = groups[0] === 0x0064 && groups[1] === 0xFF9B && groups.slice(2, 6).every(value => value === 0);
  const sixToFour = groups[0] === 0x2002;
  const teredo = groups[0] === 0x2001 && groups[1] === 0x0000;
  if (mapped || compat || nat64 || embedded) {
    const octets = embedded || ipv4FromGroups(groups[6], groups[7]);
    if (!octets || privateIpv4(octets)) return true;
  }
  if (sixToFour) {
    // 6to4 的 IPv4 位于第 2、3 组
    const octets = ipv4FromGroups(groups[1], groups[2]);
    if (privateIpv4(octets)) return true;
  }
  if (teredo) {
    // Teredo：服务端 IPv4 位于第 2、3 组，客户端 IPv4 位于第 5、6 组
    if (privateIpv4(ipv4FromGroups(groups[2], groups[3]))) return true;
    if (privateIpv4(ipv4FromGroups(groups[5], groups[6]))) return true;
  }
  return false;
}

function internalHostname(host) {
  const name = host.toLowerCase();
  if (!name) return true;
  if (!name.includes('.')) return true;
  if (name.startsWith('.') || name.endsWith('.')) return true;
  if (/\.(local|internal|localhost)$/.test(name)) return true;
  if (name.startsWith('localhost.')) return true;
  // 内网/测试常用域名后缀
  if (/\.(private|corp|lan|intranet|intra)$/.test(name)) return true;
  return false;
}

function badPathText(path) {
  if (BAD_URL_CHARS.test(path) || ZERO_WIDTH.test(path)) return true;
  let decoded = path;
  let previous = null;
  while (previous !== decoded) {
    previous = decoded;
    const next = safeDecode(decoded);
    if (next === null) return true;
    decoded = next;
    if (BAD_URL_CHARS.test(decoded) || ZERO_WIDTH.test(decoded)) return true;
  }
  const pathname = decoded.split(/[?#]/)[0];
  if (pathname.includes('//')) return true;
  for (const segment of pathname.split('/')) {
    if (segment === '.' || segment === '..') return true;
  }
  return false;
}

const SCHEME = /^([A-Za-z][A-Za-z0-9+.-]*):/;

function checkAbsoluteHttps(value) {
  const scheme = SCHEME.exec(value);
  if (!scheme || scheme[1].toLowerCase() !== 'https') return false;
  const rest = value.slice(scheme[0].length);
  if (!rest.startsWith('//')) return false;
  const after = rest.slice(2);
  const cut = after.search(/[/?#]/);
  const authority = cut < 0 ? after : after.slice(0, cut);
  const tail = cut < 0 ? '' : after.slice(cut);
  if (!authority) return false;
  if (authority.includes('@')) return false;
  const decodedAuthority = decodeDeep(authority, 2);
  if (decodedAuthority === null || decodedAuthority.includes('@')) return false;
  if (CONTROL.test(authority) || ZERO_WIDTH.test(authority) || authority.includes('\\')) return false;

  let host;
  let port = null;
  let bracketed = false;
  if (authority.startsWith('[')) {
    const close = authority.indexOf(']');
    if (close < 0) return false;
    bracketed = true;
    host = authority.slice(1, close);
    const afterPort = authority.slice(close + 1);
    if (afterPort) {
      if (!afterPort.startsWith(':')) return false;
      port = afterPort.slice(1);
    }
  } else {
    const colon = authority.indexOf(':');
    if (colon >= 0) {
      host = authority.slice(0, colon);
      port = authority.slice(colon + 1);
      if (authority.indexOf(':', colon + 1) >= 0) return false;
    } else {
      host = authority;
    }
  }
  if (!host) return false;
  if (port !== null && !/^\d{1,5}$/.test(port)) return false;
  if (host.includes('%')) return false;

  if (bracketed) {
    const parsed = parseIpv6Literal(host);
    if (!parsed || ipv6Unsafe(parsed)) return false;
  } else {
    if (!/^[A-Za-z0-9._~-]+$/.test(host)) return false;
    const labels = host.split('.');
    if (labels.some(label => label === '')) return false;
    // 纯数字、十六进制等数值形态主机的非标准写法一律不受理
    if (/^(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+)){1,}$/i.test(host) &&
        !labels.every(label => /^\d+$/.test(label))) return false;
    if (labels.every(label => /^\d+$/.test(label))) {
      const octets = parseIpv4Literal(host);
      if (!octets || privateIpv4(octets)) return false;
    } else if (internalHostname(host)) {
      return false;
    }
  }
  if (tail && !/^[/?#]/.test(tail)) return false;
  if (tail && badPathText(tail)) return false;
  return true;
}

function checkRelativePath(value) {
  if (!value.startsWith('/') || value.startsWith('//')) return false;
  return !badPathText(value);
}

function checkAddress(value, allowRelative) {
  if (typeof value !== 'string') return false;
  if (!value || value !== value.trim()) return false;
  if (CONTROL.test(value) || ZERO_WIDTH.test(value)) return false;
  if (SCHEME.test(value)) return checkAbsoluteHttps(value);
  if (!allowRelative) return false;
  return checkRelativePath(value);
}

function checkLinkTarget(value) {
  if (typeof value !== 'string') return false;
  const text = decodeEntities(value).trim();
  if (!text) return false;
  if (text.startsWith('#')) {
    return !CONTROL.test(text) && !ZERO_WIDTH.test(text) && !text.includes('\\');
  }
  return checkAddress(text, true);
}

function escapeText(value) {
  return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// 仅解码可用于构造危险结构或协议替换的实体，不改变文本与属性中合法实体的原有形态
function decodeDangerousEntities(value) {
  const map = { '3c': '<', '2f': '/', '60': '<', '47': '/', '5c': '\\', '92': '\\', '3e': '>' };
  let previous = null;
  let current = value;
  while (previous !== current) {
    previous = current;
    current = previous
      .replace(/&#x?0*(3[cC]|2[fF]|3[eE]|60|62|47|5[cC]|92)\s*;?/g, ch => {
        const key = ch.replace(/[&#xX;\s]/g, '').toLowerCase();
        return map[key] ?? ch;
      })
      .replace(/&(lt|gt|sol|nbsp);/gi, (all, word) => {
        const name = word.toLowerCase();
        if (name === 'lt') return '<';
        if (name === 'gt') return '>';
        if (name === 'sol') return '/';
        return ' ';
      });
  }
  return current;
}

function decodeAttrEntities(value) {
  return value.replace(/&(?:#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]*);/g, ch => {
    if (ch.startsWith('&#')) {
      const hex = /^&#x([0-9a-fA-F]+);$/.exec(ch);
      const code = hex ? parseInt(hex[1], 16) : parseInt(ch.slice(2, -1), 10);
      if (!Number.isFinite(code) || code > 0x10FFFF) return ch;
      try { return String.fromCodePoint(code); } catch { return ch; }
    }
    const name = ch.slice(1, -1).toLowerCase();
    const map = { lt: '<', gt: '>', amp: '&', quot: '"', apos: "'", sol: '/', colon: ':', nbsp: '\u00A0' };
    return map[name] ?? ch;
  });
}

function escapeAttr(value) {
  return value.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

const HTML_TAGS = new Set(['p', 'div', 'span', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'ul', 'ol', 'li', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption',
  'strong', 'b', 'em', 'i', 'a', 'img']);
const VOID_TAGS = new Set(['br', 'img']);
const DANGEROUS_TAGS = new Set(['script', 'style', 'template', 'iframe', 'object', 'embed',
  'svg', 'math', 'form', 'input', 'textarea', 'select', 'option', 'button', 'canvas',
  'audio', 'video', 'noscript', 'title', 'head', 'html', 'body', 'base', 'link', 'meta',
  'source', 'track', 'picture', 'frame', 'frameset', 'applet']);
const COMMON_ATTRS = new Set(['class', 'title', 'lang', 'aria-label']);

function findTagEnd(text, from) {
  let quote = null;
  for (let i = from; i < text.length; i++) {
    const ch = text[i];
    if (quote) {
      if (ch === quote) quote = null;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === '>') {
      return i;
    }
  }
  return -1;
}

function parseAttrs(source) {
  const attrs = [];
  const re = /([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
  let match;
  while ((match = re.exec(source)) !== null) {
    const name = match[1].toLowerCase();
    const value = match[2] ?? match[3] ?? match[4] ?? '';
    attrs.push([name, value]);
  }
  return attrs;
}

function skipDangerous(text, from, name) {
  let depth = 1;
  let i = from;
  const open = new RegExp('<' + name + '(?:\\s|/|>)', 'gi');
  const close = new RegExp('</' + name + '\\s*>', 'gi');
  while (i < text.length) {
    open.lastIndex = i;
    close.lastIndex = i;
    const nextOpen = open.exec(text);
    const nextClose = close.exec(text);
    if (!nextClose) return text.length;
    if (nextOpen && nextOpen.index < nextClose.index) {
      depth++;
      const end = findTagEnd(text, nextOpen.index + 1);
      if (end < 0) return text.length;
      i = end + 1;
      if (/\/\s*>$/.test(text.slice(nextOpen.index, end + 1))) depth--;
      continue;
    }
    depth--;
    i = nextClose.index + nextClose[0].length;
    if (depth === 0) return i;
  }
  return text.length;
}

// 非 JS 入口不能包含可执行/可加载内容：脚本段落、注释、事件属性与样式声明在判定前即整体清除
function sanitizeHtml(input) {
  if (typeof input !== 'string') return '';
  // 仅展开会被用于伪造标记边界/协议的实体，正文与属性仍按原文转义保存
  let text = decodeDangerousEntities(input);
  let previous = null;
  do {
    previous = text;
    text = text.replace(/<!--[\s\S]*?(?:-->|$)/g, '')
      .replace(/<(script|style|template|iframe|noscript)\b[\s\S]*?(?:<\/\1\s*>|$)/gi, '');
  } while (text !== previous);
  const out = [];
  const stack = [];
  let i = 0;
  while (i < text.length) {
    const lt = text.indexOf('<', i);
    if (lt < 0) { out.push(escapeText(text.slice(i))); break; }
    if (lt > i) out.push(escapeText(text.slice(i, lt)));
    if (text.startsWith('<!--', lt)) {
      const end = text.indexOf('-->', lt + 4);
      i = end < 0 ? text.length : end + 3;
      continue;
    }
    if (text.startsWith('<!', lt) || text.startsWith('<?', lt)) {
      const end = text.indexOf('>', lt);
      i = end < 0 ? text.length : end + 1;
      continue;
    }
    const closeMatch = /^<\/\s*([A-Za-z][A-Za-z0-9-]*)\s*>/ .exec(text.slice(lt));
    if (closeMatch) {
      const name = closeMatch[1].toLowerCase();
      const at = stack.lastIndexOf(name);
      if (at >= 0) {
        while (stack.length > at) {
          const openName = stack.pop();
          out.push('</' + openName + '>');
        }
      }
      i = lt + closeMatch[0].length;
      continue;
    }
    const tagStart = /^<[A-Za-z][A-Za-z0-9-]*/.exec(text.slice(lt));
    if (!tagStart) {
      out.push('&lt;');
      i = lt + 1;
      continue;
    }
    const end = findTagEnd(text, lt + 1);
    if (end < 0) { out.push(escapeText(text.slice(lt))); break; }
    const raw = text.slice(lt + 1, end);
    const nameMatch = /^([A-Za-z][A-Za-z0-9-]*)/.exec(raw);
    if (!nameMatch) { i = end + 1; continue; }
    const name = nameMatch[1].toLowerCase();
    const attrSource = raw.slice(nameMatch[0].length);
    const selfClosing = /\/\s*$/.test(attrSource);
    i = end + 1;
    if (DANGEROUS_TAGS.has(name)) {
      if (!selfClosing) i = skipDangerous(text, i, name);
      continue;
    }
    if (!HTML_TAGS.has(name)) continue;
    const attrs = [];
    for (const [attrName, attrValue] of parseAttrs(attrSource)) {
      const decoded = decodeAttrEntities(attrValue);
      let attr = null;
      if (COMMON_ATTRS.has(attrName)) {
        attr = decoded;
      } else if (name === 'a' && attrName === 'href') {
        attr = checkLinkTarget(decoded) ? decoded : null;
      } else if (name === 'img' && attrName === 'src') {
        attr = checkLinkTarget(decoded) ? decoded : null;
      } else if (name === 'img' && attrName === 'alt') {
        attr = decoded;
      }
      if (attr === null || CONTROL.test(attr) || ZERO_WIDTH.test(attr)) continue;
      attrs.push(attrName + '="' + escapeAttr(attr) + '"');
    }
    const serialized = '<' + name + (attrs.length ? ' ' + attrs.join(' ') : '') + '>';
    out.push(serialized);
    if (!VOID_TAGS.has(name) && !selfClosing) stack.push(name);
  }
  while (stack.length) out.push('</' + stack.pop() + '>');
  return out.join('');
}

const CSS_COMMENT = /\/\*[\s\S]*?\*\//g;

function decodeCssEscapes(value) {
  return value.replace(/\\([0-9a-fA-F]{1,6})\s?/g, (all, hex) => {
    try { return String.fromCodePoint(parseInt(hex, 16)); } catch { return all; }
  }).replace(/\\([^0-9a-fA-F\n])/g, '$1').replace(/\\\n/g, '');
}

const COLOR_RE = /^(?:#[0-9a-fA-F]{3,8}|(?:rgb|rgba|hsl|hsla)\(\s*[0-9.,%\s/-]*\)|transparent|currentcolor|[A-Za-z]+)$/;
const LENGTH_TOKEN = '(?:auto|none|normal|-?[0-9.]+(?:px|pt|pc|em|rem|ex|ch|vh|vw|vmin|vmax|cm|mm|in|%)?)';
const LENGTH_RE = new RegExp('^(?:0|auto|inherit|initial|' + LENGTH_TOKEN + '(?:\\s+' + LENGTH_TOKEN + ')*)$');
const NUMBER_RE = /^[0-9.]+$/;
const OPACITY_RE = /^(?:[0-9.]+|[0-9.]+%)$/;
const BORDER_STYLE_RE = /^(?:none|hidden|dotted|dashed|solid|double|groove|ridge|inset|outset)$/;
const FONT_WEIGHT_RE = /^(?:normal|bold|bolder|lighter|[1-9]00)$/;
const ALIGN_RE = /^(?:left|right|center|justify|start|end)$/;

const CSS_PROPS = {
  color: COLOR_RE, 'background-color': COLOR_RE, 'border-color': COLOR_RE,
  'border-top-color': COLOR_RE, 'border-right-color': COLOR_RE,
  'border-bottom-color': COLOR_RE, 'border-left-color': COLOR_RE,
  'font-weight': FONT_WEIGHT_RE, 'font-style': /^(?:normal|italic|oblique)$/,
  'font-size': LENGTH_RE, 'line-height': LENGTH_RE,
  'letter-spacing': LENGTH_RE, 'word-spacing': LENGTH_RE, 'text-indent': LENGTH_RE,
  'text-align': ALIGN_RE,
  'text-decoration': /^(?:none|underline|overline|line-through)$/,
  'text-transform': /^(?:none|uppercase|lowercase|capitalize)$/,
  'white-space': /^(?:normal|nowrap|pre|pre-wrap|pre-line)$/,
  'border-style': BORDER_STYLE_RE,
  'border-top-style': BORDER_STYLE_RE, 'border-right-style': BORDER_STYLE_RE,
  'border-bottom-style': BORDER_STYLE_RE, 'border-left-style': BORDER_STYLE_RE,
  'border-width': LENGTH_RE, 'border-top-width': LENGTH_RE, 'border-right-width': LENGTH_RE,
  'border-bottom-width': LENGTH_RE, 'border-left-width': LENGTH_RE,
  'border-radius': LENGTH_RE,
  opacity: OPACITY_RE,
  width: LENGTH_RE, height: LENGTH_RE, 'min-width': LENGTH_RE, 'min-height': LENGTH_RE,
  'max-width': LENGTH_RE, 'max-height': LENGTH_RE,
  margin: LENGTH_RE, 'margin-top': LENGTH_RE, 'margin-right': LENGTH_RE,
  'margin-bottom': LENGTH_RE, 'margin-left': LENGTH_RE,
  padding: LENGTH_RE, 'padding-top': LENGTH_RE, 'padding-right': LENGTH_RE,
  'padding-bottom': LENGTH_RE, 'padding-left': LENGTH_RE,
  gap: LENGTH_RE, 'row-gap': LENGTH_RE, 'column-gap': LENGTH_RE,
};

function borderShorthand(value) {
  const parts = value.split(/\s+/);
  if (parts.length > 3) return false;
  for (const part of parts) {
    if (BORDER_STYLE_RE.test(part)) continue;
    if (LENGTH_RE.test(part)) continue;
    if (COLOR_RE.test(part)) continue;
    return false;
  }
  return true;
}

function dangerousCss(value) {
  const lower = value.toLowerCase();
  if (/url\s*\(|expression\s*\(|image-set\s*\(|cross-fade\s*\(|\bvar\s*\(|@import|@charset|behavior|binding|-moz-binding|javascript:/i.test(lower)) return true;
  if (/[<>\\]/.test(value)) return true;
  return false;
}

function sanitizeCss(input) {
  if (typeof input !== 'string') return '';
  let previous;
  let text = decodeEntities(input, 3);
  do {
    previous = text;
    text = text.replace(CSS_COMMENT, '');
  } while (text !== previous);
  // 注释剥离可能拼出新的实体/转义，交替解码直至稳定，避免多层编码绕过
  do {
    previous = text;
    text = decodeEntities(text, 3);
    text = decodeCssEscapes(text);
    text = text.replace(CSS_COMMENT, '');
  } while (text !== previous);
  text = decodeCssEscapes(text);
  const kept = [];
  for (const declaration of text.split(';')) {
    const colon = declaration.indexOf(':');
    if (colon < 0) continue;
    const prop = declaration.slice(0, colon).trim().toLowerCase();
    const value = declaration.slice(colon + 1).trim();
    if (!prop || !value) continue;
    if (dangerousCss(value)) continue;
    if (/!important/i.test(value)) continue;
    let ok;
    if (prop === 'border' || prop === 'outline') ok = borderShorthand(value);
    else if (CSS_PROPS[prop]) ok = CSS_PROPS[prop].test(value);
    else ok = false;
    // 仅颜色函数可含括号；其他任何函数式取值都可能加载或执行内容
    if (ok && prop !== 'color' && value.includes('(') && !/^(?:rgb|rgba|hsl|hsla)\(/.test(value)) ok = false;
    if (ok) kept.push(prop + ': ' + value.trim());
  }
  return kept.join('; ');
}

const HEADER_FORBIDDEN = new Set(['__proto__', 'constructor', 'prototype', 'host', 'content-length',
  'transfer-encoding', 'connection', 'cookie', 'authorization', 'proxy-authorization',
  'set-cookie', 'te', 'trailer', 'upgrade', 'keep-alive', 'forwarded', 'proxy-connection']);
const HEADER_TOKEN = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;

function cleanHeaders(value, removed) {
  if (!isPlainObject(value)) {
    removed.headers++;
    return {};
  }
  const entries = Object.entries(value);
  const groups = new Map();
  const valid = [];
  for (const [name, raw] of entries) {
    const lower = name.toLowerCase();
    if (HEADER_FORBIDDEN.has(lower)) { removed.keys++; continue; }
    if (!HEADER_TOKEN.test(name)) { removed.headers++; continue; }
    if (typeof raw !== 'string') { removed.headers++; continue; }
    if (/[\r\n\u0000]/.test(raw)) { removed.headers++; continue; }
    if (!groups.has(lower)) groups.set(lower, []);
    groups.get(lower).push([name, raw]);
    valid.push([name, raw]);
  }
  const kept = [];
  for (const [name, raw] of valid) {
    const group = groups.get(name.toLowerCase());
    if (!group) { kept.push([name, raw]); continue; }
    // 大小写无关重名：整组剔除，逐条计入
    if (group.length > 1) { removed.headers++; continue; }
    kept.push([name, raw]);
  }
  return Object.fromEntries(kept);
}

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

function stripReserved(value, removed) {
  if (Array.isArray(value)) {
    return value.map(item => stripReserved(item, removed));
  }
  if (!isPlainObject(value)) return value;
  const out = {};
  for (const [key, item] of Object.entries(value)) {
    if (RESERVED_KEYS.has(key)) { removed.keys++; continue; }
    out[key] = stripReserved(item, removed);
  }
  return out;
}


const MODALITIES = new Set(['CT', 'MR', 'US', 'CR', 'DX', 'PT']);
const SIG_ALGS = new Set(['ed25519', 'es384', 'rs256']);

function cleanStudy(study, removed) {
  const entry = {};
  for (const [key, value] of Object.entries(study)) entry[key] = value;
  for (const field of ['dicomEndpointUrl', 'shareUrl', 'viewerUrl']) {
    if (!(field in entry)) continue;
    const allowRelative = field !== 'dicomEndpointUrl';
    if (!checkAddress(entry[field], allowRelative)) {
      delete entry[field];
      removed.addresses++;
    }
  }
  if ('allowedModalities' in entry) {
    if (!Array.isArray(entry.allowedModalities)) {
      entry.allowedModalities = [];
      removed.modalities++;
    } else {
      const selected = new Set();
      for (const value of entry.allowedModalities) {
        const modality = String(value).trim().toUpperCase();
        if (MODALITIES.has(modality)) selected.add(modality);
        else removed.modalities++;
      }
      entry.allowedModalities = [...selected];
    }
  }
  if ('auditSigAlg' in entry) {
    const raw = entry.auditSigAlg;
    const alg = typeof raw === 'string' ? raw.trim().toLowerCase() : null;
    if (alg !== null && SIG_ALGS.has(alg)) entry.auditSigAlg = alg;
    else { delete entry.auditSigAlg; removed.policies++; }
  }
  if ('clinicHeaders' in entry) entry.clinicHeaders = cleanHeaders(entry.clinicHeaders, removed);
  for (const field of ['annotationHtml', 'disclaimerHtml']) {
    if (!(field in entry)) continue;
    entry[field] = sanitizeHtml(entry[field]);
  }
  if ('viewerCss' in entry) entry.viewerCss = sanitizeCss(entry.viewerCss);
  return stripReserved(entry, removed);
}

function normalizeCode(value) {
  if (typeof value !== 'string') return null;
  return value.normalize('NFKC').trim().toUpperCase().replace(/[\s-]+/g, '-');
}

function normalizeHospital(value) {
  return typeof value === 'string' ? value.trim() : null;
}

/* 有向简单环：Tarjan 枚举强连通分量，再按字典序最小起点枚举每条简单环 */
function findCycles(nodes, edges) {
  const adjacency = new Map(nodes.map(node => [node, []]));
  for (const [from, to] of edges) {
    if (adjacency.has(from) && adjacency.has(to)) adjacency.get(from).push(to);
  }
  for (const [node, list] of adjacency) {
    adjacency.set(node, [...new Set(list)].sort((a, b) => compareText(a, b)));
  }

  const index = new Map();
  const low = new Map();
  const onStack = new Set();
  const stack = [];
  const components = [];
  let counter = 0;
  const strongConnect = start => {
    const work = [[start, 0]];
    index.set(start, counter); low.set(start, counter); counter++;
    stack.push(start); onStack.add(start);
    while (work.length) {
      const frame = work[work.length - 1];
      const [node, at] = frame;
      const neighbors = adjacency.get(node);
      if (at < neighbors.length) {
        frame[1]++;
        const next = neighbors[at];
        if (!index.has(next)) {
          index.set(next, counter); low.set(next, counter); counter++;
          stack.push(next); onStack.add(next);
          work.push([next, 0]);
        } else if (onStack.has(next)) {
          low.set(node, Math.min(low.get(node), index.get(next)));
        }
      } else {
        work.pop();
        if (work.length) {
          const parent = work[work.length - 1][0];
          low.set(parent, Math.min(low.get(parent), low.get(node)));
        }
        if (low.get(node) === index.get(node)) {
          const component = [];
          let member;
          do {
            member = stack.pop();
            onStack.delete(member);
            component.push(member);
          } while (member !== node);
          components.push(component.sort());
        }
      }
    }
  };
  for (const node of nodes) if (!index.has(node)) strongConnect(node);

  const cycles = [];
  const seen = new Set();
  const addCycle = cycle => {
    const key = JSON.stringify(cycle);
    if (!seen.has(key)) { seen.add(key); cycles.push(cycle); }
  };
  for (const node of nodes) {
    if (adjacency.get(node).includes(node)) addCycle([node, node]);
  }
  for (const component of components) {
    if (component.length === 1) continue;
    const members = new Set(component);
    // 每条简单环只在字典序最小的节点上枚举一次，避免重复旋转
    for (const start of component) {
      const path = [start];
      const used = new Set([start]);
      const walk = node => {
        for (const next of adjacency.get(node)) {
          if (!members.has(next)) continue;
          if (next === start && path.length >= 2) {
            addCycle([...path, start]);
            continue;
          }
          if (used.has(next) || compareText(next, start) < 0) continue;
          used.add(next);
          path.push(next);
          walk(next);
          path.pop();
          used.delete(next);
        }
      };
      walk(start);
    }
  }
  const canonical = cycle => {
    const body = cycle.slice(0, -1);
    let best = null;
    for (let offset = 0; offset < body.length; offset++) {
      const rotated = body.slice(offset).concat(body.slice(0, offset));
      if (best === null || rotated[0] < best[0] || (rotated[0] === best[0] && rotated.join('\u0000') < best.join('\u0000'))) {
        best = rotated;
      }
    }
    return [...best, best[0]];
  };
  const unique = new Map();
  for (const cycle of cycles) {
    const key = JSON.stringify(canonical(cycle));
    if (!unique.has(key)) unique.set(key, canonical(cycle));
  }
  return [...unique.values()];
}

function compareText(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

function comparePaths(a, b) {
  const left = Array.isArray(a) ? a : [];
  const right = Array.isArray(b) ? b : [];
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    const diff = compareText(left[i], right[i]);
    if (diff !== 0) return diff;
  }
  return left.length - right.length;
}

export function cleanStudies(input) {
  const removed = { addresses: 0, modalities: 0, policies: 0, headers: 0, keys: 0 };
  const source = Array.isArray(input.studies) ? input.studies : [];
  const studies = source.map(study => cleanStudy(isPlainObject(study) ? study : {}, removed));

  const byHospital = new Map();
  for (const study of studies) {
    const hospital = normalizeHospital(study.hospital);
    if (hospital === null) continue;
    if (!byHospital.has(hospital)) byHospital.set(hospital, []);
    byHospital.get(hospital).push(study);
  }

  const duplicate_study_codes = [];
  const workflow_cycles = [];
  for (const [hospital, group] of byHospital) {
    const codes = new Map();
    for (const study of group) {
      const code = normalizeCode(study.studyCode);
      if (code === null) continue;
      if (!codes.has(code)) codes.set(code, []);
      codes.get(code).push(study.studyId);
    }
    for (const [studyCode, ids] of codes) {
      if (ids.length < 2) continue;
      const studyIds = [...new Set(ids)].sort(compareText);
      // 同一检查重复登记不构成跨检查的编号重复
      if (studyIds.length < 2) continue;
      duplicate_study_codes.push({ hospital, studyCode, studyIds });
    }

    const known = new Set(group.map(study => study.studyId).filter(id => typeof id === 'string'));
    const edges = [];
    for (const study of group) {
      if (typeof study.studyId !== 'string' || !known.has(study.studyId)) continue;
      const requires = Array.isArray(study.workflowRequires) ? study.workflowRequires : [];
      for (const target of requires) {
        if (typeof target !== 'string' || !known.has(target)) continue;
        edges.push([study.studyId, target]);
      }
    }
    const cycleSet = findCycles([...known], edges);
    for (const cycle of cycleSet) workflow_cycles.push({ hospital, cycle });
  }
  duplicate_study_codes.sort((a, b) => compareText(a.hospital, b.hospital) || compareText(a.studyCode, b.studyCode));
  workflow_cycles.sort((a, b) => compareText(a.hospital, b.hospital) || comparePaths(a.cycle, b.cycle));

  const config = { ...input, studies };
  for (const key of RESERVED_KEYS) {
    if (Object.hasOwn(config, key)) { delete config[key]; removed.keys++; }
  }
  return { ok: true, config, removed, duplicate_study_codes, workflow_cycles };
}


const SRI_SIZE = { sha256: 32, sha384: 48, sha512: 64 };
const SRI_RANK = { sha256: 1, sha384: 2, sha512: 3 };
const WEAK_ALGORITHMS = new Set(['md5', 'sha1', 'sha']);
const BASE64_RE = /^[A-Za-z0-9+/]+={0,2}$/;

function base64Bytes(value) {
  if (!BASE64_RE.test(value) || value.length % 4 === 1) return null;
  try {
    const buffer = Buffer.from(value, 'base64');
    if (buffer.toString('base64').replace(/=+$/, '') !== value.replace(/=+$/, '')) return null;
    return buffer;
  } catch { return null; }
}

function checkSri(bytes, integrity) {
  // 缺失的完整性元数据以 missing 报告；存在但无法解析或算法不合格时另行报告
  if (integrity === undefined || integrity === null || integrity === '') return 'missing';
  // SRI 元数据为字符串数组；纯字符串亦按空白分隔解析
  const list = Array.isArray(integrity) ? integrity : typeof integrity === 'string' ? integrity.trim().split(/\s+/) : null;
  if (!list || list.length === 0) return 'missing';
  if (list.some(token => typeof token !== 'string')) return 'malformed';
  const groups = new Map();
  const weak = new Set();
  for (const token of list) {
    const match = /^([A-Za-z0-9]+)-([^?]+)(?:\?.*)?$/.exec(token.trim());
    if (!match) return 'malformed';
    const algo = match[1].toLowerCase();
    if (WEAK_ALGORITHMS.has(algo)) { weak.add(algo); continue; }
    if (!Object.hasOwn(SRI_SIZE, algo)) continue;
    if (!groups.has(algo)) groups.set(algo, []);
    groups.get(algo).push(match[2]);
  }
  if (groups.size === 0) return weak.size > 0 ? 'weak_algorithm' : 'malformed';
  let strongest = null;
  for (const algo of groups.keys()) {
    if (strongest === null || SRI_RANK[algo] > SRI_RANK[strongest]) strongest = algo;
  }
  const candidates = groups.get(strongest);
  const valid = candidates.filter(value => {
    const decoded = base64Bytes(value);
    return decoded !== null && decoded.length === SRI_SIZE[strongest];
  });
  if (valid.length === 0) return 'malformed';
  const digest = createHash(strongest).update(bytes).digest('base64');
  return valid.includes(digest) ? null : 'mismatch';
}

function safeRelativePath(value) {
  if (typeof value !== 'string' || !value) return null;
  if (value.startsWith('/') || value.includes('\\') || CONTROL.test(value)) return null;
  const segments = value.split('/');
  if (segments.some(segment => segment === '' || segment === '.' || segment === '..')) return null;
  return value;
}

function collectFiles(directory) {
  const files = new Map();
  const walk = (relative, absolute) => {
    let entries;
    try { entries = readdirSync(absolute, { withFileTypes: true }); } catch { return; }
    for (const entry of entries) {
      if (entry.isSymbolicLink()) continue;
      const rel = relative ? relative + '/' + entry.name : entry.name;
      const abs = join(absolute, entry.name);
      if (entry.isDirectory()) walk(rel, abs);
      else if (entry.isFile()) files.set(rel, abs);
    }
  };
  walk('', directory);
  return files;
}

/* ---------------- Source map ---------------- */

const VLQ_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_TABLE = new Map([...VLQ_CHARS].map((ch, i) => [ch, i]));

function decodeVlqSegment(text, start) {
  const values = [];
  let i = start;
  while (i < text.length && text[i] !== ',' && text[i] !== ';') {
    let continuation = true;
    let value = 0;
    let scale = 1;
    let sawDigit = false;
    while (continuation) {
      if (i >= text.length || text[i] === ',' || text[i] === ';') return null;
      const digit = VLQ_TABLE.get(text[i]);
      if (digit === undefined) return null;
      sawDigit = true;
      i++;
      continuation = (digit & 32) !== 0;
      value += (digit & 31) * scale;
      scale *= 32;
      if (scale > 2 ** 40) return null;
    }
    if (!sawDigit) return null;
    const negative = value % 2 === 1;
    const magnitude = Math.floor(value / 2);
    values.push(negative ? -magnitude : magnitude);
  }
  return { values, next: i };
}

function decodeMappings(mappings) {
  const lines = [];
  const state = { source: 0, origLine: 0, origCol: 0 };
  const text = typeof mappings === 'string' ? mappings : '';
  let i = 0;
  let stopAll = false;
  while (!stopAll) {
    const lineEnd = text.indexOf(';', i);
    const stop = lineEnd < 0 ? text.length : lineEnd;
    const lineText = text.slice(i, stop);
    const segments = [];
    let genCol = 0;
    let pos = 0;
    let failed = false;
    const temp = { source: state.source, origLine: state.origLine, origCol: state.origCol };
    while (pos < lineText.length) {
      if (lineText[pos] === ',') { pos++; continue; }
      const decoded = decodeVlqSegment(lineText, pos);
      if (!decoded) { failed = true; break; }
      const { values, next } = decoded;
      pos = next;
      if (values.length === 1) {
        genCol += values[0];
        if (genCol < 0) { failed = true; break; }
        segments.push({ genCol, source: null, origLine: null, origCol: null });
      } else if (values.length === 4 || values.length === 5) {
        genCol += values[0];
        temp.source += values[1];
        temp.origLine += values[2];
        temp.origCol += values[3];
        if (genCol < 0 || temp.source < 0 || temp.origLine < 0 || temp.origCol < 0) { failed = true; break; }
        segments.push({ genCol, source: temp.source, origLine: temp.origLine, origCol: temp.origCol });
      } else {
        failed = true;
        break;
      }
    }
    if (failed) {
      // 坏行丢弃，跨行状态沿用上一有效行
      lines.push([]);
    } else {
      state.source = temp.source;
      state.origLine = temp.origLine;
      state.origCol = temp.origCol;
      lines.push(segments);
    }
    if (lineEnd < 0) break;
    i = lineEnd + 1;
  }
  return lines;
}

function lookupSegment(map, genLine, genCol, seen) {
  if (!map || typeof map !== 'object') return null;
  const visited = seen || new Set();
  if (visited.has(map)) return null; // 索引循环
  visited.add(map);
  if (Array.isArray(map.sections)) {
    // 各段 offset 累加于前一段之上；同段内列偏移只在行偏移为 0 时才累加
    let chosen = null;
    let lastLine = 0;
    let lastColumn = 0;
    for (const section of map.sections) {
      if (!section || !section.offset) continue;
      const deltaLine = Number(section.offset.line);
      const deltaColumn = Number(section.offset.column);
      if (!Number.isInteger(deltaLine) || !Number.isInteger(deltaColumn)) continue;
      const line = lastLine + deltaLine;
      const column = deltaLine === 0 ? lastColumn + deltaColumn : deltaColumn;
      lastLine = line;
      lastColumn = column;
      if (line < genLine || (line === genLine && column <= genCol)) {
        if (!chosen || line > chosen.line || (line === chosen.line && column > chosen.column)) {
          chosen = { line, column, section };
        }
      }
    }
    if (!chosen) return null;
    const relLine = genLine - chosen.line;
    const relCol = relLine === 0 ? genCol - chosen.column : genCol;
    if (relCol < 0) return null;
    if (!chosen.section.map) return null;
    return lookupSegment(chosen.section.map, relLine, relCol, visited);
  }
  if (typeof map.mappings !== 'string') return null;
  if (!map.__lines) {
    map.__lines = decodeMappings(map.mappings);
  }
  const segments = map.__lines[genLine];
  if (!segments || segments.length === 0) return null;
  let best = null;
  for (const segment of segments) {
    if (segment.genCol <= genCol && (!best || segment.genCol >= best.genCol)) best = segment;
  }
  if (!best || best.source === null) return null;
  return { ...best, map };
}

function resolveSource(map, sourceIndex, baseDirectory) {
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const name = sources[sourceIndex];
  if (typeof name !== 'string') return null;
  let combined = name;
  if (typeof map.sourceRoot === 'string' && map.sourceRoot) {
    combined = map.sourceRoot.endsWith('/') ? map.sourceRoot + name : map.sourceRoot + '/' + name;
  }
  if (combined.startsWith('/') || /^[A-Za-z][A-Za-z0-9+.-]*:/.test(combined)) return combined;
  return posix.join(baseDirectory, combined);
}

function parseSourceMap(text) {
  try {
    const parsed = JSON.parse(text);
    if (!isPlainObject(parsed)) return null;
    return parsed;
  } catch { return null; }
}

function inlineSourceMap(url) {
  const match = /^data:(.*?),(.*)$/s.exec(url);
  if (!match) return null;
  const meta = match[1];
  const payload = match[2];
  const parts = meta.split(';').map(part => part.trim());
  if (!parts.some(part => part.toLowerCase() === 'base64')) {
    try { return parseSourceMap(decodeURIComponent(payload)); } catch { return null; }
  }
  try {
    const text = Buffer.from(payload, 'base64').toString('utf8');
    return parseSourceMap(text);
  } catch { return null; }
}

function lastSourceMappingUrl(text) {
  const re = /(?:\/\/[#@]\s*sourceMappingURL=([^\s'"]+))|(?:\/\*[#@]\s*sourceMappingURL=([^\s'"]+)\s*\*\/)/g;
  let match;
  let last = null;
  while ((match = re.exec(text)) !== null) last = match[1] || match[2];
  return last;
}

function loadSourceMap(url, scriptRelative, files) {
  if (typeof url !== 'string') return null;
  if (url.startsWith('data:')) return inlineSourceMap(url);
  let target;
  try { target = decodeURIComponent(url); } catch { target = url; }
  if (target.startsWith('/') || target.includes('\\')) return null;
  const combined = posix.join(posix.dirname(scriptRelative), target);
  const normalized = safeRelativePath(combined);
  if (!normalized || !files.has(normalized)) return null;
  const parsed = parseSourceMap(readFileSync(files.get(normalized), 'utf8'));
  if (!parsed) return null;
  const base = posix.dirname(normalized);
  const annotate = map => {
    if (!isPlainObject(map)) return;
    map.__baseDirectory = base;
    if (Array.isArray(map.sections)) {
      for (const section of map.sections) annotate(section && section.map);
    }
  };
  annotate(parsed);
  return parsed;
}

function credentialLocations(scriptRelative, text, files) {
  const hits = [];
  const regex = /\bMED_SECRET_[A-Z\d]{16,}\b/g;
  let line = 1;
  let lineStart = 0;
  let scanned = 0;
  let match;
  while ((match = regex.exec(text)) !== null) {
    for (let at = scanned; at < match.index; at++) {
      if (text.charCodeAt(at) === 10) { line++; lineStart = at + 1; }
    }
    scanned = match.index;
    const column = match.index - lineStart + 1;
    hits.push({ credential: match[0], line, column });
  }
  if (hits.length === 0) return [];
  const url = lastSourceMappingUrl(text);
  const map = loadSourceMap(url, scriptRelative, files);
  const locations = [];
  for (const hit of hits) {
    const base = {
      bundlePath: scriptRelative,
      generated_line: hit.line,
      generated_column: hit.column,
      source: null,
      source_line: null,
      source_column: null,
      confirmed: false,
    };
    const segment = lookupSegment(map, hit.line - 1, hit.column - 1);
    if (segment && segment.source !== null) {
      const owner = segment.map || map;
      const baseDirectory = owner.__baseDirectory || posix.dirname(scriptRelative);
      const source = resolveSource(owner, segment.source, baseDirectory);
      if (source !== null) {
        base.source = source;
        base.source_line = segment.origLine + 1;
        base.source_column = segment.origCol + 1;
        const contents = Array.isArray(owner.sourcesContent) ? owner.sourcesContent[segment.source] : null;
        if (typeof contents === 'string') {
          const lines = contents.split('\n');
          const sourceLine = lines[segment.origLine];
          if (typeof sourceLine === 'string' && sourceLine.slice(segment.origCol, segment.origCol + hit.credential.length) === hit.credential) {
            base.confirmed = true;
          }
        }
      }
    }
    locations.push(base);
  }
  return locations;
}

export function auditViewerRelease(directory) {
  const root = resolve(directory);
  const { plugins } = readJson(join(directory, manifest));
  const pluginMap = isPlainObject(plugins) ? plugins : {};
  const files = collectFiles(root);
  const broken = new Map();
  const sri_issues = [];
  const referenced = new Set([manifest]);
  const scripts = new Set();

  const markBroken = (plugin, path) => {
    const value = path === undefined || path === null ? '' : String(path);
    broken.set(JSON.stringify([plugin, value]), { plugin, path: value });
  };

  for (const [plugin, entry] of Object.entries(pluginMap)) {
    if (!isPlainObject(entry)) continue;
    if (entry.bundlePath !== undefined) {
      const path = entry.bundlePath;
      const valid = safeRelativePath(path) && files.has(path);
      if (!valid) {
        markBroken(plugin, path);
      } else {
        referenced.add(path);
        if (/\.(?:js|mjs|cjs)$/.test(path)) scripts.add(path);
        const bytes = readFileSync(files.get(path));
        const reason = checkSri(bytes, entry.bundleIntegrity);
        if (reason) sri_issues.push({ plugin, path, reason });
      }
    }
    if (Array.isArray(entry.viewerAssets)) {
      for (const asset of entry.viewerAssets) {
        const valid = safeRelativePath(asset) && files.has(asset);
        if (!valid) {
          markBroken(plugin, asset);
          continue;
        }
        referenced.add(asset);
        if (/\.(?:js|mjs|cjs)$/.test(asset)) scripts.add(asset);
      }
    }
  }

  const broken_refs = [...broken.values()].sort((a, b) =>
    compareText(a.plugin, b.plugin) || compareText(a.path ?? '', b.path ?? ''));
  sri_issues.sort((a, b) =>
    compareText(a.plugin, b.plugin) || compareText(a.path, b.path));

  const orphan_assets = [...files.keys()]
    .filter(path => !referenced.has(path) && !path.endsWith('.map'))
    .sort(compareText);

  const pluginNames = Object.keys(pluginMap);
  const edges = [];
  for (const [plugin, entry] of Object.entries(pluginMap)) {
    if (!isPlainObject(entry) || !Array.isArray(entry.loadsPlugins)) continue;
    for (const target of entry.loadsPlugins) {
      if (typeof target === 'string' && pluginNames.includes(target)) edges.push([plugin, target]);
    }
  }
  const module_cycles = findCycles(pluginNames, edges)
    .sort(comparePaths);

  const credential_locations = [];
  for (const script of [...scripts].sort(compareText)) {
    const text = readFileSync(files.get(script), 'utf8');
    credential_locations.push(...credentialLocations(script, text, files));
  }
  credential_locations.sort((a, b) =>
    compareText(a.bundlePath, b.bundlePath) || a.generated_line - b.generated_line || a.generated_column - b.generated_column);

  return { ok: true, broken_refs, sri_issues, orphan_assets, module_cycles, credential_locations };
}

export function benchmark(configPath, directory) {
  const start = process.hrtime.bigint();
  const { config, removed, duplicate_study_codes, workflow_cycles } = cleanStudies(readJson(configPath));
  const audit = auditViewerRelease(directory);
  const counts = Object.fromEntries(['broken_refs', 'sri_issues', 'orphan_assets', 'module_cycles'].map(key => [key, audit[key].length]));
  return { ok: true, studies: config.studies.length, removed, ...counts,
    duplicate_study_codes: duplicate_study_codes.length, workflow_cycles: workflow_cycles.length,
    credentials: audit.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - start) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024 };
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const [, , command, first, second] = process.argv;
  if (command === 'clean') console.log(JSON.stringify(cleanStudies(readJson(first))));
  else if (command === 'audit') console.log(JSON.stringify(auditViewerRelease(first)));
  else if (command === 'bench') console.log(JSON.stringify(benchmark(first, second)));
  else throw new Error('用法：node medguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}
