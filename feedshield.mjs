import { readFileSync, readdirSync, lstatSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

/* ================================================================== */
/* Public HTTPS address rules                                          */
/* ================================================================== */

const CONTROL_RE = /[\s\\\u0000-\u001f\u007f]/
const LOCAL_SUFFIXES = ['.localhost', '.local', '.internal', '.lan', '.home'];

function isPublicIPv4(host) {
  const parts = host.split('.');
  if (parts.length !== 4) return false;
  const nums = [];
  for (const part of parts) {
    if (!/^\d+$/.test(part) || (part.length > 1 && part.startsWith('0'))) return false;
    const value = Number(part);
    if (value > 255) return false;
    nums.push(value);
  }
  const a = nums[0];
  const b = nums[1];
  const c = nums[2];
  if (a === 0) return false;                    // "this" network
  if (a === 10) return false;                   // private
  if (a === 127) return false;                  // loopback
  if (a === 169 && b === 254) return false;     // link local
  if (a === 172 && b >= 16 && b <= 31) return false; // private
  if (a === 192 && b === 168) return false;     // private
  if (a === 100 && b >= 64 && b <= 127) return false; // shared/CGNAT
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return false; // examples/tests
  if (a === 198 && (b === 18 || b === 19)) return false; // benchmarking
  if (a === 198 && b === 51 && c === 100) return false; // documentation
  if (a === 203 && b === 0 && c === 113) return false; // documentation
  if (a >= 224) return false;                   // multicast and reserved
  return true;
}

function parseIPv6(host) {
  let h = host;
  let embeddedV4 = null;
  const lastColon = h.lastIndexOf(':');
  if (lastColon !== -1 && h.slice(lastColon + 1).indexOf('.') !== -1) {
    embeddedV4 = h.slice(lastColon + 1);
    const v4parts = embeddedV4.split('.');
    if (v4parts.length !== 4 || v4parts.some(p => !/^\d{1,3}$/.test(p) || Number(p) > 255)) return null;
    const p = v4parts.map(Number);
    const hi = ((p[0] << 8) | p[1]) >>> 0;
    const lo = ((p[2] << 8) | p[3]) >>> 0;
    h = h.slice(0, lastColon + 1) + hi.toString(16) + ':' + lo.toString(16);
  }
  const halves = h.split('::');
  if (halves.length > 2) return null;
  const head = halves[0] === '' ? [] : halves[0].split(':');
  const tail = halves.length === 2 && halves[1] !== '' ? halves[1].split(':') : [];
  if (halves.length === 1) {
    if (head.length !== 8) return null;
  } else if (head.length + tail.length > 7) {
    return null;
  }
  const groups = [];
  for (const g of head) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
    groups.push(parseInt(g, 16));
  }
  while (groups.length < 8 - tail.length) groups.push(0);
  for (const g of tail) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
    groups.push(parseInt(g, 16));
  }
  if (groups.length !== 8) return null;
  return { groups, embeddedV4 };
}

function isPublicIPv6(host) {
  if (host.indexOf('%') !== -1) return false; // scoped/zone identifiers
  const parsed = parseIPv6(host);
  if (!parsed) return false;
  const g = parsed.groups;
  if (parsed.embeddedV4 !== null) {
    const a = (g[6] >> 8) & 0xff;
    const b = g[6] & 0xff;
    const c = (g[7] >> 8) & 0xff;
    const d = g[7] & 0xff;
    return isPublicIPv4(a + '.' + b + '.' + c + '.' + d);
  }
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0 &&
      g[6] === 0 && (g[7] === 0 || g[7] === 1)) {
    return false; // :: and ::1
  }
  if ((g[0] & 0xfe00) === 0xfc00) return false; // unique local fc00::/7
  if ((g[0] & 0xffc0) === 0xfe80) return false; // link local fe80::/10
  if ((g[0] & 0xffc0) === 0xfec0) return false; // site local fec0::/10
  if (g[0] >= 0xff00) return false;             // multicast
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false; // documentation
  if (g[0] === 0x0100 && g[1] === 0 && g[2] === 0 && g[3] === 0) return false; // discard
  return true;
}

function isPublicHostname(host) {
  if (host.length === 0 || host.length > 253) return false;
  const lower = host.toLowerCase();
  if (lower === 'localhost') return false;
  for (const suffix of LOCAL_SUFFIXES) {
    if (lower.endsWith(suffix)) return false;
  }
  if (lower.indexOf('.') === -1) return false; // single-label hosts
  const labels = lower.split('.');
  for (const label of labels) {
    if (label.length === 0 || label.length > 63) return false;
    if (!/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(label)) return false;
  }
  if (/^\d+$/.test(labels[labels.length - 1])) return false; // numeric TLD
  return true;
}

