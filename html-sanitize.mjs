import { isSafePageUrl } from './url-guard.mjs';

const NAMED_ENTITIES = new Map(Object.entries({
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©', reg: '®',
  trade: '™', hellip: '…', mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”',
  laquo: '«', raquo: '»', times: '×', divide: '÷', deg: '°', plusmn: '±', micro: 'µ', para: '¶',
  middot: '·', bull: '•', nbsp: ' ', thinsp: ' ', ensp: ' ', emsp: ' ',
  fnof: 'ƒ', euro: '€', pound: '£', yen: '¥', cent: '¢', sect: '§', pilcrow: '¶', dagger: '†',
  Dagger: '‡', permil: '‰', larr: '←', uarr: '↑', rarr: '→', darr: '↓', harr: '↔',
  weierp: '℘', image: 'ℑ', real: 'ℜ', alefsym: 'ℵ', and: '∧', or: '∨', not: '¬',
  cap: '∩', cup: '∪', int: '∫', there4: '∴', sim: '∼', cong: '≅', asymp: '≈', ne: '≠',
  equiv: '≡', le: '≤', ge: '≥', sub: '⊂', sup: '⊃', nsub: '⊄', sube: '⊆', supe: '⊇',
  oplus: '⊕', otimes: '⊗', perp: '⊥', sdot: '⋅', alpha: 'α', beta: 'β', gamma: 'γ',
  delta: 'δ', epsilon: 'ε', zeta: 'ζ', eta: 'η', theta: 'θ', iota: 'ι', kappa: 'κ',
  lambda: 'λ', mu: 'μ', nu: 'ν', xi: 'ξ', pi: 'π', rho: 'ρ', sigma: 'σ', tau: 'τ',
  upsilon: 'υ', phi: 'φ', chi: 'χ', psi: 'ψ', omega: 'ω',
}));

export function decodeHtmlEntities(input) {
  return String(input ?? '').replace(/&(#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]{1,31});?/g, (match, body) => {
    if (body[0] === '#') {
      const code = body[1].toLowerCase() === 'x' ? Number.parseInt(body.slice(2), 16) : Number.parseInt(body.slice(1), 10);
      if (Number.isInteger(code) && code >= 0 && code <= 0x10ffff && !(code >= 0xd800 && code <= 0xdfff)) {
        try { return String.fromCodePoint(code); } catch { return match; }
      }
      return match;
    }
    return NAMED_ENTITIES.get(body.toLowerCase()) ?? match;
  });
}

export function escapeHtmlText(value) {
  return String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function escapeAttr(value) {
  return escapeHtmlText(value).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

const ALLOWED_TAGS = new Set([
  'p', 'br', 'strong', 'b', 'em', 'i', 'u', 's', 'del', 'ins', 'mark', 'small', 'sub', 'sup',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'blockquote', 'pre',
  'code', 'hr', 'a', 'img', 'span', 'div', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td',
  'caption', 'colgroup', 'col', 'figure', 'figcaption',
]);
const VOID_TAGS = new Set([
  'br', 'hr', 'img', 'col', 'area', 'base', 'embed', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr',
]);
const DANGER_SUBTREE = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'svg', 'math', 'template',
  'noscript', 'noembed', 'noframes', 'frame', 'frameset', 'portal', 'dialog',
]);
const GLOBAL_ATTRS = new Set(['class', 'title', 'id', 'lang', 'dir', 'aria-label', 'aria-hidden']);
const DIMENSION_RE = /^\d{1,5}(?:\.\d+)?(?:%|px|em|rem|vh|vw)?$/;

