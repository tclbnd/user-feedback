// Rich-text sanitizer for patrol bulletins / habitat warnings.
//
// A real markup tokenizer builds a tree: comments/CDATA/declarations/PIs are
// dropped, dangerous elements (including raw-text ones such as <script>) are
// removed with their complete subtree using HTML-aware closing-tag scanning
// (so entity-escaped closing marks inside a real dangerous tag cannot close it
// early). Text nodes are then decoded through multi-round HTML5 entity
// decoding to a fixed point and re-parsed, which strips entity-disguised
// dangerous subtrees while restoring encoded whitelisted markup. Output is
// safely escaped and only whitelisted tags/attributes are serialized.

import { decodeEntitiesDeep } from './entities.mjs';
import { validateEndpoint } from './urlcheck.mjs';

const DANGEROUS_TAGS = new Set([
  'applet', 'audio', 'base', 'button', 'embed', 'form', 'frame', 'frameset',
  'iframe', 'input', 'link', 'math', 'meta', 'noembed', 'noframes',
  'noscript', 'object', 'option', 'plaintext', 'script', 'select', 'style',
  'svg', 'template', 'textarea', 'title', 'video', 'xmp',
]);
const VOID_TAGS = new Set(['br', 'hr', 'img', 'input', 'link', 'meta', 'base', 'embed', 'area', 'col', 'wbr', 'source', 'track', 'param']);
const VOID_WHITELIST = new Set(['br', 'hr', 'img']);

const WHITELIST_TAGS = new Set([
  'a', 'b', 'blockquote', 'br', 'caption', 'code', 'dd', 'div', 'dl', 'dt',
  'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'li', 'ol',
  'p', 'pre', 's', 'small', 'span', 'strong', 'sub', 'sup', 'table', 'tbody',
  'td', 'th', 'thead', 'tfoot', 'tr', 'u', 'ul',
]);
const WHITELIST_ATTRS = new Set([
  'alt', 'aria-label', 'class', 'colspan', 'dir', 'height', 'id', 'lang',
  'role', 'rowspan', 'scope', 'title', 'width',
]);

const RE_CTRL = /[\x00-\x1f\x7f]/;
const RE_CF = /\p{Cf}/u;
const RE_HASH_ANCHOR = /^#[\w.-]+$/;