function pathHasTraversal(path) {
  let decoded = path;
  for (let i = 0; i < 8; i++) {
    const next = decoded.replace(/%[0-9a-fA-F]{2}/g, m =>
      String.fromCharCode(parseInt(m.slice(1), 16)));
    if (next === decoded) break;
    decoded = next;
  }
  return decoded.split(/[\/\\]/).some(segment => segment === '..');
}

export function isSafeHttpsAddress(raw) {
  if (typeof raw !== 'string' || !raw.startsWith('https://')) return false;
  if (CONTROL_RE.test(raw)) return false; // no whitespace, controls or backslashes
  const rest = raw.slice(8);
  if (!rest) return false;
  const cut = rest.search(/[\/?#]/);
  const authority = cut === -1 ? rest : rest.slice(0, cut);
  const tail = cut === -1 ? '' : rest.slice(cut);
  if (!authority || authority.indexOf('@') !== -1) return false; // user info, even empty
  let host;
  let port = null;
  if (authority.startsWith('[')) {
    const close = authority.indexOf(']');
    if (close === -1) return false;
    host = authority.slice(1, close);
    const after = authority.slice(close + 1);
    if (after !== '') {
      if (!after.startsWith(':')) return false;
      port = after.slice(1);
    }
    if (!isPublicIPv6(host)) return false;
  } else {
    const colon = authority.indexOf(':');
    if (colon !== -1) {
      if (authority.indexOf(':', colon + 1) !== -1) return false; // bare IPv6
      host = authority.slice(0, colon);
      port = authority.slice(colon + 1);
    } else {
      host = authority;
    }
    if (!host) return false;
    if (/^\d{1,3}(\.\d{1,3}){3}$/.test(host)) {
      if (!isPublicIPv4(host)) return false;
    } else if (/^\d+$/.test(host)) {
      return false;
    } else if (!isPublicHostname(host)) {
      return false;
    }
  }
  if (port !== null && (!/^\d{1,5}$/.test(port) || Number(port) > 65535)) return false;
  const queryCut = tail.search(/[?#]/);
  const pathOnly = queryCut === -1 ? tail : tail.slice(0, queryCut);
  if (pathHasTraversal(pathOnly)) return false;
  return true;
}

/* ================================================================== */
/* Recursive entity decoding for link values                          */
/* ================================================================== */

const NAMED_ENTITIES = {
  amp: '&', colon: ':', tab: '\t', newline: '\n', quot: '"',
  apos: "'", lt: '<', gt: '>', sol: '/', period: '.', commat: '@',
};

function decodeAddressEntities(value) {
  let current = value;
  for (let guard = 0; guard < 12; guard++) {
    const firstPass = guard === 0;
    let changed = false;
    let out = '';
    let i = 0;
    while (i < current.length) {
      if (current[i] !== '&') {
        out += current[i];
        i++;
        continue;
      }
      const numeric = /^&#([xX]?[0-9a-fA-F]+);?/.exec(current.slice(i));
      if (numeric) {
        const token = numeric[1];
        const code = token[0] === 'x' || token[0] === 'X'
          ? parseInt(token.slice(1), 16)
          : parseInt(token, 10);
        if (!Number.isFinite(code) || code > 0x10ffff || (code >= 0xd800 && code <= 0xdfff)) return null;
        out += String.fromCodePoint(code);
        i += numeric[0].length;
        changed = true;
        continue;
      }
      const named = /^&([a-zA-Z][a-zA-Z0-9]*);?/.exec(current.slice(i));
      if (named) {
        const replacement = NAMED_ENTITIES[named[1].toLowerCase()];
        if (replacement !== undefined) {
          out += replacement;
          i += named[0].length;
          changed = true;
          continue;
        }
        // On the first pass an entity-shaped token that is not a known
        // entity makes the whole address untrusted. After a decoding pass,
        // a bare '&' followed by letters is ordinary URL text.
        if (firstPass) return null;
      } else if (firstPass && /^&#/.test(current.slice(i))) {
        return null; // malformed numeric entity in the original input
      }
      out += current[i]; // a bare ampersand is an ordinary URL character
      i++;
    }
    current = out;
    if (!changed) break; // a pass without decoding cannot introduce new entities
  }
  return current;
}

function safeLinkValue(raw) {
  const decoded = decodeAddressEntities(raw);
  if (decoded === null) return null;
  if (decoded.startsWith('#')) {
    if (decoded === '#') return decoded;
    return CONTROL_RE.test(decoded.slice(1)) ? null : decoded;
  }
  return isSafeHttpsAddress(decoded) ? decoded : null;
}

/* ================================================================== */
/* HTML sanitizer                                                      */
/* ================================================================== */

const ALLOWED_TAGS = new Set(
  'p div span br hr strong b em i u s blockquote pre code ul ol li a img h1 h2 h3 h4'.split(' '));
const VOID_TAGS = new Set(['br', 'hr', 'img']);
const FORBIDDEN_TAGS = new Set(
  'script style iframe object embed svg math template audio video form textarea noscript'.split(' '));
const GLOBAL_ATTRS = new Set(['title', 'alt', 'lang', 'dir', 'class']);
const TAG_ATTRS = { a: new Set(['href']), img: new Set(['src']) };
const WS_RE = /\s/;
// HTML optional-close groups: opening a peer implicitly closes the open element.
const AUTO_CLOSE = new Map([
  ['li', new Set(['li'])],
  ['p', new Set(['p'])],
  ['option', new Set(['option'])],
  ['thead', new Set(['tbody', 'tfoot'])],
  ['tbody', new Set(['tbody', 'tfoot'])],
  ['tfoot', new Set(['tbody'])],
  ['tr', new Set(['tr'])],
  ['td', new Set(['td', 'th'])],
  ['th', new Set(['td', 'th'])],
  ['h1', new Set(['h1', 'h2', 'h3', 'h4'])],
  ['h2', new Set(['h1', 'h2', 'h3', 'h4'])],
  ['h3', new Set(['h1', 'h2', 'h3', 'h4'])],
  ['h4', new Set(['h1', 'h2', 'h3', 'h4'])],
]);

function tokenize(html) {
  const tokens = [];
  const n = html.length;
  let i = 0;
  let text = '';
  const flushText = () => {
    if (text) {
      tokens.push({ type: 'text', value: text });
      text = '';
    }
  };
  while (i < n) {
    if (html[i] !== '<') {
      text += html[i++];
      continue;
    }
    if (html.startsWith('<!--', i)) {
      flushText();
      const endNormal = html.indexOf('-->', i + 4);
      const endBang = html.indexOf('--!>', i + 4);
      let end = -1;
      let length = 3;
      if (endBang !== -1 && (endNormal === -1 || endBang < endNormal)) {
        end = endBang;
        length = 4;
      } else if (endNormal !== -1) {
        end = endNormal;
      }
      i = end === -1 ? n : end + length; // comments disappear
      continue;
    }
    if (html.startsWith('<!', i)) {
      flushText(); // declarations
      const end = html.indexOf('>', i + 2);
      i = end === -1 ? n : end + 1;
      continue;
    }
    if (html[i + 1] === '?') {
      flushText(); // processing instructions
      const pi = html.indexOf('?>', i + 2);
      if (pi !== -1) {
        i = pi + 2;
        continue;
      }
      const gt = html.indexOf('>', i + 2);
      i = gt === -1 ? n : gt + 1;
      continue;
    }
    const rest = html.slice(i);
    const closeMatch = /^<\/\s*([a-zA-Z][a-zA-Z0-9-]*)/.exec(rest);
    if (closeMatch) {
      flushText();
      const name = closeMatch[1].toLowerCase();
      const gt = html.indexOf('>', i + closeMatch[0].length);
      tokens.push({ type: 'close', name });
      i = gt === -1 ? n : gt + 1;
      continue;
    }
    const openMatch = /^<([a-zA-Z][a-zA-Z0-9-]*)/.exec(rest);
    if (!openMatch) {
      text += html[i++];
      continue;
    }
    flushText();
    const name = openMatch[1].toLowerCase();
    let j = i + openMatch[0].length;
    const attrs = [];
    const seenAttrs = new Set();
    let selfClose = false;
    let terminated = false;
    while (j < n) {
      while (j < n && WS_RE.test(html[j])) j++;
      if (j >= n) break;
      if (html[j] === '>') {
        j++;
        terminated = true;
        break;
      }
      if (html[j] === '/') {
        selfClose = true;
        j++;
        continue;
      }
      const nameMatch = /^[^\s=/>]+/.exec(html.slice(j));
      if (!nameMatch) {
        j++;
        continue;
      }
      const attrName = nameMatch[0].toLowerCase();
      j += nameMatch[0].length;
      while (j < n && WS_RE.test(html[j])) j++;
      let attrValue = '';
      if (html[j] === '=') {
        j++;
        while (j < n && WS_RE.test(html[j])) j++;
        if (html[j] === '"' || html[j] === "'") {
          const quote = html[j++];
          const start = j;
          while (j < n && html[j] !== quote) j++;
          attrValue = html.slice(start, j);
          if (j < n) j++;
        } else {
          const start = j;
          while (j < n && !WS_RE.test(html[j]) && html[j] !== '>' && html[j] !== '/') j++;
          attrValue = html.slice(start, j);
        }
      }
      if (!seenAttrs.has(attrName)) {
        seenAttrs.add(attrName);
        attrs.push([attrName, attrValue]);
      }
    }
    if (!terminated) {
      i = n; // malformed markup with no closing '>' disappears
      continue;
    }
    if (FORBIDDEN_TAGS.has(name)) {
      if (name !== 'embed') {
        const closing = new RegExp('</\\s*' + name + '\\s*>', 'i').exec(html.slice(j));
        i = closing ? j + closing.index + closing[0].length : n;
      } else {
        i = j; // embed is an empty element
      }
      continue;
    }
    tokens.push({ type: 'open', name, attrs, selfClose });
    i = j;
  }
  flushText();
  return tokens;
}

function escapeAttr(value) {
  return value.replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function escapeLinkAttr(value) {
  // link values have already been entity-decoded; only quote and angle brackets
  // need escaping so a decoded '&' is not turned back into '&amp;'
  return value.replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function serializeOpen(name, attrs) {
  const allowed = new Set(GLOBAL_ATTRS);
  const extra = TAG_ATTRS[name];
  if (extra) for (const attr of extra) allowed.add(attr);
  const parts = [];
  for (const pair of attrs) {
    const attrName = pair[0];
    const rawValue = pair[1];
    if (!allowed.has(attrName)) continue;
    if (attrName === 'href' || attrName === 'src') {
      // duplicate attributes keep only the first occurrence
      const safe = safeLinkValue(rawValue);
      if (safe === null) continue;
      parts.push(attrName + '="' + escapeLinkAttr(safe) + '"');
    } else {
      parts.push(attrName + '="' + escapeAttr(rawValue) + '"');
    }
  }
  return '<' + name + (parts.length ? ' ' + parts.join(' ') : '') + '>';
}

export function sanitizeHtml(input) {
  const stack = [];
  let out = '';
  for (const token of tokenize(input)) {
    if (token.type === 'text') {
      out += token.value;
    } else if (token.type === 'open') {
      if (!ALLOWED_TAGS.has(token.name)) continue; // unknown tags keep their content
      // implicit optional-close: a peer opener ends the currently open element
      while (stack.length) {
        const peers = AUTO_CLOSE.get(stack[stack.length - 1]);
        if (peers && peers.has(token.name)) {
          out += '</' + stack.pop() + '>';
        } else {
          break;
        }
      }
      out += serializeOpen(token.name, token.attrs);
      if (VOID_TAGS.has(token.name)) continue;
      if (token.selfClose) {
        out += '</' + token.name + '>';
      } else {
        stack.push(token.name);
      }
    } else if (token.type === 'close') {
      if (stack.length && stack[stack.length - 1] === token.name) {
        stack.pop();
        out += '</' + token.name + '>';
      } // unpaired closing tags are discarded: no orphan markers
    }
  }
  while (stack.length) out += '</' + stack.pop() + '>';
  return out;
}

/* ================================================================== */
/* Config walk: address fields, summaries and reserved keys            */
/* ================================================================== */

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

function walkNode(node, insideList, blocked) {
  if (Array.isArray(node)) {
    return node.map(item => walkNode(item, insideList, blocked));
  }
  if (node === null || typeof node !== 'object') return node;
  const result = {};
  for (const entry of Object.entries(node)) {
    const key = entry[0];
    const value = entry[1];
    if (RESERVED_KEYS.has(key)) {
      blocked.keys++; // whole subtree dropped, nested counts excluded
      continue;
    }
    if (key === 'feedUrl' || key === 'mediaUrl' || (insideList && key === 'url')) {
      if (typeof value === 'string' && isSafeHttpsAddress(value)) {
        result[key] = value;
      } else {
        blocked.urls++; // only the url field is removed, the item stays
      }
      continue;
    }
    if ((key === 'summaryHtml' || key === 'cardHtml') && typeof value === 'string') {
      result[key] = sanitizeHtml(value);
      continue;
    }
    const nestedList = insideList || key === 'subscriptions' || key === 'attachments';
    result[key] = walkNode(value, nestedList, blocked);
  }
  return result;
}

/* ================================================================== */
/* Simple directed cycle enumeration                                   */
/* ================================================================== */

function buildGraph(adjacencySources) {
  const graph = new Map();
  for (const source of adjacencySources) {
    if (!source || typeof source !== 'object') continue;
    for (const node of Object.keys(source)) {
      if (!graph.has(node)) graph.set(node, new Set());
    }
  }
  for (const source of adjacencySources) {
    if (!source || typeof source !== 'object') continue;
    for (const pair of Object.entries(source)) {
      const node = pair[0];
      const rawTargets = pair[1];
      const targets = Array.isArray(rawTargets) ? rawTargets : [rawTargets];
      for (const target of targets) {
        if (typeof target !== 'string' || !graph.has(target)) continue;
        graph.get(node).add(target); // duplicate edges collapse
      }
    }
  }
  return graph;
}

function canReach(graph, from, target, blocked) {
  if (from === target) return true;
  const seen = new Set([from]);
  const stack = [from];
  while (stack.length) {
    const current = stack.pop();
    for (const next of graph.get(current)) {
      if (blocked.has(next)) continue;
      if (next === target) return true;
      if (!seen.has(next)) {
        seen.add(next);
        stack.push(next);
      }
    }
  }
  return false;
}

function enumerateCycles(graph) {
  const nodes = Array.from(graph.keys()).sort(); // UTF-16 order
  const cycles = [];
  for (const start of nodes) {
    // Only walk into nodes that can lead back to start: this prunes every
    // forward-only / acyclic branch up front, keeping the search linear on
    // DAGs and ordinary layered module graphs.
    const reachable = new Set();
    for (const node of nodes) {
      if (node !== start && node >= start && canReach(graph, node, start, new Set())) {
        reachable.add(node);
      }
    }
    const path = [];
    const onPath = new Set();
    const visit = (current) => {
      path.push(current);
      onPath.add(current);
      const neighbours = Array.from(graph.get(current)).sort();
      for (const next of neighbours) {
        if (next === start) {
          cycles.push(path.concat(start)); // tail repeats the smallest node
        } else if (!onPath.has(next) && reachable.has(next)) {
          visit(next);
        }
      }
      onPath.delete(current);
      path.pop();
    };
    visit(start);
  }
  return cycles;
}

function compareArrays(a, b) {
  const length = Math.min(a.length, b.length);
  for (let i = 0; i < length; i++) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return a.length - b.length;
}

function compareStrings(a, b) {
  return a < b ? -1 : a > b ? 1 : 0;
}

/* ================================================================== */
/* clean(config)                                                       */
/* ================================================================== */

export function clean(config) {
  const blocked = { urls: 0, keys: 0 };
  const copy = walkNode(config, false, blocked);
  const rule_cycles = [];
  const channels = copy.channels;
  if (channels && typeof channels === 'object') {
    for (const entry of Object.entries(channels)) {
      const channel = entry[0];
      const value = entry[1];
      if (!value || typeof value !== 'object') continue;
      const graph = buildGraph([value.aliases, value.merges]);
      for (const cycle of enumerateCycles(graph)) {
        rule_cycles.push({ channel, cycle });
      }
    }
  }
  rule_cycles.sort((a, b) => {
    if (a.channel !== b.channel) return compareStrings(a.channel, b.channel);
    return compareArrays(a.cycle, b.cycle);
  });
  return { ok: true, config: copy, blocked, rule_cycles };
}

/* ================================================================== */
/* Release audit: path rules                                           */
/* ================================================================== */

function isValidRelPath(ref) {
  if (typeof ref !== 'string' || ref === '') return false;
  if (ref.startsWith('/') || ref.startsWith('\\')) return false;   // absolute
  if (/^[A-Za-z]:/.test(ref)) return false;                        // drive letter
  if (ref.indexOf('\\') !== -1 || ref.indexOf('\0') !== -1) return false;
  const parts = ref.split('/');
  return parts.every(part => part !== '' && part !== '.' && part !== '..');
}

function normalizeInsideRoot(ref) {
  const stack = [];
  for (const part of ref.split('/')) {
    if (part === '' || part === '.') continue;
    if (part === '..') {
      if (stack.length === 0) return null;
      stack.pop();
    } else {
      stack.push(part);
    }
  }
  return stack.join('/');
}

function collectFiles(root) {
  const files = [];
  const walk = (directory, rel) => {
    let entries;
    try {
      entries = readdirSync(directory, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      if (entry.isSymbolicLink()) continue; // symlinks are not release files
      const childRel = rel ? rel + '/' + entry.name : entry.name;
      if (entry.isDirectory()) {
        walk(join(directory, entry.name), childRel);
      } else if (entry.isFile()) {
        files.push(childRel);
      }
    }
  };
  walk(root, '');
  return files.sort();
}

/* ================================================================== */
/* Integrity digests                                                   */
/* ================================================================== */

const INTEGRITY_RE = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/;
const DIGEST_SIZES = { sha256: 32, sha384: 48, sha512: 64 };

function verifyIntegrity(integrity, buffer) {
  const match = INTEGRITY_RE.exec(integrity);
  if (!match) return false;
  const algorithm = match[1];
  const b64 = match[2];
  if (b64.length % 4 !== 0) return false;
  const digest = Buffer.from(b64, 'base64');
  if (digest.length !== DIGEST_SIZES[algorithm]) return false;
  if (digest.toString('base64') !== b64) return false; // standard base64 only
  const actual = createHash(algorithm).update(buffer).digest();
  return actual.equals(digest);
}

/* ================================================================== */
/* Source maps: Base64 VLQ and position lookup                         */
/* ================================================================== */

const B64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_INDEX = new Map(Array.from(B64_CHARS).map((ch, idx) => [ch, idx]));

function decodeVLQ(segment) {
  const values = [];
  let accumulator = 0;
  let shift = 0;
  for (const ch of segment) {
    const digit = B64_INDEX.get(ch);
    if (digit === undefined) throw new Error('invalid vlq');
    accumulator |= (digit & 31) << shift;
    if (digit & 32) {
      shift += 5;
    } else {
      const negative = accumulator & 1;
      accumulator >>= 1;
      values.push(negative ? -accumulator : accumulator);
      accumulator = 0;
      shift = 0;
    }
  }
  if (shift !== 0) throw new Error('truncated vlq');
  return values;
}

function buildFlatMapper(map) {
  const lines = String(map.mappings == null ? '' : map.mappings).split(';');
  // Source-map v3 state: the generated column restarts at every line, while the
  // source index, original line and original column carry over across lines.
  let source = 0;
  let srcLine = 0;
  let srcCol = 0;
  const perLine = lines.map((line) => {
    if (line === '') return [];
    let genCol = 0;
    const segments = [];
    for (const segment of line.split(',')) {
      if (segment === '') continue;
      const fields = decodeVLQ(segment);
      genCol += fields[0];
      if (fields.length >= 4) {
        source += fields[1];
        srcLine += fields[2];
        srcCol += fields[3];
        segments.push({ genCol, sourced: true, source, srcLine, srcCol });
      } else {
        segments.push({ genCol, sourced: false });
      }
    }
    return segments;
  });
  return (line, column) => {
    const segments = perLine[line];
    if (!segments || segments.length === 0) return null;
    let chosen = null;
    for (const segment of segments) {
      if (segment.genCol <= column) chosen = segment;
      else break;
    }
    if (!chosen || !chosen.sourced) return null; // no fallback to earlier segments
    if (!Array.isArray(map.sources) || chosen.source < 0 || chosen.source >= map.sources.length) {
      return null;
    }
    return { sourceIndex: chosen.source, srcLine: chosen.srcLine, srcCol: chosen.srcCol };
  };
}

function buildMapper(map) {
  if (Array.isArray(map.sections)) {
    const sections = map.sections
      .filter(section => section && section.offset && section.map &&
        typeof section.offset.line === 'number')
      .map(section => ({
        offset: section.offset,
        lookup: buildFlatMapper(section.map),
        map: section.map,
      }));
    return (line, column) => {
      let chosen = null;
      for (const section of sections) {
        const offsetLine = section.offset.line;
        const offsetColumn = section.offset.column || 0;
        if (offsetLine < line || (offsetLine === line && offsetColumn <= column)) {
          chosen = section;
        } else {
          break;
        }
      }
      if (!chosen) return null;
      const offsetLine = chosen.offset.line;
      const offsetColumn = chosen.offset.column || 0;
      const hit = chosen.lookup(
        line - offsetLine,
        offsetLine === line ? column - offsetColumn : column
      );
      return hit ? Object.assign({ map: chosen.map }, hit) : null;
    };
  }
  const lookup = buildFlatMapper(map);
  return (line, column) => {
    const hit = lookup(line, column);
    return hit ? Object.assign({ map }, hit) : null;
  };
}

function resolveSource(map, index) {
  const source = map.sources[index];
  if (typeof source !== 'string') return null;
  if (/^[a-z][a-z0-9+.-]*:/i.test(source) || source.startsWith('/')) return source;
  const root = typeof map.sourceRoot === 'string' ? map.sourceRoot : '';
  if (root === '') return source;
  if (/^[a-z][a-z0-9+.-]*:/i.test(root)) {
    try {
      return new URL(source, root).href;
    } catch {
      return root.replace(/\/?$/, '/') + source;
    }
  }
  return root.replace(/\/?$/, '/') + source;
}

const MAPPING_URL_RE = /\/[/#*][#@][ \t]*sourceMappingURL=([^\s*]+)/g;
const CREDENTIAL_RE = /(?<![0-9a-zA-Z_])feed_preview_[0-9a-f]{16}(?![0-9a-f])/gi;

function loadSourceMap(root, generatedRel, content, statOf) {
  MAPPING_URL_RE.lastIndex = 0;
  let directive = null;
  let match;
  while ((match = MAPPING_URL_RE.exec(content)) !== null) {
    directive = match[1]; // last source map directive wins
  }
  if (!directive) return null;
  let jsonText = null;
  if (directive.startsWith('data:')) {
    const comma = directive.indexOf(',');
    if (comma === -1 || !/;base64/i.test(directive.slice(0, comma))) return null;
    try {
      jsonText = Buffer.from(directive.slice(comma + 1), 'base64').toString('utf8');
    } catch {
      return null;
    }
  } else {
    const cleanUrl = directive.split(/[?#]/, 1)[0]; // ignore query and fragment
    if (!cleanUrl || cleanUrl.startsWith('/') || /^[A-Za-z]:/.test(cleanUrl) ||
        cleanUrl.indexOf('\\') !== -1) {
      return null;
    }
    const slash = generatedRel.lastIndexOf('/');
    const baseDir = slash === -1 ? '' : generatedRel.slice(0, slash);
    const candidate = normalizeInsideRoot(baseDir ? baseDir + '/' + cleanUrl : cleanUrl);
    if (candidate === null) return null;
    const stat = statOf(candidate);
    if (!stat || stat.isSymbolicLink() || !stat.isFile()) return null;
    try {
      jsonText = readFileSync(join(root, candidate), 'utf8'); // maps only from release root
    } catch {
      return null;
    }
  }
  try {
    return JSON.parse(jsonText);
  } catch {
    return null;
  }
}

/* ================================================================== */
/* audit(root)                                                         */
/* ================================================================== */

export function audit(root) {
  const manifest = JSON.parse(readFileSync(join(root, 'feed-release.json'), 'utf8'));
  const broken_refs = [];
  const integrity_failures = [];
  const findings = [];
  const used = new Set(['feed-release.json']);
  const brokenSeen = new Set();
  const integritySeen = new Set();
  const findingSeen = new Set();

  const statCache = new Map();
  const bufferCache = new Map();
  const statOf = (rel) => {
    if (!statCache.has(rel)) {
      try {
        statCache.set(rel, lstatSync(join(root, rel)));
      } catch {
        statCache.set(rel, null);
      }
    }
    return statCache.get(rel);
  };
  const bufferOf = (rel) => {
    if (!bufferCache.has(rel)) bufferCache.set(rel, readFileSync(join(root, rel)));
    return bufferCache.get(rel);
  };
  const addBroken = (record) => {
    const key = JSON.stringify(record);
    if (!brokenSeen.has(key)) {
      brokenSeen.add(key);
      broken_refs.push(record);
    }
  };
  const addIntegrity = (record) => {
    const key = JSON.stringify(record);
    if (!integritySeen.has(key)) {
      integritySeen.add(key);
      integrity_failures.push(record);
    }
  };

  const checkRef = (owner, ref) => {
    if (!isValidRelPath(ref)) {
      addBroken({ owner, ref: String(ref == null ? '' : ref), reason: 'invalid_path' });
      return false;
    }
    used.add(ref);
    const stat = statOf(ref);
    if (!stat) {
      addBroken({ owner, ref, reason: 'missing_file' });
      return false;
    }
    if (stat.isSymbolicLink() || !stat.isFile()) {
      addBroken({ owner, ref, reason: 'invalid_path' });
      return false;
    }
    return true;
  };

  const moduleNames = new Set(Object.keys(manifest.modules || {}));
  const moduleGraph = new Map(Array.from(moduleNames).map(name => [name, new Set()]));

  for (const pair of Object.entries(manifest.entries || {})) {
    const name = pair[0];
    const info = pair[1] || {};
    const owner = 'entry:' + name;
    const ref = typeof info.file === 'string' ? info.file : '';
    if (checkRef(owner, ref)) {
      const integrity = info.integrity;
      if (typeof integrity === 'string' && INTEGRITY_RE.test(integrity)) {
        if (!verifyIntegrity(integrity, bufferOf(ref))) {
          addIntegrity({ owner, file: ref, reason: 'mismatch' });
          addIntegrity({ owner, file: ref, reason: 'weak_or_missing' });
        }
      } else {
        addIntegrity({ owner, file: ref, reason: 'weak_or_missing' });
      }
    } else if (ref !== '') {
      // entry still lacks a usable strong digest even when its file is missing
      addIntegrity({ owner, file: ref, reason: 'weak_or_missing' });
    }
    for (const imported of [].concat(info.imports || [])) {
      if (typeof imported !== 'string') continue;
      if (!moduleNames.has(imported)) {
        addBroken({ owner, ref: imported, reason: 'unknown_module' });
      }
    }
  }

  for (const pair of Object.entries(manifest.channels || {})) {
    const name = pair[0];
    const info = pair[1] || {};
    for (const kind of ['style', 'index']) {
      const ref = info[kind];
      if (ref === undefined || ref === null) continue;
      checkRef('channel:' + name + ':' + kind, ref);
    }
  }

  for (const pair of Object.entries(manifest.modules || {})) {
    const name = pair[0];
    const info = pair[1] || {};
    const owner = 'module:' + name;
    const ref = typeof info.file === 'string' ? info.file : '';
    if (checkRef(owner, ref) && typeof info.integrity === 'string' &&
        INTEGRITY_RE.test(info.integrity)) {
      if (!verifyIntegrity(info.integrity, bufferOf(ref))) {
        addIntegrity({ owner, file: ref, reason: 'mismatch' });
      }
    }
    for (const imported of [].concat(info.imports || [])) {
      if (typeof imported !== 'string') continue;
      if (!moduleNames.has(imported)) {
        addBroken({ owner, ref: imported, reason: 'unknown_module' });
      } else {
        moduleGraph.get(name).add(imported);
      }
    }
  }

  const import_cycles = enumerateCycles(moduleGraph).map(cycle => ({ module: cycle[0], cycle }));

  const allFiles = collectFiles(root);
  const orphan_assets = allFiles
    .filter(rel => rel !== 'feed-release.json' && !rel.endsWith('.map') && !used.has(rel))
    .sort();

  for (const rel of allFiles) {
    if (!rel.endsWith('.js') && !rel.endsWith('.mjs')) continue;
    const content = bufferOf(rel).toString('utf8');
    const sourceMap = loadSourceMap(root, rel, content, statOf);
    const mapper = sourceMap ? buildMapper(sourceMap) : null;
    const lines = content.split('\n');
    lines.forEach((line, lineIndex) => {
      CREDENTIAL_RE.lastIndex = 0;
      let hit;
      while ((hit = CREDENTIAL_RE.exec(line)) !== null) {
        const generatedLine = lineIndex + 1;
        const generatedColumn = line.slice(0, hit.index).length + 1; // UTF-16 coordinates
        let source = null;
        let source_line = null;
        let source_column = null;
        if (mapper) {
          const located = mapper(lineIndex, hit.index);
          if (located) {
            source = resolveSource(located.map, located.sourceIndex);
            source_line = located.srcLine + 1;
            source_column = located.srcCol + 1;
          }
        }
        const record = {
          file: rel,
          line: generatedLine,
          column: generatedColumn,
          source,
          source_line,
          source_column,
        };
        const dedupeKey = rel + ':' + generatedLine + ':' + generatedColumn;
        if (!findingSeen.has(dedupeKey)) {
          findingSeen.add(dedupeKey);
          findings.push(record);
        }
      }
    });
  }

  broken_refs.sort((a, b) =>
    compareStrings(a.owner, b.owner) || compareStrings(a.ref, b.ref) || compareStrings(a.reason, b.reason));
  integrity_failures.sort((a, b) =>
    compareStrings(a.owner, b.owner) || compareStrings(a.file, b.file) || compareStrings(a.reason, b.reason));
  findings.sort((a, b) =>
    compareStrings(a.file, b.file) || (a.line - b.line) || (a.column - b.column));

  return { ok: true, orphan_assets, broken_refs, integrity_failures, import_cycles, findings };
}

/* ================================================================== */
/* CLI                                                                 */
/* ================================================================== */

const invokedPath = process.argv[1] || '';
if (invokedPath && import.meta.url === pathToFileURL(resolve(invokedPath)).href) {
  const argv = process.argv;
  const command = argv[2];
  const input = argv[3];
  try {
    if (!input || (command !== 'clean' && command !== 'audit')) {
      throw new Error('usage: node feedshield.mjs (clean CONFIG | audit RELEASE_ROOT)');
    }
    const payload = command === 'clean'
      ? clean(JSON.parse(readFileSync(input, 'utf8')))
      : audit(input);
    console.log(JSON.stringify(payload));
  } catch (error) {
    console.log(JSON.stringify({ ok: false, error: error.message }));
    process.exitCode = 1;
  }
}
