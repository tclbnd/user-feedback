import fs from 'node:fs';
import path from 'node:path';
import net from 'node:net';
import crypto from 'node:crypto';
import { pathToFileURL } from 'node:url';

/* ------------------------------------------------------------------ */
/* 共享工具                                                            */
/* ------------------------------------------------------------------ */

const DANGEROUS_KEYS = new Set(['__proto__', 'prototype', 'constructor']);

function deepSanitize(value) {
  if (Array.isArray(value)) return value.map(deepSanitize);
  if (value && typeof value === 'object') {
    const out = {};
    for (const [key, val] of Object.entries(value)) {
      if (DANGEROUS_KEYS.has(key)) continue;
      out[key] = deepSanitize(val);
    }
    return out;
  }
  return value;
}

const hasControl = value => /[\u0000-\u001F\u007F]/.test(value);
const hasWhitespace = value => /\s/.test(value);
const hasBackslash = value => value.includes('\\');

function decodeURIComponentSafe(value) {
  try {
    return decodeURIComponent(value);
  } catch {
    return null;
  }
}

/* ------------------------------------------------------------------ */
/* 地址授权                                                            */
/* ------------------------------------------------------------------ */

const SPECIAL_LOCAL_DOMAINS = new Set([
  'local', 'localhost', 'localhost.localdomain', 'example', 'invalid', 'test',
]);

const DOCUMENTATION_DOMAINS = new Set([
  'example.com', 'example.net', 'example.org',
]);

function classifyIPv4(parts) {
  const [a, b] = parts;
  if (a === 0) return 'unspecified';
  if (a === 10) return 'private';
  if (a === 127) return 'loopback';
  if (a === 100 && b >= 64 && b <= 127) return 'shared';
  if (a === 169 && b === 254) return 'link-local';
  if (a === 172 && b >= 16 && b <= 31) return 'private';
  if (a === 192 && b === 0 && parts[2] === 0) return 'reserved';
  if (a === 192 && b === 0 && parts[2] === 2) return 'test-docs';
  if (a === 192 && b === 88 && parts[2] === 99) return 'test-docs';
  if (a === 192 && b === 168) return 'private';
  if (a >= 224 && a <= 239) return 'multicast';
  if (a >= 240) return 'reserved';
  return 'public';
}

function parseIPv6(input) {
  let head = input;
  let embedded = null;
  const lastColon = head.lastIndexOf(':');
  if (lastColon !== -1 && head.slice(lastColon + 1).includes('.')) {
    const v4 = head.slice(lastColon + 1);
    const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(v4);
    if (!m) return null;
    const parts = m.slice(1).map(Number);
    if (parts.some(p => p > 255)) return null;
    embedded = [(parts[0] << 8) | parts[1], (parts[2] << 8) | parts[3]];
    head = head.slice(0, lastColon + 1);
  }

  const doubleColon = head.indexOf('::');
  if (doubleColon !== -1) {
    if (head.indexOf('::', doubleColon + 1) !== -1) return null;
    const left = doubleColon === 0 ? [] : head.slice(0, doubleColon).split(':');
    const rightStart = doubleColon + 2;
    const right = rightStart >= head.length ? [] : head.slice(rightStart).split(':');
    const groups = [];
    for (const piece of left) {
      if (!/^[0-9a-fA-F]{1,4}$/.test(piece)) return null;
      groups.push(parseInt(piece, 16));
    }
    const total = embedded ? 7 : 8;
    while (groups.length + right.length < total) groups.push(0);
    for (const piece of right) {
      if (!/^[0-9a-fA-F]{1,4}$/.test(piece)) return null;
      groups.push(parseInt(piece, 16));
    }
    if (embedded) groups.push(...embedded);
    return groups.length === 8 ? groups : null;
  }

  const pieces = head.split(':');
  if (pieces.length !== (embedded ? 6 : 8)) return null;
  const groups = [];
  for (const piece of pieces) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(piece)) return null;
    groups.push(parseInt(piece, 16));
  }
  if (embedded) groups.push(...embedded);
  return groups.length === 8 ? groups : null;
}

function classifyIPv6(groups) {
  const allZero = groups.every(g => g === 0);
  if (allZero) return 'unspecified';
  if (groups[0] === 0 && groups.slice(1, 7).every(g => g === 0) && groups[7] === 1) {
    return 'loopback';
  }
  if ((groups[0] & 0xff00) === 0xff00) return 'multicast';
  if ((groups[0] & 0xffc0) === 0xfe80) return 'link-local';
  if ((groups[0] & 0xffc0) === 0xfec0) return 'reserved';
  if (groups.slice(0, 5).every(g => g === 0) && groups[5] === 0xffff) {
    return 'mapped-ipv4';
  }
  if (groups.slice(0, 4).every(g => g === 0) && groups[4] === 0 && groups[5] === 0xffff) {
    return 'translated-ipv4';
  }
  if (groups[0] === 0x2001 && groups[1] === 0x0db8) return 'test-docs';
  if (groups[0] === 0x2001 && (groups[1] & 0xfffe) === 0x0000) return 'reserved';
  if (groups[0] === 0x2001 && groups[1] === 0x0002) return 'reserved';
  if (groups[0] === 0x2001 && groups[1] === 0x0010 && groups[2] === 0) return 'reserved';
  if (groups[0] === 0x2002) return 'reserved';
  if (groups[0] === 0x0100) return 'reserved';
  if (groups[0] === 0x2001 && groups[1] === 0x0030) return 'reserved';
  return 'public';
}

