import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, posix, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';

const started = performance.now();

const readJson = file => JSON.parse(readFileSync(file, 'utf8'));
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const cmpList = (a, b) => {
  for (let i = 0; i < a.length && i < b.length; i++) {
    const r = cmp(a[i], b[i]);
    if (r) return r;
  }
  return cmp(a.length, b.length);
};

/* ---------------------------------------------------------------- URLs */

const INTERNAL_TLDS = new Set([
  'localhost', 'local', 'lan', 'internal', 'intranet', 'corp', 'home',
  'private', 'test', 'invalid', 'onion',
]);

function isPublicIpv4(parts) {
  const [a, b, c] = parts;
  if (a === 0 || a === 10 || a === 127) return false;
  if (a === 100 && b >= 64 && b <= 127) return false;
  if (a === 169 && b === 254) return false;
  if (a === 172 && b >= 16 && b <= 31) return false;
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return false;
  if (a === 192 && b === 88 && c === 99) return false;
  if (a === 192 && b === 168) return false;
  if (a === 198 && (b === 18 || b === 19)) return false;
  if (a === 198 && b === 51 && c === 100) return false;
  if (a === 203 && b === 0 && c === 113) return false;
  if (a >= 224) return false;
  return true;
}

function parseIpv6(text) {
  let input = text;
  let v4 = null;
  if (input.includes('.')) {
    const at = input.lastIndexOf(':');
    if (at === -1) return null;
    const parts = input.slice(at + 1).split('.');
    if (parts.length !== 4 || parts.some(p => !/^\d{1,3}$/.test(p) || +p > 255)) return null;
    v4 = parts.map(Number);
    input = `${input.slice(0, at + 1)}0:0`;
  }
  if (!/^[0-9a-fA-F:]*$/.test(input)) return null;
  const halves = input.split('::');
  if (halves.length > 2) return null;
  const left = halves[0] ? halves[0].split(':') : [];
  const right = halves.length === 2 ? (halves[1] ? halves[1].split(':') : []) : null;
  for (const h of [...left, ...(right ?? [])]) if (!/^[0-9a-fA-F]{1,4}$/.test(h)) return null;
  let groups;
  if (right === null) {
    if (left.length !== 8) return null;
    groups = left.map(h => parseInt(h, 16));
  } else {
    const missing = 8 - left.length - right.length;
    if (missing < 1) return null;
    groups = [
      ...left.map(h => parseInt(h, 16)),
      ...Array(missing).fill(0),
      ...right.map(h => parseInt(h, 16)),
    ];
  }
  if (v4) {
    groups[6] = (v4[0] << 8) | v4[1];
    groups[7] = (v4[2] << 8) | v4[3];
  }
  return groups;
}

function isPublicIpv6(g) {
  if (g.every(x => x === 0)) return false;
  if (g.slice(0, 7).every(x => x === 0) && g[7] === 1) return false;
  if (g.slice(0, 5).every(x => x === 0) && g[5] === 0xffff) {
    return isPublicIpv4([g[6] >> 8, g[6] & 255, g[7] >> 8, g[7] & 255]);
  }
  if (g.slice(0, 6).every(x => x === 0)) return false;
  if ((g[0] & 0xff00) === 0xff00) return false;
  if ((g[0] & 0xffc0) === 0xfe80) return false;
  if ((g[0] & 0xfe00) === 0xfc00) return false;
  if (g[0] === 0x0100 && g[1] === 0 && g[2] === 0 && g[3] === 0) return false;
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false;
  if (g[0] === 0x2001 && g[1] === 0 && g[2] === 0 && g[3] === 0) return false;
  if (g[0] === 0x2001 && g[1] === 0x0002 && g[2] === 0) return false;
  if (g[0] === 0x2001 && (g[1] & 0xfff0) === 0x0010) return false;
  return true;
}

function isPublicHost(host) {
  if (!host) return false;
  if (host.startsWith('[')) {
    if (!host.endsWith(']')) return false;
    const groups = parseIpv6(host.slice(1, -1));
    return !!groups && isPublicIpv6(groups);
  }
  if (/^[0-9.]+$/.test(host)) {
    const parts = host.split('.');
    if (parts.length !== 4) return false;
    if (parts.some(p => !/^\d{1,3}$/.test(p) || (p.length > 1 && p.startsWith('0')) || +p > 255)) return false;
    return isPublicIpv4(parts.map(Number));
  }
  const labels = host.split('.');
  if (labels.length < 2) return false;
  if (labels.some(l => !/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/i.test(l))) return false;
  const tld = labels[labels.length - 1].toLowerCase();
  if (!/^[a-z]{2,63}$/.test(tld)) return false;
  if (INTERNAL_TLDS.has(tld)) return false;
  return true;
}