function escapeText(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
function escapeAttr(s) {
  return escapeText(s).replace(/"/g, '&quot;');
}

function isNameChar(c) {
  return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9');
}

// Parse a markup token starting at src[i] where src[i] === '<'.
// Returns a token object or null when the '<' does not start markup.
function parseMarkupAt(src, i) {
  const n = src.length;
  if (src.startsWith('<!--', i)) {
    const end = src.indexOf('-->', i + 4);
    return { kind: 'comment', next: end === -1 ? n : end + 3 };
  }
  if (src.startsWith('<![CDATA[', i)) {
    const end = src.indexOf(']]>', i + 9);
    return { kind: 'cdata', next: end === -1 ? n : end + 3 };
  }
  if (src[i + 1] === '!') {
    const gt = src.indexOf('>', i + 2);
    return { kind: 'decl', next: gt === -1 ? n : gt + 1 };
  }
  if (src[i + 1] === '?') {
    let end = src.indexOf('?>', i + 2);
    if (end === -1) end = src.indexOf('>', i + 2);
    return { kind: 'pi', next: end === -1 ? n : end + (src[end] === '?' ? 2 : 1) };
  }
  if (src[i + 1] === '/') {
    let j = i + 2;
    let name = '';
    while (j < n && isNameChar(src[j])) { name += src[j]; j += 1; }
    if (!name) return null;
    const gt = src.indexOf('>', j);
    return { kind: 'close', name: name.toLowerCase(), next: gt === -1 ? n : gt + 1 };
  }
  // Opening tag.
  let j = i + 1;
  let name = '';
  while (j < n && isNameChar(src[j])) { name += src[j]; j += 1; }
  if (!name) return null;
  const attrs = [];
  let selfClose = false;
  while (j < n) {
    const c = src[j];
    if (c === '>') { j += 1; break; }
    if (c === '/' && src[j + 1] === '>') { selfClose = true; j += 2; break; }
    if (/\s/.test(c)) { j += 1; continue; }
    // Attribute name.
    let an = '';
    while (j < n && !/[\s=/>]/.test(src[j])) { an += src[j]; j += 1; }
    if (!an) { j += 1; continue; }
    let av = '';
    while (j < n && /\s/.test(src[j])) j += 1;
    if (src[j] === '=') {
      j += 1;
      while (j < n && /\s/.test(src[j])) j += 1;
      if (src[j] === '"' || src[j] === "'") {
        const q = src[j];
        j += 1;
        const start = j;
        while (j < n && src[j] !== q) j += 1;
        av = src.slice(start, j);
        if (src[j] === q) j += 1;
      } else {
        const start = j;
        while (j < n && !/[\s>]/.test(src[j])) j += 1;
        av = src.slice(start, j);
      }
    }
    attrs.push({ name: an, value: av });
  }
  return { kind: 'open', name: name.toLowerCase(), attrs, selfClose, next: j };
}

// Consume a complete dangerous subtree from just after its opening tag.
// Tag-aware scanning on the ORIGINAL source means entity-escaped closing
// marks (e.g. &lt;/script&gt;) never match the literal close. Same-name
// nesting is depth counted. For conventionally void tags with no explicit
// close, only the opening tag is consumed; unclosed container tags consume
// to EOF (the whole remainder is unsafe).
function skipDangerousRange(src, name, from, selfClose) {
  if (selfClose) return from;
  const voidConventional = VOID_TAGS.has(name);
  let depth = 1;
  let i = from;
  const n = src.length;
  while (i < n) {
    if (src[i] !== '<') { i += 1; continue; }
    const tok = parseMarkupAt(src, i);
    if (!tok) { i += 1; continue; }
    if (tok.kind === 'open' && tok.name === name && !tok.selfClose) {
      depth += 1;
    } else if (tok.kind === 'close' && tok.name === name) {
      depth -= 1;
      if (depth === 0) return tok.next;
    }
    i = tok.next;
  }
  return voidConventional ? from : n;
}

// Build a lightweight node tree from HTML source.
export function parseHtmlToNodes(src) {
  const root = [];
  const stack = [{ name: '#root', children: root }];
  let i = 0;
  const n = src.length;
  let textStart = 0;
  const top = () => stack[stack.length - 1];
  const flushText = (end) => {
    if (end > textStart) {
      const raw = src.slice(textStart, end);
      if (raw.length) top().children.push({ type: 'text', raw });
    }
  };
  while (i < n) {
    if (src[i] !== '<') { i += 1; continue; }
    const tok = parseMarkupAt(src, i);
    if (!tok) { i += 1; continue; }
    flushText(i);
    if (tok.kind === 'comment' || tok.kind === 'cdata' || tok.kind === 'decl' || tok.kind === 'pi') {
      i = tok.next;
      textStart = i;
      continue;
    }
    if (tok.kind === 'close') {
      let idx = -1;
      for (let s = stack.length - 1; s >= 1; s -= 1) {
        if (stack[s].name === tok.name) { idx = s; break; }
      }
      if (idx !== -1) stack.length = idx; // pop the matching element (and any unclosed children)
      i = tok.next;
      textStart = i;
      continue;
    }
    // open tag
    if (DANGEROUS_TAGS.has(tok.name)) {
      i = skipDangerousRange(src, tok.name, tok.next, tok.selfClose);
      textStart = i;
      continue; // dangerous element and its complete subtree discarded
    }
    const node = { type: 'element', name: tok.name, attrs: tok.attrs, children: [], danger: false };
    top().children.push(node);
    const isVoid = tok.selfClose || VOID_TAGS.has(tok.name);
    if (!isVoid) stack.push(node);
    i = tok.next;
    textStart = i;
  }
  flushText(n);
  return root;
}

// Decode text nodes to fixed point and re-parse any disguised markup.
function expandTextNodes(nodes) {
  const out = [];
  for (const node of nodes) {
    if (node.type === 'text') {
      const decoded = decodeEntitiesDeep(node.raw);
      out.push(...parseHtmlToNodes(decoded));
    } else {
      node.children = expandTextNodes(node.children);
      out.push(node);
    }
  }
  return out;
}

function hrefAllowed(value) {
  if (RE_HASH_ANCHOR.test(value)) return true;
  return validateEndpoint(value, { relativeAllowed: true });
}

function sanitizeAttributes(tag, attrs) {
  const seen = new Set();
  const kept = [];
  for (const a of attrs) {
    const name = String(a.name || '').toLowerCase();
    if (!name || seen.has(name)) continue; // duplicate attributes: first wins
    seen.add(name);
    if (name.startsWith('on') || name === 'style') continue;
    const value = decodeEntitiesDeep(String(a.value ?? ''));
    if (RE_CTRL.test(value) || RE_CF.test(value)) continue; // control/format-char attributes
    if (name === 'href') {
      if (tag !== 'a' || !hrefAllowed(value)) continue;
    } else if (name === 'src') {
      if (tag !== 'img' || !validateEndpoint(value, { relativeAllowed: true })) continue;
    } else if (!WHITELIST_ATTRS.has(name)) {
      continue;
    }
    kept.push(` ${name}="${escapeAttr(value)}"`);
  }
  return kept.join('');
}

function serializeNodes(nodes, out) {
  for (const node of nodes) {
    if (node.type === 'text') {
      out.push(escapeText(node.raw));
      continue;
    }
    if (node.danger) continue; // dangerous element and its complete subtree
    if (!WHITELIST_TAGS.has(node.name)) {
      // Unknown non-dangerous tag: unwrap, keep sanitized children.
      serializeNodes(node.children, out);
      continue;
    }
    const attrText = sanitizeAttributes(node.name, node.attrs);
    if (VOID_WHITELIST.has(node.name)) {
      out.push(`<${node.name}${attrText}>`);
    } else {
      out.push(`<${node.name}${attrText}>`);
      serializeNodes(node.children, out);
      out.push(`</${node.name}>`);
    }
  }
}

export function cleanPatrolHtml(input) {
  if (typeof input !== 'string') return '';
  const tree = expandTextNodes(parseHtmlToNodes(input));
  const out = [];
  serializeNodes(tree, out);
  return out.join('');
}