function parseTag(source, start) {
  let i = start + 1;
  const closing = source[i] === '/';
  if (closing) i++;
  const nameStart = i;
  while (i < source.length && /[A-Za-z0-9:-]/.test(source[i])) i++;
  const name = source.slice(nameStart, i);
  if (!name) return null;
  const attrs = [];
  let selfClosing = false;
  while (i < source.length) {
    const ch = source[i];
    if (ch === '>') { i++; break; }
    if (ch === '/' && /^\s*>/.test(source.slice(i + 1))) {
      selfClosing = true;
      i = source.indexOf('>', i) + 1;
      break;
    }
    if (/\s/.test(ch)) { i++; continue; }
    const attrStart = i;
    while (i < source.length && !/[\s=<>"]/.test(source[i])) i++;
    const attrName = source.slice(attrStart, i);
    let value = '';
    while (i < source.length && /\s/.test(source[i])) i++;
    if (source[i] === '=') {
      i++;
      while (i < source.length && /\s/.test(source[i])) i++;
      if (source[i] === '"' || source[i] === "'") {
        const quote = source[i++];
        const valueStart = i;
        while (i < source.length && source[i] !== quote) i++;
        value = source.slice(valueStart, i);
        if (source[i] === quote) i++;
      } else {
        const valueStart = i;
        while (i < source.length && !/[\s>]/.test(source[i])) i++;
        value = source.slice(valueStart, i);
      }
    }
    if (attrName) attrs.push({ name: attrName, value });
  }
  return { end: i, name, attrs, closing, selfClosing };
}

function cleanAttributes(tag, attrs) {
  const out = [];
  const push = (name, value) => out.push(`${name}="${escapeAttr(value)}"`);
  for (const attr of attrs) {
    const name = String(attr.name || '').toLowerCase();
    const value = decodeHtmlEntities(attr.value || '');
    if (!name || name.startsWith('on') || name === 'style' || name.startsWith('xmlns')) continue;
    if (GLOBAL_ATTRS.has(name)) {
      if (name === 'aria-hidden' && !/^(true|false)$/i.test(value.trim())) continue;
      push(name, value);
      continue;
    }
    if ((name === 'width' || name === 'height') && DIMENSION_RE.test(value.trim())) {
      push(name, value.trim());
      continue;
    }
    if (tag === 'a') {
      if (name === 'href') {
        const url = value.trim();
        if (isSafePageUrl(url)) push('href', url);
      } else if (name === 'target' && ['_blank', '_self', '_parent', '_top'].includes(value.trim().toLowerCase())) {
        push('target', value.trim().toLowerCase());
      } else if (name === 'rel') {
        const rel = value.toLowerCase().split(/\s+/).filter(x => ['noopener', 'noreferrer', 'nofollow'].includes(x));
        if (rel.length) push('rel', [...new Set(rel)].join(' '));
      }
    } else if (tag === 'img') {
      if (name === 'src') {
        const url = value.trim();
        if (isSafePageUrl(url)) push('src', url);
      } else if (name === 'alt') push('alt', value);
      else if ((name === 'width' || name === 'height') && DIMENSION_RE.test(value.trim())) push(name, value.trim());
    } else if (tag === 'td' || tag === 'th') {
      if ((name === 'colspan' || name === 'rowspan') && /^[1-9]\d{0,2}$/.test(value.trim())) push(name, value.trim());
    } else if (tag === 'ol' && name === 'start' && /^-?\d{1,6}$/.test(value.trim())) {
      push('start', value.trim());
    }
  }
  return out.join(' ');
}

export function sanitizeHtml(input) {
  const source = String(input ?? '');
  let out = '';
  let i = 0;
  let skipDepth = 0;
  const openCounts = new Map();
  while (i < source.length) {
    if (source[i] !== '<') {
      let next = source.indexOf('<', i);
      if (next < 0) next = source.length;
      if (skipDepth === 0) out += escapeHtmlText(decodeHtmlEntities(source.slice(i, next)));
      i = next;
      continue;
    }
    if (source.startsWith('<!--', i)) {
      const end = source.indexOf('-->', i + 4);
      i = end < 0 ? source.length : end + 3;
      continue;
    }
    if (source.startsWith('<![CDATA[', i)) {
      const end = source.indexOf(']]>', i + 9);
      i = end < 0 ? source.length : end + 3;
      continue;
    }
    if (source.startsWith('<!', i) || source.startsWith('<?', i)) {
      const end = source.indexOf('>', i);
      i = end < 0 ? source.length : end + 1;
      continue;
    }
    const tag = parseTag(source, i);
    if (!tag) {
      if (skipDepth === 0) out += escapeHtmlText(source[i]);
      i++;
      continue;
    }
    i = tag.end;
    const name = tag.name.toLowerCase();
    if (skipDepth > 0) {
      if (tag.closing) skipDepth = Math.max(0, skipDepth - 1);
      else if (!tag.selfClosing && !VOID_TAGS.has(name)) skipDepth++;
      continue;
    }
    if (tag.closing) {
      if (ALLOWED_TAGS.has(name) && (openCounts.get(name) || 0) > 0) {
        openCounts.set(name, openCounts.get(name) - 1);
        if (!VOID_TAGS.has(name)) out += `</${name}>`;
      }
      continue;
    }
    if (DANGER_SUBTREE.has(name)) {
      if (name === 'script' || name === 'style') {
        const closeRe = new RegExp(`</${name}(?:\\s[^>]*)?>`, 'i');
        const rest = source.slice(i);
        const close = closeRe.exec(rest);
        i = close ? i + close.index + close[0].length : source.length;
      } else {
        skipDepth = 1;
      }
      continue;
    }
    if (!ALLOWED_TAGS.has(name)) continue;
    const attrs = cleanAttributes(name, tag.attrs);
    if ((name === 'a' && !/\shref="/.test(attrs) && !attrs.startsWith('href="'))) continue;
    if (name === 'img' && !/\ssrc="/.test(attrs) && !attrs.startsWith('src="')) continue;
    if (!VOID_TAGS.has(name)) openCounts.set(name, (openCounts.get(name) || 0) + 1);
    out += `<${name}${attrs ? ' ' + attrs : ''}>`;
  }
  return out;
}