const decodePercent = s => s.replace(/%([0-9a-fA-F]{2})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
const BAD_URL_CHARS = /[\x00-\x20\x7f\\]/;

function hasParentSegment(url) {
  const path = decodePercent(url.split(/[?#]/)[0]);
  if (BAD_URL_CHARS.test(path)) return true;
  return path.split('/').some(seg => seg === '..');
}

function isPublicHttpsUrl(url) {
  if (typeof url !== 'string' || !url || BAD_URL_CHARS.test(url)) return false;
  const m = /^https:\/\/([^/?#]*)([\s\S]*)$/i.exec(url);
  if (!m) return false;
  const authority = m[1];
  if (!authority || authority.includes('@')) return false;
  let host;
  let port = null;
  if (authority.startsWith('[')) {
    const end = authority.indexOf(']');
    if (end === -1) return false;
    host = authority.slice(0, end + 1);
    const tail = authority.slice(end + 1);
    if (tail) {
      if (!/^:\d+$/.test(tail)) return false;
      port = tail.slice(1);
    }
  } else {
    const colon = authority.indexOf(':');
    if (colon === -1) {
      host = authority;
    } else {
      host = authority.slice(0, colon);
      const p = authority.slice(colon + 1);
      if (!/^\d+$/.test(p)) return false;
      port = p;
    }
    if (host.includes(':')) return false;
  }
  if (port !== null && +port > 65535) return false;
  if (!isPublicHost(host)) return false;
  return !hasParentSegment(m[2] || '');
}

function isSitePath(url) {
  if (!url.startsWith('/') || url.startsWith('//')) return false;
  if (BAD_URL_CHARS.test(url)) return false;
  return !hasParentSegment(url);
}

/* ------------------------------------------------------------------ CSS */

const CSS_PROPS = new Set([
  'background', 'background-color', 'border-color', 'border-radius',
  'border-width', 'color', 'font-family', 'font-size', 'font-style',
  'font-weight', 'gap', 'letter-spacing', 'line-height', 'margin',
  'padding', 'text-align', 'text-decoration',
]);
const CSS_FUNCS = new Set(['calc', 'clamp', 'hsl', 'hsla', 'max', 'min', 'rgb', 'rgba', 'var']);
const TOKEN_NAME = /^--[a-z][a-z0-9-]{0,62}$/;
const ASSET_NAME = /^[a-z][a-z0-9_-]{0,62}$/i;

function stripComments(s) {
  let out = '';
  let i = 0;
  while (i < s.length) {
    if (s[i] === '/' && s[i + 1] === '*') {
      const end = s.indexOf('*/', i + 2);
      i = end === -1 ? s.length : end + 2;
    } else if (s[i] === '"' || s[i] === "'") {
      let j = i + 1;
      while (j < s.length && s[j] !== s[i]) {
        if (s[j] === '\\') j++;
        j++;
      }
      out += s.slice(i, j + 1);
      i = j + 1;
    } else {
      out += s[i];
      i++;
    }
  }
  return out;
}

function readEscape(s, i) {
  let j = i + 1;
  if (j >= s.length) return ['�', j];
  if (/[0-9a-fA-F]/.test(s[j])) {
    const m = /^[0-9a-fA-F]{1,6}/.exec(s.slice(j));
    let cp = parseInt(m[0], 16);
    j += m[0].length;
    if (j < s.length && /\s/.test(s[j])) j++;
    if (cp === 0 || cp > 0x10ffff) cp = 0xfffd;
    return [String.fromCodePoint(cp), j];
  }
  return [s[j], j + 1];
}

function decodeEscapes(s) {
  let out = '';
  let i = 0;
  while (i < s.length) {
    if (s[i] === '\\') {
      const [ch, next] = readEscape(s, i);
      out += ch;
      i = next;
    } else {
      out += s[i];
      i++;
    }
  }
  return out;
}

function readIdent(s, i) {
  let name = '';
  let j = i;
  while (j < s.length) {
    const c = s[j];
    if (/[-_a-zA-Z0-9]/.test(c) || c.charCodeAt(0) >= 0x80) {
      name += c;
      j++;
    } else if (c === '\\') {
      const [ch, next] = readEscape(s, j);
      name += ch;
      j = next;
    } else break;
  }
  return name ? [name, j] : null;
}

function isValidCssValue(value) {
  let i = 0;
  let depth = 0;
  const n = value.length;
  while (i < n) {
    const c = value[i];
    if (/\s/.test(c)) { i++; continue; }
    if (c === '/' && value[i + 1] === '*') {
      const end = value.indexOf('*/', i + 2);
      i = end === -1 ? n : end + 2;
      continue;
    }
    if (c === '"' || c === "'") {
      let j = i + 1;
      let closed = false;
      while (j < n) {
        if (value[j] === '\\') { j += 2; continue; }
        if (value[j] === c) { closed = true; break; }
        if (value[j] === '\n') break;
        j++;
      }
      if (!closed) return false;
      i = j + 1;
      continue;
    }
    if (c === '#') {
      const m = /^[0-9a-zA-Z]+/.exec(value.slice(i + 1));
      if (!m) return false;
      i += 1 + m[0].length;
      continue;
    }
    if (/[0-9]/.test(c) || ((c === '+' || c === '-' || c === '.') && /[0-9]/.test(value[i + 1] ?? ''))) {
      const m = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?/.exec(value.slice(i));
      i += m[0].length;
      if (value[i] === '%') { i++; continue; }
      const unit = readIdent(value, i);
      if (unit) i = unit[1];
      continue;
    }
    if (/[-_a-zA-Z]/.test(c) || c === '\\' || c.charCodeAt(0) >= 0x80) {
      const r = readIdent(value, i);
      if (!r) return false;
      const [name, next] = r;
      if (!/^[-_a-zA-Z0-9\u0080-￿]+$/.test(name)) return false;
      if (value[next] === '(') {
        if (!CSS_FUNCS.has(name.toLowerCase())) return false;
        depth++;
        i = next + 1;
        continue;
      }
      i = next;
      continue;
    }
    if (c === '(') { depth++; i++; continue; }
    if (c === ')') { if (--depth < 0) return false; i++; continue; }
    if (',+-*/.%'.includes(c)) { i++; continue; }
    return false;
  }
  return depth === 0;
}

function isValidSelector(prelude) {
  const s = decodeEscapes(stripComments(prelude)).replace(/\s+/g, ' ').trim();
  if (!s) return false;
  const ident = String.raw`-?(?:[_a-zA-Z\u0080-￿])(?:[-_a-zA-Z0-9\u0080-￿])*`;
  const compound = new RegExp(`^(?::root|\\.${ident}(?::(?:hover|focus|focus-visible))?)$`, 'i');
  for (const group of s.split(',')) {
    const parts = group.trim().split(' ');
    if (parts.some(p => !compound.test(p))) return false;
  }
  return true;
}

function skipWs(css, i) {
  for (;;) {
    while (i < css.length && /\s/.test(css[i])) i++;
    if (css[i] === '/' && css[i + 1] === '*') {
      const end = css.indexOf('*/', i + 2);
      i = end === -1 ? css.length : end + 2;
    } else return i;
  }
}

function skipString(css, i) {
  const q = css[i];
  let j = i + 1;
  while (j < css.length && css[j] !== q) {
    if (css[j] === '\\') j++;
    j++;
  }
  return j + 1;
}

function skipAtRule(css, i) {
  let depth = 0;
  while (i < css.length) {
    const c = css[i];
    if (c === '/' && css[i + 1] === '*') {
      const end = css.indexOf('*/', i + 2);
      i = end === -1 ? css.length : end + 2;
      continue;
    }
    if (c === '"' || c === "'") { i = skipString(css, i); continue; }
    if (c === ';') return i + 1;
    if (c === '{') depth++;
    else if (c === '}') {
      depth--;
      if (depth <= 0) return i + 1;
    }
    i++;
  }
  return css.length;
}

function splitDeclarations(block) {
  const parts = [];
  let depth = 0;
  let start = 0;
  let i = 0;
  while (i < block.length) {
    const c = block[i];
    if (c === '/' && block[i + 1] === '*') {
      const end = block.indexOf('*/', i + 2);
      i = end === -1 ? block.length : end + 2;
      continue;
    }
    if (c === '"' || c === "'") { i = skipString(block, i); continue; }
    if (c === '(') depth++;
    else if (c === ')') depth = Math.max(0, depth - 1);
    else if (c === ';' && depth === 0) {
      parts.push(block.slice(start, i));
      start = i + 1;
    }
    i++;
  }
  parts.push(block.slice(start));
  return parts;
}

function splitProperty(decl) {
  let depth = 0;
  let i = 0;
  while (i < decl.length) {
    const c = decl[i];
    if (c === '/' && decl[i + 1] === '*') {
      const end = decl.indexOf('*/', i + 2);
      i = end === -1 ? decl.length : end + 2;
      continue;
    }
    if (c === '"' || c === "'") { i = skipString(decl, i); continue; }
    if (c === '(') depth++;
    else if (c === ')') depth = Math.max(0, depth - 1);
    else if (c === ':' && depth === 0) return [decl.slice(0, i), decl.slice(i + 1)];
    i++;
  }
  return null;
}

function cleanCss(css) {
  const rules = [];
  let invalid = 0;
  let i = 0;
  const n = css.length;
  while (i < n) {
    i = skipWs(css, i);
    if (i >= n) break;
    if (css[i] === '@') {
      i = skipAtRule(css, i);
      invalid++;
      continue;
    }
    let depth = 0;
    const start = i;
    let prelude = null;
    let delim = null;
    while (i < n) {
      const c = css[i];
      if (c === '/' && css[i + 1] === '*') {
        const end = css.indexOf('*/', i + 2);
        i = end === -1 ? n : end + 2;
        continue;
      }
      if (c === '"' || c === "'") { i = skipString(css, i); continue; }
      if (c === '(') depth++;
      else if (c === ')') depth = Math.max(0, depth - 1);
      else if (depth === 0 && (c === '{' || c === '}' || c === ';')) {
        prelude = css.slice(start, i);
        delim = c;
        i++;
        break;
      }
      i++;
    }
    if (delim === null) {
      if (css.slice(start).trim()) invalid++;
      break;
    }
    if (delim !== '{') {
      if (prelude.trim()) invalid++;
      continue;
    }
    let blockDepth = 1;
    const blockStart = i;
    while (i < n && blockDepth > 0) {
      const c = css[i];
      if (c === '/' && css[i + 1] === '*') {
        const end = css.indexOf('*/', i + 2);
        i = end === -1 ? n : end + 2;
        continue;
      }
      if (c === '"' || c === "'") { i = skipString(css, i); continue; }
      if (c === '{') blockDepth++;
      else if (c === '}') blockDepth--;
      i++;
    }
    const block = css.slice(blockStart, blockDepth === 0 ? i - 1 : n);
    if (!isValidSelector(prelude)) {
      invalid++;
      continue;
    }
    const selector = stripComments(prelude).replace(/\s+/g, ' ').trim();
    const declarations = [];
    for (const part of splitDeclarations(block)) {
      if (!part.trim()) continue;
      const pair = splitProperty(part);
      if (!pair) {
        invalid++;
        continue;
      }
      const prop = stripComments(pair[0]).trim();
      const value = stripComments(pair[1]).replace(/\s+/g, ' ').trim();
      const propOk = CSS_PROPS.has(prop.toLowerCase()) || TOKEN_NAME.test(prop);
      if (!propOk || !value || !isValidCssValue(value)) {
        invalid++;
        continue;
      }
      declarations.push(`${prop}: ${value}`);
    }
    if (declarations.length) rules.push(`${selector} { ${declarations.join('; ')} }`);
  }
  return { css: rules.join(' '), invalid };
}

/* ----------------------------------------------------------------- HTML */

const ALLOWED_TAGS = new Set(['a', 'b', 'br', 'em', 'i', 'p', 'small', 'span', 'strong']);
const DROP_CONTENT = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'template', 'svg', 'math',
  'noscript', 'noembed', 'xmp', 'textarea', 'title',
]);
const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
};

function decodeEntities(s) {
  return s.replace(/&(#(?:x[0-9a-fA-F]+|\d+)|[a-zA-Z][a-zA-Z0-9]*);?/g, (raw, body) => {
    if (body[0] === '#') {
      const cp = body[1] === 'x' || body[1] === 'X'
        ? parseInt(body.slice(2), 16)
        : parseInt(body.slice(1), 10);
      if (Number.isNaN(cp) || cp > 0x10ffff) return raw;
      return String.fromCodePoint(cp);
    }
    const value = NAMED_ENTITIES[body.toLowerCase()];
    return value === undefined ? raw : value;
  });
}

function decodeFully(s) {
  let current = s;
  for (let k = 0; k < 8; k++) {
    const next = decodeEntities(current);
    if (next === current) break;
    current = next;
  }
  return current;
}

const escapeText = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const escapeAttr = s => escapeText(s).replace(/"/g, '&quot;');

function isSafeHref(href) {
  if (/[\x00-\x1f\x7f]/.test(href)) return false;
  if (href.startsWith('#')) return /^#[A-Za-z0-9_-]+$/.test(href);
  if (href.startsWith('/')) return isSitePath(href);
  return isPublicHttpsUrl(href);
}

function parseTag(html, lt) {
  const m = /^<([a-zA-Z][a-zA-Z0-9-]*)/.exec(html.slice(lt));
  if (!m) return null;
  const name = m[1].toLowerCase();
  let i = lt + m[0].length;
  const attrs = [];
  while (i < html.length) {
    while (i < html.length && /\s/.test(html[i])) i++;
    if (html[i] === '>') return { name, attrs, selfClosing: false, end: i + 1 };
    if (html[i] === '/' && html[i + 1] === '>') return { name, attrs, selfClosing: true, end: i + 2 };
    if (i >= html.length) break;
    const am = /^[^\s=/>]+/.exec(html.slice(i));
    if (!am) {
      i++;
      continue;
    }
    const attrName = am[0];
    i += am[0].length;
    while (i < html.length && /\s/.test(html[i])) i++;
    let value = null;
    if (html[i] === '=') {
      i++;
      while (i < html.length && /\s/.test(html[i])) i++;
      if (html[i] === '"' || html[i] === "'") {
        const q = html[i];
        const end = html.indexOf(q, i + 1);
        value = end === -1 ? html.slice(i + 1) : html.slice(i + 1, end);
        i = end === -1 ? html.length : end + 1;
      } else {
        const um = /^[^\s>]*/.exec(html.slice(i));
        value = um[0];
        i += um[0].length;
      }
    }
    attrs.push([attrName, value]);
  }
  return { name, attrs, selfClosing: false, end: html.length };
}

function sanitizeHtml(input) {
  const html = String(input);
  let out = '';
  const stack = [];
  let i = 0;
  const n = html.length;
  while (i < n) {
    const lt = html.indexOf('<', i);
    if (lt === -1) {
      out += escapeText(decodeEntities(html.slice(i)));
      break;
    }
    if (lt > i) out += escapeText(decodeEntities(html.slice(i, lt)));
    if (html.startsWith('<!--', lt)) {
      const rest = html.slice(lt + 4);
      const end = /--!?>/.exec(rest);
      i = end ? lt + 4 + end.index + end[0].length : n;
      continue;
    }
    const close = /^<\/\s*([a-zA-Z][a-zA-Z0-9-]*)\s*>/.exec(html.slice(lt));
    if (close) {
      const name = close[1].toLowerCase();
      const at = ALLOWED_TAGS.has(name) ? stack.lastIndexOf(name) : -1;
      if (at !== -1) while (stack.length > at) out += `</${stack.pop()}>`;
      i = lt + close[0].length;
      continue;
    }
    if (html.startsWith('<!', lt) || html.startsWith('<?', lt)) {
      const gt = html.indexOf('>', lt);
      i = gt === -1 ? n : gt + 1;
      continue;
    }
    const tag = parseTag(html, lt);
    if (!tag) {
      out += '&lt;';
      i = lt + 1;
      continue;
    }
    if (DROP_CONTENT.has(tag.name)) {
      const re = new RegExp(`</${tag.name}\\s*>`, 'i');
      const rest = html.slice(tag.end);
      const m = re.exec(rest);
      i = m ? tag.end + m.index + m[0].length : n;
      continue;
    }
    if (ALLOWED_TAGS.has(tag.name)) {
      if (tag.name === 'br') {
        out += '<br>';
      } else if (tag.selfClosing) {
        out += tag.name === 'a' ? '<a></a>' : `<${tag.name}></${tag.name}>`;
      } else if (tag.name === 'a') {
        let href = null;
        let title = null;
        for (const [key, value] of tag.attrs) {
          const k = key.toLowerCase();
          if (k === 'href' && href === null && value !== null) href = value;
          if (k === 'title' && title === null) title = value ?? '';
        }
        let open = '<a';
        if (href !== null) {
          const decoded = decodeFully(href).trim();
          if (isSafeHref(decoded)) open += ` href="${escapeAttr(decoded)}"`;
        }
        if (title !== null) open += ` title="${escapeAttr(decodeEntities(title))}"`;
        out += `${open}>`;
        stack.push('a');
      } else {
        out += `<${tag.name}>`;
        stack.push(tag.name);
      }
    }
    i = tag.end;
  }
  while (stack.length) out += `</${stack.pop()}>`;
  return out;
}

/* ------------------------------------------------------------- cleaning */

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const pointer = key => String(key).replace(/~/g, '~0').replace(/\//g, '~1');

export function cleanTheme(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    throw new Error('Expected a theme object');
  }
  const issues = [];
  const walk = (obj, path) => {
    for (const key of Object.keys(obj)) {
      const p = `${path}/${pointer(key)}`;
      if (RESERVED_KEYS.has(key)) {
        issues.push({ path: p, code: 'reserved-key' });
        continue;
      }
      const value = obj[key];
      if (value && typeof value === 'object') walk(value, p);
    }
  };
  walk(input, '');
  const asDict = v => (v && typeof v === 'object' && !Array.isArray(v) ? v : {});
  const asString = v => (typeof v === 'string' ? v : '');

  const tokens = {};
  for (const [key, value] of Object.entries(asDict(input.tokens))) {
    if (RESERVED_KEYS.has(key)) continue;
    if (TOKEN_NAME.test(key) && typeof value === 'string' && isValidCssValue(value)) {
      tokens[key] = value;
    } else {
      issues.push({ path: `/tokens/${pointer(key)}`, code: 'invalid-css' });
    }
  }
  const theme = { tokens, fonts: {}, icons: {}, css: '', header: '', footer: '' };
  for (const kind of ['fonts', 'icons']) {
    for (const [key, value] of Object.entries(asDict(input[kind]))) {
      if (RESERVED_KEYS.has(key)) continue;
      if (ASSET_NAME.test(key) && typeof value === 'string' && isPublicHttpsUrl(value)) {
        theme[kind][key] = value;
      } else {
        issues.push({ path: `/${kind}/${pointer(key)}`, code: 'invalid-asset' });
      }
    }
  }
  const cleaned = cleanCss(asString(input.css));
  theme.css = cleaned.css;
  for (let k = 0; k < cleaned.invalid; k++) issues.push({ path: '/css', code: 'invalid-css' });
  theme.header = sanitizeHtml(asString(input.header));
  theme.footer = sanitizeHtml(asString(input.footer));
  return { theme, issues };
}

/* ----------------------------------------------------------- source maps */

const B64_VALUES = new Map(
  [...'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'].map((c, i) => [c, i]),
);

function decodeVlqSegment(text) {
  const values = [];
  let shift = 0;
  let value = 0;
  for (const ch of text) {
    const digit = B64_VALUES.get(ch);
    if (digit === undefined) return null;
    value |= (digit & 31) << shift;
    if (digit & 32) {
      shift += 5;
    } else {
      values.push(value & 1 ? -(value >> 1) : value >> 1);
      value = 0;
      shift = 0;
    }
  }
  return shift === 0 ? values : null;
}

function decodeMapLines(mappings) {
  const lines = [];
  let source = 0;
  let originalLine = 0;
  let originalColumn = 0;
  let name = 0;
  for (const lineText of mappings.split(';')) {
    const segments = [];
    let generatedColumn = 0;
    if (lineText) {
      for (const segmentText of lineText.split(',')) {
        if (!segmentText) return null;
        const values = decodeVlqSegment(segmentText);
        if (!values || ![1, 4, 5].includes(values.length)) return null;
        generatedColumn += values[0];
        const segment = [generatedColumn];
        if (values.length >= 4) {
          source += values[1];
          originalLine += values[2];
          originalColumn += values[3];
          segment.push(source, originalLine, originalColumn);
        }
        if (values.length === 5) {
          name += values[4];
          segment.push(name);
        }
        segments.push(segment);
      }
    }
    lines.push(segments);
  }
  return lines;
}

function buildMap(obj, readRelative) {
  if (!obj || typeof obj !== 'object' || obj.version !== 3) return null;
  if (Array.isArray(obj.sections)) {
    const sections = [];
    for (const section of obj.sections) {
      const offset = section && section.offset;
      if (!offset || typeof offset.line !== 'number' || typeof offset.column !== 'number') return null;
      let child = null;
      if (section.map && typeof section.map === 'object') {
        child = buildMap(section.map, readRelative);
      } else if (typeof section.url === 'string') {
        const buf = readRelative(section.url.split(/[?#]/)[0]);
        if (buf) {
          try {
            child = buildMap(JSON.parse(buf.toString('utf8')), readRelative);
          } catch { child = null; }
        }
      }
      if (!child) return null;
      sections.push({ offset: { line: offset.line, column: offset.column }, map: child });
    }
    return { sections };
  }
  if (typeof obj.mappings !== 'string') return null;
  const lines = decodeMapLines(obj.mappings);
  if (!lines) return null;
  return {
    lines,
    sources: Array.isArray(obj.sources) ? obj.sources : [],
    names: Array.isArray(obj.names) ? obj.names : [],
    sourceRoot: typeof obj.sourceRoot === 'string' ? obj.sourceRoot : '',
  };
}

function loadSourceMap(file, content, readRelative) {
  let url = null;
  for (const m of content.matchAll(/sourceMappingURL=([^\s*]+)/g)) url = m[1];
  if (!url) return { status: 'missing-map' };
  let obj;
  if (/^data:/i.test(url)) {
    const m = /^data:([^,]*),([\s\S]*)$/i.exec(url);
    if (!m) return { status: 'invalid-map' };
    try {
      const text = /;base64/i.test(m[1])
        ? Buffer.from(m[2], 'base64').toString('utf8')
        : decodeURIComponent(m[2]);
      obj = JSON.parse(text);
    } catch {
      return { status: 'invalid-map' };
    }
  } else {
    const rel = posix.join(posix.dirname(file), url.split(/[?#]/)[0]);
    const buf = readRelative(rel);
    if (!buf) return { status: 'invalid-map' };
    try {
      obj = JSON.parse(buf.toString('utf8'));
    } catch {
      return { status: 'invalid-map' };
    }
  }
  const map = buildMap(obj, readRelative);
  return map ? { status: 'ok', map } : { status: 'invalid-map' };
}

function lookupMap(map, line, column) {
  let node = map;
  let row = line;
  let col = column;
  while (node.sections) {
    let best = null;
    for (const section of node.sections) {
      const o = section.offset;
      if (o.line < row || (o.line === row && o.column <= col)) {
        if (!best || o.line > best.offset.line
            || (o.line === best.offset.line && o.column > best.offset.column)) {
          best = section;
        }
      }
    }
    if (!best) return null;
    const relLine = row - best.offset.line;
    col = relLine === 0 ? col - best.offset.column : col;
    row = relLine;
    node = best.map;
  }
  const segments = node.lines[row];
  if (!segments) return null;
  let hit = null;
  for (const segment of segments) {
    if (segment[0] <= col) hit = segment;
    else break;
  }
  if (!hit || hit.length < 4) return null;
  const source = node.sources[hit[1]];
  if (typeof source !== 'string') return null;
  const joined = node.sourceRoot
    ? (node.sourceRoot.endsWith('/') ? node.sourceRoot + source : `${node.sourceRoot}/${source}`)
    : source;
  const out = { source: joined, line: hit[2], column: hit[3] };
  if (hit.length >= 5 && typeof node.names[hit[4]] === 'string') out.name = node.names[hit[4]];
  return out;
}

/* -------------------------------------------------------------- auditing */

function listFiles(root) {
  const files = new Set();
  const walk = dir => {
    let entries;
    try {
      entries = readdirSync(join(root, dir), { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const rel = dir ? `${dir}/${entry.name}` : entry.name;
      if (entry.isDirectory()) walk(rel);
      else if (entry.isFile()) files.add(rel);
    }
  };
  walk('');
  return files;
}

export function auditBuild(root) {
  const manifest = readJson(join(root, 'manifest.json'));
  if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest)) {
    throw new Error('Invalid manifest');
  }
  const modules = manifest.modules && typeof manifest.modules === 'object'
    && !Array.isArray(manifest.modules) ? manifest.modules : {};
  const entries = Array.isArray(manifest.entries)
    ? manifest.entries.filter(e => typeof e === 'string') : [];
  const entrySet = new Set(entries);
  const moduleKeys = Object.keys(modules).sort(cmp);
  const files = listFiles(root);
  const declared = new Set(['manifest.json']);

  const base = resolve(root);
  const cache = new Map();
  const readRelative = rel => {
    if (cache.has(rel)) return cache.get(rel);
    let buf = null;
    if (typeof rel === 'string' && rel && !rel.includes('\\') && !rel.includes('\0')
        && files.has(rel)) {
      const p = resolve(root, rel);
      if (p === base || p.startsWith(base + sep)) {
        try {
          buf = readFileSync(p);
        } catch {
          buf = null;
        }
      }
    }
    cache.set(rel, buf);
    return buf;
  };

  const missingFiles = [];
  const integrity = [];
  for (const key of moduleKeys) {
    const mod = modules[key];
    const file = mod && typeof mod === 'object' && typeof mod.file === 'string' ? mod.file : null;
    if (file !== null) declared.add(file);
    const buf = file === null ? null : readRelative(file);
    if (buf === null) {
      if (file !== null) {
        missingFiles.push({
          path: file,
          role: entrySet.has(key) ? 'entry' : 'module',
          module: key,
        });
      }
      continue;
    }
    const digest = mod.integrity;
    if (typeof digest !== 'string' || !digest) {
      if (entrySet.has(key) || mod.critical === true) {
        integrity.push({ module: key, status: 'missing' });
      }
      continue;
    }
    const algo = /^(sha256|sha384|sha512)-/.exec(digest);
    if (!algo) {
      integrity.push({ module: key, status: 'unsupported' });
      continue;
    }
    const actual = `${algo[1]}-${createHash(algo[1]).update(buf).digest('base64')}`;
    integrity.push({ module: key, status: digest === actual ? 'ok' : 'mismatch' });
  }
  for (const role of ['font', 'style', 'asset']) {
    const list = Array.isArray(manifest[`${role}s`]) ? manifest[`${role}s`] : [];
    for (const path of list) {
      if (typeof path !== 'string') continue;
      declared.add(path);
      if (readRelative(path) === null) missingFiles.push({ path, role });
    }
  }
  missingFiles.sort((a, b) => cmp(a.path, b.path)
    || cmp(a.role, b.role) || cmp(a.module ?? '', b.module ?? ''));

  const missingDependencies = [];
  const hasModule = key => Object.hasOwn(modules, key);
  for (const key of moduleKeys) {
    const mod = modules[key];
    const imports = mod && typeof mod === 'object' && Array.isArray(mod.imports) ? mod.imports : [];
    const seen = new Set();
    for (const dep of imports) {
      if (typeof dep !== 'string' || seen.has(dep)) continue;
      seen.add(dep);
      if (!hasModule(dep)) missingDependencies.push({ module: key, key: dep });
    }
  }
  const seenEntries = new Set();
  for (const key of entries) {
    if (seenEntries.has(key)) continue;
    seenEntries.add(key);
    if (!hasModule(key)) missingDependencies.push({ module: null, key });
  }
  missingDependencies.sort((a, b) => cmp(a.module ?? '', b.module ?? '') || cmp(a.key, b.key));

  const adjacency = {};
  for (const key of moduleKeys) {
    const mod = modules[key];
    const imports = mod && typeof mod === 'object' && Array.isArray(mod.imports) ? mod.imports : [];
    adjacency[key] = [...new Set(imports.filter(d => typeof d === 'string' && hasModule(d)))].sort(cmp);
  }
  const foundCycles = new Set();
  for (const start of moduleKeys) {
    const stack = [start];
    const onStack = new Set([start]);
    const dfs = node => {
      for (const next of adjacency[node]) {
        if (next === start) {
          foundCycles.add(stack.join('\0'));
        } else if (next > start && !onStack.has(next)) {
          stack.push(next);
          onStack.add(next);
          dfs(next);
          stack.pop();
          onStack.delete(next);
        }
      }
    };
    dfs(start);
  }
  const cycles = [...foundCycles].map(s => s.split('\0')).sort(cmpList);

  const mappings = [];
  for (const key of moduleKeys) {
    const mod = modules[key];
    const tokens = mod && typeof mod === 'object' && Array.isArray(mod.tokens)
      ? [...new Set(mod.tokens.filter(t => typeof t === 'string' && t))].sort(cmp) : [];
    if (!tokens.length) continue;
    const file = typeof mod.file === 'string' ? mod.file : null;
    const buf = file === null ? null : readRelative(file);
    const content = buf === null ? null : buf.toString('utf8');
    let mapState = null;
    for (const token of tokens) {
      const entry = { module: key, token, generated: null, original: null };
      mappings.push(entry);
      const at = content === null ? -1 : content.indexOf(token);
      if (at === -1) {
        entry.reason = 'missing-token';
        continue;
      }
      const before = content.slice(0, at);
      const line = before.split('\n').length - 1;
      const column = at - (before.lastIndexOf('\n') + 1);
      entry.generated = { line, column };
      if (mapState === null) mapState = loadSourceMap(file, content, readRelative);
      if (mapState.status !== 'ok') {
        entry.reason = mapState.status;
        continue;
      }
      const original = lookupMap(mapState.map, line, column);
      if (original) entry.original = original;
      else entry.reason = 'unmapped';
    }
  }

  const orphans = [...files]
    .filter(file => !declared.has(file) && !file.endsWith('.map'))
    .sort(cmp);

  return { orphans, missingFiles, missingDependencies, integrity, cycles, mappings };
}

/* ----------------------------------------------------------------- bench */

function bench() {
  const sample = readJson(new URL('./examples/theme.json', import.meta.url));
  for (let i = 0; i < 1000; i++) cleanTheme(sample);
  const dir = mkdtempSync(join(tmpdir(), 'themeshield-bench-'));
  try {
    for (const sub of ['chunks', 'styles', 'fonts', 'retired/old']) {
      mkdirSync(join(dir, sub), { recursive: true });
    }
    const modules = {};
    for (let i = 0; i < 408; i++) {
      const key = `m${String(i).padStart(3, '0')}`;
      const file = `chunks/${key}.js`;
      const content = `export const TOKEN_${i} = ${i};\n`;
      writeFileSync(join(dir, file), content);
      const imports = [];
      if (i < 407) imports.push(`m${String(i + 1).padStart(3, '0')}`);
      else imports.push('m000');
      modules[key] = {
        file,
        imports,
        tokens: [`TOKEN_${i}`],
        integrity: `sha256-${createHash('sha256').update(content).digest('base64')}`,
      };
    }
    writeFileSync(join(dir, 'styles/main.css'), '.base { color: #135; }\n');
    writeFileSync(join(dir, 'fonts/a.woff2'), 'font\n');
    writeFileSync(join(dir, 'retired/old/mark.txt'), 'retired artwork\n');
    writeFileSync(join(dir, 'manifest.json'), JSON.stringify({
      entries: ['m000'],
      fonts: ['fonts/a.woff2'],
      styles: ['styles/main.css'],
      modules,
    }));
    auditBuild(dir);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
  const maxRss = process.resourceUsage().maxRSS;
  return {
    configs: 1000,
    modules: 408,
    seconds: (performance.now() - started) / 1000,
    rss_bytes: process.platform === 'darwin' ? maxRss : maxRss * 1024,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [command, input] = process.argv.slice(2);
  try {
    let result;
    if (command === 'clean' && input) result = cleanTheme(readJson(input));
    else if (command === 'audit' && input) result = auditBuild(input);
    else if (command === 'bench' && !input) result = bench();
    else throw new Error('Usage: themeshield.mjs clean <config> | audit <build> | bench');
    console.log(JSON.stringify(result));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