function hostIsPublic(hostname) {
  const ipType = net.isIP(hostname);
  if (ipType === 4) {
    const parts = hostname.split('.').map(Number);
    return classifyIPv4(parts) === 'public';
  }
  if (ipType === 6) {
    const groups = parseIPv6(hostname);
    if (!groups) return false;
    return classifyIPv6(groups) === 'public';
  }

  let host = hostname.toLowerCase();
  if (host.endsWith('.')) host = host.slice(0, -1);
  if (!host || host.startsWith('.') || host.includes('..')) return false;
  const labels = host.split('.');
  if (labels.length < 2) return false;
  for (const label of labels) {
    if (!label || label.length > 63) return false;
    if (!/^[a-z0-9-]+$/.test(label)) return false;
    if (label.startsWith('-') || label.endsWith('-')) return false;
  }
  if (/^\d+$/.test(labels[labels.length - 1])) return false;
  if (labels.length === 2 && SPECIAL_LOCAL_DOMAINS.has(host)) return false;
  if (SPECIAL_LOCAL_DOMAINS.has(labels[labels.length - 1])) return false;
  if (DOCUMENTATION_DOMAINS.has(host)) return false;
  return true;
}

function checkHttpsUrl(value) {
  if (typeof value !== 'string' || value.length === 0) return null;
  if (hasWhitespace(value) || hasControl(value) || hasBackslash(value)) return null;
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'https:') return null;
  if (parsed.username !== '' || parsed.password !== '') return null;
  if (!parsed.hostname || !hostIsPublic(parsed.hostname)) return null;

  const rawPath = value.slice('https://'.length);
  const authorityEnd = rawPath.indexOf('/');
  const rawTail = authorityEnd === -1 ? '' : rawPath.slice(authorityEnd);
  const pathPart = rawTail.split('#')[0].split('?')[0];
  const segments = pathPart.split('/');
  for (const segment of segments) {
    if (segment === '') continue;
    const decoded = decodeURIComponentSafe(segment);
    if (decoded === null || decoded === '..' || decoded === '.') return null;
    if (decoded.includes('\\') || hasControl(decoded) || hasWhitespace(decoded)) return null;
  }
  return value;
}

function parseOrigin(value) {
  const safe = checkHttpsUrl(value);
  if (safe === null) return null;
  let parsed;
  try {
    parsed = new URL(safe);
  } catch {
    return null;
  }
  if (parsed.pathname && parsed.pathname !== '/') return null;
  if (parsed.search && parsed.search !== '') return null;
  if (parsed.hash && parsed.hash !== '') return null;
  return {
    host: parsed.hostname.toLowerCase(),
    port: parsed.port || '443',
  };
}

function isAuthorized(value, allowedOrigins) {
  const safe = checkHttpsUrl(value);
  if (safe === null) return null;
  let parsed;
  try {
    parsed = new URL(safe);
  } catch {
    return null;
  }
  const target = { host: parsed.hostname.toLowerCase(), port: parsed.port || '443' };
  for (const origin of allowedOrigins) {
    if (origin && origin.host === target.host && origin.port === target.port) return safe;
  }
  return null;
}

/* ------------------------------------------------------------------ */
/* 请求头                                                              */
/* ------------------------------------------------------------------ */

const FORBIDDEN_HEADER_NAMES = new Set([
  'host', 'connection', 'content-length', 'expect', 'forwarded', 'keep-alive',
  'transfer-encoding', 'trailer', 'upgrade', 'via', 'te',
]);

const HEADER_NAME_RE = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;

function cleanHeaders(rawHeaders, allowedNames) {
  const allowed = new Set(
    (Array.isArray(allowedNames) ? allowedNames : [])
      .filter(name => typeof name === 'string')
      .map(name => name.toLowerCase()),
  );
  const seen = new Set();
  const entries = [];
  const input = rawHeaders && typeof rawHeaders === 'object' ? Object.entries(rawHeaders) : [];
  for (const [name, val] of input) {
    if (typeof name !== 'string' || !HEADER_NAME_RE.test(name)) continue;
    const lower = name.toLowerCase();
    if (seen.has(lower)) continue;
    seen.add(lower);
    if (FORBIDDEN_HEADER_NAMES.has(lower)) continue;
    if (lower.startsWith('proxy-') || lower.startsWith('x-forwarded-')) continue;
    if (!allowed.has(lower)) continue;
    if (typeof val !== 'string' || hasControl(val)) continue;
    entries.push([lower, val]);
  }
  return Object.fromEntries(entries);
}

/* ------------------------------------------------------------------ */
/* 富文本净化                                                          */
/* ------------------------------------------------------------------ */

const ALLOWED_TAGS = new Set([
  'p', 'div', 'span', 'strong', 'b', 'i', 'em', 'code', 'pre', 'blockquote',
  'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'br', 'hr', 'a',
]);
const VOID_TAGS = new Set(['br', 'hr']);
const VOID_DROP_TAGS = new Set(['input', 'source', 'track', 'img', 'br', 'hr', 'param']);

const DROP_CONTAINERS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'input',
  'button', 'select', 'textarea', 'option', 'optgroup', 'label', 'fieldset',
  'legend', 'datalist', 'output', 'img', 'picture', 'source', 'video', 'audio',
  'track', 'svg', 'math', 'canvas', 'frame', 'frameset', 'noframes', 'noembed',
  'noscript', 'template', 'slot', 'portal',
]);

const NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
};

function decodeEntities(value) {
  let current = value;
  for (let depth = 0; depth < 6; depth += 1) {
    const next = current.replace(/&(#x?[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);?/g, (match, body) => {
      if (body[0] === '#') {
        let code;
        if (body[1] === 'x' || body[1] === 'X') code = parseInt(body.slice(2), 16);
        else code = parseInt(body.slice(1), 10);
        if (!Number.isFinite(code) || code > 0x10FFFF || code === 0) return match;
        try {
          return String.fromCodePoint(code);
        } catch {
          return match;
        }
      }
      const named = NAMED_ENTITIES[body.toLowerCase()];
      return named === undefined ? match : named;
    });
    if (next === current) break;
    current = next;
  }
  return current;
}

function isSafeHref(rawHref) {
  if (typeof rawHref !== 'string' || rawHref.length === 0) return false;
  const href = decodeEntities(rawHref);
  if (hasControl(href) || hasWhitespace(href) || hasBackslash(href)) return false;
  if (href.startsWith('#')) return true;
  if (href.startsWith('/')) {
    if (href.startsWith('//')) return false;
    return true;
  }
  if (/^[a-zA-Z][a-zA-Z0-9+.\-]*:/.test(href)) {
    if (!href.toLowerCase().startsWith('https://')) return false;
  }
  return checkHttpsUrl(href) !== null;
}

function escapeAttribute(value) {
  return value.replace(/&/g, '&amp;').replace(/"/g, '&quot;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function parseTag(rawTag) {
  const match = /^\/?\s*([a-zA-Z][a-zA-Z0-9\-]*)/.exec(rawTag);
  if (!match) return null;
  // Bogus comments / processing instructions / declarations carry no real tag
  if (rawTag.includes('?') || rawTag.includes('!')) return null;
  const name = match[1].toLowerCase();
  const attrs = [];
  let rest = rawTag.slice(match[0].length);
  const attrRe = /([a-zA-Z_:][a-zA-Z0-9_:\-.]*)(\s*=\s*("([^"]*)"|'([^']*)'|[^\s"'<>`=]+))?/y;
  attrRe.lastIndex = 0;
  while (rest.length > 0) {
    attrRe.lastIndex = 0;
    const found = attrRe.exec(rest);
    if (!found) {
      rest = rest.replace(/^\s+/, '');
      if (rest === '' || rest.startsWith('/') || rest.startsWith('>')) break;
      rest = rest.slice(1);
      continue;
    }
    const attrName = found[1].toLowerCase();
    const attrValue = found[4] !== undefined ? found[4]
      : found[5] !== undefined ? found[5]
      : found[3] !== undefined ? found[3] : '';
    attrs.push([attrName, attrValue]);
    rest = rest.slice(found[0].length);
  }
  const selfClosing = /\/\s*$/.test(rawTag);
  return { name, attrs, selfClosing };
}

function sanitizeHtml(input) {
  if (typeof input !== 'string') return '';
  let html = input;
  const output = [];
  const stack = [];
  let dropDepth = 0;

  const emitOpen = (name, attrs) => {
    let piece = `<${name}`;
    for (const [attrName, attrValue] of attrs) {
      if (attrName === 'title') {
        piece += ` title="${escapeAttribute(attrValue)}"`;
      } else if (name === 'a' && attrName === 'href' && isSafeHref(attrValue)) {
        piece += ` href="${escapeAttribute(attrValue)}"`;
      }
    }
    piece += '>';
    output.push(piece);
  };

  while (html.length > 0) {
    const next = html.indexOf('<');
    if (next === -1) {
      if (dropDepth === 0) output.push(html);
      break;
    }
    if (next > 0) {
      if (dropDepth === 0) output.push(html.slice(0, next));
      html = html.slice(next);
    }

    if (html.startsWith('<!--')) {
      const normalEnd = html.indexOf('-->', 4);
      const bangEnd = html.indexOf('--!>', 4);
      let end;
      if (normalEnd === -1 && bangEnd === -1) break;
      if (normalEnd === -1) end = bangEnd + 4;
      else if (bangEnd === -1) end = normalEnd + 3;
      else end = (normalEnd <= bangEnd ? normalEnd + 3 : bangEnd + 4);
      html = html.slice(end);
      continue;
    }
    if (html.startsWith('<![CDATA[')) {
      const end = html.indexOf(']]>');
      if (end === -1) break;
      html = html.slice(end + 3);
      continue;
    }
    if (html.startsWith('<?')) {
      const piEnd = html.indexOf('?>');
      if (piEnd === -1) {
        const nextTag = html.indexOf('<', 2);
        if (nextTag === -1) break;
        html = html.slice(nextTag);
      } else {
        html = html.slice(piEnd + 2);
      }
      continue;
    }
    if (html.startsWith('<!')) {
      const end = html.indexOf('>');
      if (end === -1) break;
      html = html.slice(end + 1);
      continue;
    }

    const end = html.indexOf('>');
    if (end === -1) {
      if (dropDepth === 0) output.push(html);
      break;
    }
    const rawTag = html.slice(1, end);
    html = html.slice(end + 1);
    const parsed = parseTag(rawTag);
    if (!parsed) continue;
    const { name, attrs, selfClosing } = parsed;
    const isClose = rawTag.trimStart().startsWith('/');

    if (dropDepth > 0) {
      if (DROP_CONTAINERS.has(name)) {
        if (isClose) {
          dropDepth = Math.max(0, dropDepth - 1);
        } else if (!selfClosing && !VOID_DROP_TAGS.has(name)) {
          dropDepth += 1;
        }
      }
      continue;
    }

    if (DROP_CONTAINERS.has(name)) {
      if (!isClose && !selfClosing && !VOID_DROP_TAGS.has(name)) dropDepth = 1;
      continue;
    }

    if (isClose) {
      const index = stack.lastIndexOf(name);
      if (index !== -1) {
        while (stack.length > index) {
          output.push(`</${stack.pop()}>`);
        }
      }
      continue;
    }

    if (!ALLOWED_TAGS.has(name)) continue;
    if (VOID_TAGS.has(name) || selfClosing) {
      emitOpen(name, attrs);
      continue;
    }
    emitOpen(name, attrs);
    stack.push(name);
  }

  while (stack.length > 0) output.push(`</${stack.pop()}>`);
  return output.join('');
}

/* ------------------------------------------------------------------ */
/* clean                                                               */
/* ------------------------------------------------------------------ */

export function clean(config) {
  const source = config && typeof config === 'object' ? config : {};
  const operations = Array.isArray(source.operations) ? source.operations : [];
  const resultOperations = operations.map(rawItem => {
    const item = rawItem && typeof rawItem === 'object' ? rawItem : {};
    const origins = Array.isArray(item.origins)
      ? item.origins.map(parseOrigin).filter(Boolean)
      : [];
    const callbackOrigins = Array.isArray(item.callbackOrigins)
      ? item.callbackOrigins.map(parseOrigin).filter(Boolean)
      : [];
    return {
      id: item.id,
      endpoint: isAuthorized(item.endpoint, origins),
      callback: isAuthorized(item.callback, callbackOrigins),
      headers: cleanHeaders(item.headers, item.allowedHeaders),
      preview: sanitizeHtml(item.preview),
      errors: deepSanitize(
        Object.fromEntries(Object.entries(item.errors ?? {}).map(
          ([code, message]) => [code, sanitizeHtml(message)],
        )),
      ),
      meta: deepSanitize(item.meta ?? {}),
    };
  });
  return { operations: resultOperations, meta: deepSanitize(source.meta ?? {}) };
}

/* ------------------------------------------------------------------ */
/* 发布巡检：路径与文件遍历                                             */
/* ------------------------------------------------------------------ */

function isRelativeRef(value) {
  if (typeof value !== 'string' || value.length === 0) return false;
  if (value.includes('\\') || hasControl(value) || hasWhitespace(value)) return false;
  const segments = value.split('/');
  if (segments.some(segment => segment === '' || segment === '.' || segment === '..')) {
    return false;
  }
  return true;
}

function walkFiles(rootDir) {
  const results = [];
  const visit = directory => {
    let entries;
    try {
      entries = fs.readdirSync(directory, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      if (entry.isSymbolicLink()) continue;
      const absolute = path.join(directory, entry.name);
      if (entry.isDirectory()) {
        visit(absolute);
      } else if (entry.isFile()) {
        results.push(path.relative(rootDir, absolute).split(path.sep).join('/'));
      }
    }
  };
  visit(rootDir);
  return results;
}

function isRegularFile(rootDir, relative) {
  try {
    const stat = fs.lstatSync(path.join(rootDir, relative));
    return stat.isFile();
  } catch {
    return false;
  }
}

function compareRef(a, b) {
  if (a.kind !== b.kind) return a.kind < b.kind ? -1 : 1;
  const ownerA = a.owner === null ? '' : a.owner;
  const ownerB = b.owner === null ? '' : b.owner;
  if (ownerA !== ownerB) return ownerA < ownerB ? -1 : 1;
  if (a.file !== b.file) return a.file < b.file ? -1 : 1;
  return 0;
}

function findCycles(modules) {
  const names = Object.keys(modules).sort();
  const graph = new Map();
  for (const name of names) {
    const deps = Array.isArray(modules[name]) ? modules[name] : [];
    graph.set(name, [...new Set(deps.filter(dep => names.includes(dep)))].sort());
  }

  const cycles = new Map();
  const stack = [];
  const onStack = new Set();

  const dfs = node => {
    stack.push(node);
    onStack.add(node);
    for (const neighbor of graph.get(node)) {
      if (!onStack.has(neighbor)) {
        dfs(neighbor);
      } else {
        const start = stack.indexOf(neighbor);
        const ring = stack.slice(start);
        const min = ring.slice().sort()[0];
        const minIndex = ring.indexOf(min);
        const ordered = ring.slice(minIndex).concat(ring.slice(0, minIndex));
        const key = ordered.join('>');
        if (!cycles.has(key)) cycles.set(key, ordered.concat(min));
      }
    }
    stack.pop();
    onStack.delete(node);
  };

  for (const name of names) dfs(name);
  return [...cycles.values()].sort((a, b) => {
    const left = a.join('>');
    const right = b.join('>');
    return left < right ? -1 : left > right ? 1 : 0;
  });
}

/* ------------------------------------------------------------------ */
/* 完整性摘要                                                          */
/* ------------------------------------------------------------------ */

const DIGEST_SPECS = {
  'sha256-': { alg: 'sha256', bytes: 32 },
  'sha384-': { alg: 'sha384', bytes: 48 },
  'sha512-': { alg: 'sha512', bytes: 64 },
};

function validDigest(value, spec) {
  const base64 = value.slice(spec.prefix.length);
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(base64)) return null;
  let buffer;
  try {
    buffer = Buffer.from(base64, 'base64');
  } catch {
    return null;
  }
  if (buffer.length !== spec.bytes
    || base64.length !== Math.ceil(spec.bytes / 3) * 4) {
    return null;
  }
  return base64;
}

function checkIntegrity(rootDir, entries, existingFiles, declared) {
  const issues = [];
  const declaredMap = declared && typeof declared === 'object' ? declared : {};

  const evaluate = file => {
    const value = declaredMap[file];
    if (typeof value !== 'string' || value.length === 0) return 'invalid-empty';
    const prefix = Object.keys(DIGEST_SPECS).find(key => value.startsWith(key));
    if (!prefix) return 'invalid';
    const spec = { ...DIGEST_SPECS[prefix], prefix };
    const base64 = validDigest(value, spec);
    if (base64 === null) return 'invalid';
    let actual;
    try {
      actual = crypto.createHash(spec.alg)
        .update(fs.readFileSync(path.join(rootDir, file))).digest('base64');
    } catch {
      return 'unreadable';
    }
    return actual === base64 ? null : 'mismatch';
  };

  for (const [, file] of entries) {
    if (!existingFiles.has(file)) continue;
    const reason = evaluate(file);
    if (reason === 'invalid-empty') issues.push({ file, reason: 'missing' });
    else if (reason && reason !== 'unreadable') issues.push({ file, reason });
  }

  for (const file of Object.keys(declaredMap)) {
    if (!existingFiles.has(file)) continue;
    const reason = evaluate(file);
    if (reason && reason !== 'invalid-empty' && reason !== 'unreadable') {
      issues.push({ file, reason });
    }
  }

  const seen = new Set();
  return issues
    .filter(issue => {
      const key = `${issue.file}|${issue.reason}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    })
    .sort((a, b) => (a.file === b.file
      ? (a.reason < b.reason ? -1 : a.reason > b.reason ? 1 : 0)
      : a.file < b.file ? -1 : 1));
}

/* ------------------------------------------------------------------ */
/* Source Map                                                          */
/* ------------------------------------------------------------------ */

const B64_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const B64_LOOKUP = new Map([...B64_CHARS].map((char, index) => [char, index]));

function decodeVlq(segment, indexRef) {
  let result = 0;
  let shift = 0;
  let continuation;
  do {
    if (indexRef.index >= segment.length) return null;
    const digit = B64_LOOKUP.get(segment[indexRef.index]);
    if (digit === undefined) return null;
    indexRef.index += 1;
    continuation = digit & 32;
    result += (digit & 31) << shift;
    shift += 5;
  } while (continuation);
  const negative = result & 1;
  result >>= 1;
  return negative ? -result : result;
}

function parseMappings(mappings) {
  if (typeof mappings !== 'string') return null;
  const lines = mappings.split(';');
  const decoded = [];
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  let nameIndex = 0;
  for (const line of lines) {
    const segments = [];
    let generatedColumn = 0;
    if (line.length > 0) {
      for (const piece of line.split(',')) {
        if (piece === '') return null;
        const ref = { index: 0 };
        const columnDelta = decodeVlq(piece, ref);
        if (columnDelta === null) return null;
        generatedColumn += columnDelta;
        const segment = { generatedColumn };
        if (ref.index < piece.length) {
          const sourceDelta = decodeVlq(piece, ref);
          const lineDelta = decodeVlq(piece, ref);
          const colDelta = decodeVlq(piece, ref);
          if (sourceDelta === null || lineDelta === null || colDelta === null) return null;
          sourceIndex += sourceDelta;
          originalLine += lineDelta;
          originalColumn += colDelta;
          segment.sourceIndex = sourceIndex;
          segment.originalLine = originalLine;
          segment.originalColumn = originalColumn;
          if (ref.index < piece.length) {
            const nameDelta = decodeVlq(piece, ref);
            if (nameDelta === null) return null;
            nameIndex += nameDelta;
            segment.nameIndex = nameIndex;
          }
        }
        segments.push(segment);
      }
    }
    decoded.push(segments);
  }
  return decoded;
}

function stripQueryFragment(value) {
  let result = value;
  const hashIndex = result.indexOf('#');
  if (hashIndex !== -1) result = result.slice(0, hashIndex);
  const queryIndex = result.indexOf('?');
  if (queryIndex !== -1) result = result.slice(0, queryIndex);
  return result;
}

function insideRelease(baseDir, reference) {
  const normalized = stripQueryFragment(
    path.normalize(path.join(baseDir, reference)).split(path.sep).join('/'),
  );
  return normalized !== '..' && !normalized.startsWith('../');
}

function readMapObject(rootDir, mapFile) {
  if (!isRegularFile(rootDir, mapFile)) return { missing: true };
  let text;
  try {
    text = fs.readFileSync(path.join(rootDir, mapFile), 'utf8');
  } catch {
    return { missing: true };
  }
  try {
    return { map: JSON.parse(text) };
  } catch {
    return { invalid: true };
  }
}

function loadMap(rootDir, scriptFile, mappingUrl, mapErrors) {
  let rawMap = null;
  let mapDir;
  const dataMatch = /^data:application\/json(;[^,]*)?;base64,(.*)$/s.exec(mappingUrl);
  if (dataMatch) {
    const params = dataMatch[1] ?? '';
    if (!/(^|;)base64(;|$)/.test(params)) {
      mapErrors.push({ file: scriptFile, reason: 'invalid' });
      return null;
    }
    if (params && !/(^|;)charset=utf-8(;|$)/i.test(params)) {
      mapErrors.push({ file: scriptFile, reason: 'invalid' });
      return null;
    }
    try {
      rawMap = JSON.parse(Buffer.from(dataMatch[2], 'base64').toString('utf8'));
    } catch {
      mapErrors.push({ file: scriptFile, reason: 'invalid' });
      return null;
    }
    mapDir = path.dirname(scriptFile);
  } else {
    if (/^[a-zA-Z][a-zA-Z0-9+.\-]*:/.test(mappingUrl)) {
      mapErrors.push({ file: scriptFile, reason: 'invalid' });
      return null;
    }
    const baseDir = path.dirname(scriptFile);
    if (!insideRelease(baseDir, mappingUrl)) {
      mapErrors.push({ file: scriptFile, reason: 'invalid' });
      return null;
    }
    const mapFile = stripQueryFragment(
      path.normalize(path.join(baseDir, mappingUrl)).split(path.sep).join('/'),
    );
    const result = readMapObject(rootDir, mapFile);
    if (result.missing) {
      mapErrors.push({ file: scriptFile, reason: 'missing' });
      return null;
    }
    if (result.invalid) {
      mapErrors.push({ file: scriptFile, reason: 'invalid' });
      return null;
    }
    rawMap = result.map;
    mapDir = path.dirname(mapFile);
  }

  if (!rawMap || typeof rawMap !== 'object' || rawMap.version !== 3) {
    mapErrors.push({ file: scriptFile, reason: 'invalid' });
    return null;
  }

  if (rawMap.sections) {
    if (!Array.isArray(rawMap.sections) || rawMap.sections.length === 0) {
      mapErrors.push({ file: scriptFile, reason: 'invalid' });
      return null;
    }
    const sections = [];
    for (const section of rawMap.sections) {
      if (!section || typeof section !== 'object'
        || !section.offset || typeof section.offset !== 'object'
        || !Number.isInteger(section.offset.line) || section.offset.line < 0
        || !Number.isInteger(section.offset.column) || section.offset.column < 0
        || !section.map || typeof section.map !== 'object') {
        mapErrors.push({ file: scriptFile, reason: 'invalid' });
        return null;
      }
      let inner = section.map;
      let innerDir = mapDir;
      if (typeof inner === 'string') {
        if (/^[a-zA-Z][a-zA-Z0-9+.\-]*:/.test(inner)) {
          mapErrors.push({ file: scriptFile, reason: 'invalid' });
          return null;
        }
        if (!insideRelease(mapDir, inner)) {
          mapErrors.push({ file: scriptFile, reason: 'invalid' });
          return null;
        }
        const innerFile = stripQueryFragment(
          path.normalize(path.join(mapDir, inner)).split(path.sep).join('/'),
        );
        const innerResult = readMapObject(rootDir, innerFile);
        if (innerResult.missing) {
          mapErrors.push({ file: scriptFile, reason: 'missing' });
          return null;
        }
        if (innerResult.invalid) {
          mapErrors.push({ file: scriptFile, reason: 'invalid' });
          return null;
        }
        inner = innerResult.map;
        innerDir = path.dirname(innerFile);
      }
      if (inner.version !== 3 || typeof inner.mappings !== 'string'
        || !Array.isArray(inner.sources)) {
        mapErrors.push({ file: scriptFile, reason: 'invalid' });
        return null;
      }
      const parsed = parseMappings(inner.mappings);
      if (parsed === null) {
        mapErrors.push({ file: scriptFile, reason: 'invalid' });
        return null;
      }
      sections.push({
        offsetLine: section.offset.line,
        offsetColumn: section.offset.column,
        lines: parsed,
        sources: inner.sources,
        sourceRoot: typeof inner.sourceRoot === 'string' ? inner.sourceRoot : '',
        dir: innerDir,
      });
    }
    sections.sort((a, b) => (a.offsetLine - b.offsetLine)
      || (a.offsetColumn - b.offsetColumn));
    return { kind: 'index', sections };
  }

  if (typeof rawMap.mappings !== 'string' || !Array.isArray(rawMap.sources)) {
    mapErrors.push({ file: scriptFile, reason: 'invalid' });
    return null;
  }
  const lines = parseMappings(rawMap.mappings);
  if (lines === null) {
    mapErrors.push({ file: scriptFile, reason: 'invalid' });
    return null;
  }
  return {
    kind: 'basic',
    lines,
    sources: rawMap.sources,
    sourceRoot: typeof rawMap.sourceRoot === 'string' ? rawMap.sourceRoot : '',
    dir: mapDir,
  };
}

function resolveSource(source, sourceRoot, baseDir) {
  if (/^[a-zA-Z][a-zA-Z0-9+.\-]*:/.test(source)) return source;
  let candidate;
  if (sourceRoot) {
    if (/^[a-zA-Z][a-zA-Z0-9+.\-]*:/.test(sourceRoot)) {
      try {
        return new URL(source, sourceRoot).href;
      } catch {
        return source;
      }
    }
    candidate = path.normalize(path.join(baseDir, sourceRoot, source));
  } else {
    candidate = path.normalize(path.join(baseDir, source));
  }
  return candidate.split(path.sep).join('/');
}

function locateMarker(mapData, generatedLine, generatedColumn) {
  let section;
  if (mapData.kind === 'index') {
    const candidates = mapData.sections.filter(s =>
      s.offsetLine < generatedLine
      || (s.offsetLine === generatedLine && s.offsetColumn <= generatedColumn));
    if (candidates.length === 0) return null;
    section = candidates[candidates.length - 1];
  } else {
    section = {
      offsetLine: 0,
      offsetColumn: 0,
      lines: mapData.lines,
      sources: mapData.sources,
      sourceRoot: mapData.sourceRoot,
      dir: mapData.dir,
    };
  }
  const localLine = generatedLine - section.offsetLine;
  if (localLine < 0) return null;
  if (localLine >= section.lines.length) return null;
  const localColumn = localLine === 0
    ? generatedColumn - section.offsetColumn
    : generatedColumn;
  const lineSegments = section.lines[localLine];
  let chosen = null;
  for (const segment of lineSegments) {
    if (segment.generatedColumn <= localColumn) chosen = segment;
    else break;
  }
  if (!chosen || chosen.sourceIndex === undefined) return null;
  const source = section.sources[chosen.sourceIndex];
  if (typeof source !== 'string') return null;
  return {
    path: resolveSource(source, section.sourceRoot, section.dir),
    line: chosen.originalLine + 1,
    column: chosen.originalColumn + 1,
  };
}

const MAPPING_URL_RE = /\/\/[#@]\s*sourceMappingURL=([^\s*]+)/g;
const DEMO_MARKER_RE = /APISHIELD_DEMO_[0-9A-Z]{12}/g;

function scanLocations(rootDir, scriptFiles) {
  const locations = [];
  const mapErrors = [];

  for (const file of scriptFiles) {
    let text;
    try {
      text = fs.readFileSync(path.join(rootDir, file), 'utf8');
    } catch {
      continue;
    }

    const lines = text.split(/\r\n|\r|\n/);
    let mappingUrl = null;
    MAPPING_URL_RE.lastIndex = 0;
    let match;
    while ((match = MAPPING_URL_RE.exec(text)) !== null) {
      mappingUrl = match[1].trim();
    }

    let mapData = null;
    if (mappingUrl !== null) {
      mapData = loadMap(rootDir, file, mappingUrl, mapErrors);
    }

    lines.forEach((line, lineIndex) => {
      DEMO_MARKER_RE.lastIndex = 0;
      let markerMatch;
      while ((markerMatch = DEMO_MARKER_RE.exec(line)) !== null) {
        const column = line.slice(0, markerMatch.index).length + 1;
        let original = null;
        if (mapData) {
          original = locateMarker(mapData, lineIndex, markerMatch.index);
        }
        locations.push({ file, line: lineIndex + 1, column, original });
      }
    });
  }

  locations.sort((a, b) => {
    if (a.file !== b.file) return a.file < b.file ? -1 : 1;
    if (a.line !== b.line) return a.line - b.line;
    return a.column - b.column;
  });
  mapErrors.sort((a, b) => {
    if (a.file !== b.file) return a.file < b.file ? -1 : 1;
    return a.reason < b.reason ? -1 : a.reason > b.reason ? 1 : 0;
  });
  return { locations, mapErrors };
}

/* ------------------------------------------------------------------ */
/* audit                                                               */
/* ------------------------------------------------------------------ */

export function audit(root, manifest) {
  const rootDir = typeof root === 'string' ? root : '';
  const source = manifest && typeof manifest === 'object' ? manifest : {};

  const entryInput = source.entries && typeof source.entries === 'object' ? source.entries : {};
  const localeInput = source.locales && typeof source.locales === 'object' ? source.locales : {};
  const assetInput = Array.isArray(source.assets) ? source.assets : [];
  const moduleInput = source.modules && typeof source.modules === 'object' ? source.modules : {};

  const missing = [];
  const missingSeen = new Set();
  const addMissing = (kind, owner, file) => {
    const key = `${kind}|${owner === null ? '' : owner}|${file}`;
    if (missingSeen.has(key)) return;
    missingSeen.add(key);
    missing.push({ kind, owner, file });
  };

  const referenced = new Set();
  const entryPairs = [];
  for (const [owner, file] of Object.entries(entryInput)) {
    entryPairs.push([owner, file]);
    if (!isRelativeRef(file) || !isRegularFile(rootDir, file)) {
      addMissing('entry', owner, String(file));
    } else {
      referenced.add(file);
    }
  }

  for (const [locale, files] of Object.entries(localeInput)) {
    const list = Array.isArray(files) ? files : [];
    for (const file of list) {
      if (!isRelativeRef(file) || !isRegularFile(rootDir, file)) {
        addMissing('locale', locale, String(file));
      } else {
        referenced.add(file);
      }
    }
  }

  for (const file of assetInput) {
    if (!isRelativeRef(file) || !isRegularFile(rootDir, file)) {
      addMissing('asset', null, String(file));
    } else {
      referenced.add(file);
    }
  }

  for (const [module, deps] of Object.entries(moduleInput)) {
    if (!isRelativeRef(module) || !isRegularFile(rootDir, module)) {
      addMissing('module', module, String(module));
    } else {
      referenced.add(module);
    }
    const list = Array.isArray(deps) ? deps : [];
    for (const dep of list) {
      if (!isRelativeRef(dep) || !isRegularFile(rootDir, dep)) {
        addMissing('dependency', module, String(dep));
      } else {
        referenced.add(dep);
      }
    }
  }

  missing.sort(compareRef);

  const allFiles = walkFiles(rootDir);
  const existingFiles = new Set(allFiles);
  const orphan = allFiles
    .filter(file => !file.endsWith('.map') && !referenced.has(file))
    .sort();

  const integrity = checkIntegrity(
    rootDir,
    entryPairs.filter(([, file]) => isRelativeRef(file) && existingFiles.has(file)),
    existingFiles,
    source.integrity,
  );

  const cycles = findCycles(moduleInput);

  const scriptFiles = allFiles.filter(file => /\.(js|mjs|cjs)$/.test(file));
  const { locations, mapErrors } = scanLocations(rootDir, scriptFiles);

  return { orphan, missing, integrity, cycles, locations, mapErrors };
}

/* ------------------------------------------------------------------ */
/* CLI                                                                 */
/* ------------------------------------------------------------------ */

const read = filename => JSON.parse(fs.readFileSync(filename, 'utf8'));

export function main([command, ...args]) {
  if (command === 'clean' && args.length === 1) return clean(read(args[0]));
  if (command === 'audit' && args.length === 2) return audit(args[0], read(args[1]));
  if (command === 'review' && args.length === 3) {
    return { clean: clean(read(args[0])), audit: audit(args[1], read(args[2])) };
  }
  throw new Error('expected clean CONFIG, audit ROOT MANIFEST or review CONFIG ROOT MANIFEST');
}

const entry = process.argv[1];
if (entry && fs.existsSync(entry) && import.meta.url === pathToFileURL(fs.realpathSync(entry)).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (error) {
    console.log(JSON.stringify({ error: error.message }));
    process.exitCode = 1;
  }
}
