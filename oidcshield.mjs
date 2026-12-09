import { createHash } from 'node:crypto';
import fs from 'node:fs';
import { isIP } from 'node:net';
import os from 'node:os';
import path from 'node:path';

const reserved = new Set(['__proto__', 'constructor', 'prototype']);
const list = (value) => Array.isArray(value) ? value : [];
const record = (value) => value !== null && typeof value === 'object' && !Array.isArray(value) ? value : {};
const string = (value) => typeof value === 'string' ? value : '';
const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;

function parseUrl(value, base) {
  try { return new URL(value, base); }
  catch { return null; }
}

function discardReserved(value, onDrop) {
  if (value === null || typeof value !== 'object') return value;
  for (const key of Object.keys(value)) {
    if (reserved.has(key)) {
      delete value[key];
      onDrop();
    } else {
      discardReserved(value[key], onDrop);
    }
  }
  return value;
}

function publicV4(host) {
  const [a, b, c] = host.split('.').map(Number);
  return !(a === 0 || a === 10 || a === 127 || a >= 224 ||
    (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) ||
    (a === 192 && b === 0 && (c === 0 || c === 2)) ||
    (a === 198 && (b === 18 || b === 19 || (b === 51 && c === 100))) ||
    (a === 203 && b === 0 && c === 113));
}

function publicHttps(input) {
  if (typeof input !== 'string' || /[\s\u0000-\u001f\u007f\\*]/u.test(input)) return false;
  const parts = /^https:\/\/([^/?#]+)([^?#]*)/i.exec(input);
  if (!parts || parts[1].includes('@') || input.includes('?')) return false;
  // Check the raw path before the URL parser can normalize dot segments.
  let rawPath = parts[2];
  try {
    while (rawPath.includes('%')) {
      const next = decodeURIComponent(rawPath);
      if (next.length >= rawPath.length) break;
      rawPath = next;
      if (/[\\*?#\s\u0000-\u001f\u007f]/u.test(rawPath)) return false;
      if (/(?:^|\/)\.{1,2}(?:\/|$)/.test(rawPath)) return false;
    }
  } catch {
    return false;
  }
  if (/(?:^|\/)\.{1,2}(?:\/|$)/.test(rawPath)) return false;
  const url = parseUrl(input);
  if (!url || url.username || url.password) return false;
  const host = url.hostname.toLowerCase().replace(/\.$/, '');
  if (isIP(host) === 4) return publicV4(host);
  // Require IPv6 global unicast, excluding special-use prefixes and mapped addresses.
  if (host.startsWith('[')) return /^\[[23][0-9a-f]{3}:/.test(host) &&
    !/^\[(?:2001:(?:0*:|db8:)|2002:|3fff:)/.test(host);
  return /^[a-z0-9-]+(?:\.[a-z0-9-]+)+$/.test(host) &&
    !/\.(?:localhost|local|internal|lan|home|onion|arpa)$/.test(host);
}

const namedEntities = new Map([
  ['amp', '&'], ['colon', ':'], ['tab', '\t'], ['newline', '\n'],
  ['sol', '/'], ['bsol', '\\'], ['commat', '@'], ['period', '.'],
  ['num', '#'], ['ast', '*'], ['quot', '"'], ['apos', "'"],
  ['lt', '<'], ['gt', '>'], ['nbsp', '\u00a0'],
]);
const entityPattern = /&(?:#(x[\da-f]+|\d+);?|([a-z][a-z0-9]*);|((?:amp|lt|gt|quot|nbsp))(?![a-z0-9=]))/gi;

function decodeEntities(value) {
  return value.replace(entityPattern, (match, numeric, named, legacy) => {
    if (!numeric) return namedEntities.get((named ?? legacy).toLowerCase()) ?? match;
    const hex = numeric[0].toLowerCase() === 'x';
    const point = Number.parseInt(hex ? numeric.slice(1) : numeric, hex ? 16 : 10);
    return point > 0 && point <= 0x10ffff && !(point >= 0xd800 && point <= 0xdfff)
      ? String.fromCodePoint(point) : '\ufffd';
  });
}

function decodeLink(value) {
  for (let layer = 0; layer < 12; layer++) {
    const decoded = decodeEntities(value);
    if (decoded === value) return decoded;
    value = decoded;
  }
  return '';
}

function escapeText(value) {
  return value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
}
const escapeAttr = (value) => escapeText(value).replaceAll('"', '&quot;');

const allowedTags = new Set(['p', 'strong', 'em', 'b', 'i', 'u', 'span', 'ul', 'ol', 'li', 'br', 'code', 'a']);
const blockedTags = new Set(['script', 'style', 'iframe', 'object', 'svg', 'math', 'form', 'template',
  'noscript', 'textarea', 'xmp', 'plaintext', 'title']);
const rawClosings = new Map(['script', 'style', 'iframe', 'textarea', 'xmp', 'title'].map((tag) =>
  [tag, new RegExp('</' + tag + '(?=[\\t\\n\\f\\r />])', 'ig')]));
const voidTags = new Set(['base', 'meta', 'embed', 'link', 'input', 'img', 'hr', 'source', 'br']);
const attributePattern = /([^\s=/"'<>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;

function tagEnd(html, start) {
  let quote = '';
  for (let i = start; i < html.length; i++) {
    const char = html[i];
    if (quote) {
      if (char === quote) quote = '';
    } else if (char === '"' || char === "'") quote = char;
    else if (char === '>') return i;
  }
  return -1;
}

const namedColor = /^[a-z]+$/i;
const hexColor = /^#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$/i;
const rgbColor = /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*(0|1|0?\.\d+)\s*)?\)$/i;
const hslColor = /^hsla?\(\s*(\d{1,3})(?:deg)?\s*,\s*(\d{1,3})%\s*,\s*(\d{1,3})%\s*(?:,\s*(0|1|0?\.\d+)\s*)?\)$/i;
const fontWeight = /^(?:normal|bold|bolder|lighter|[1-9]\d{2})$/i;
const textDecorationToken = /^(?:underline|line-through|none)$/i;

function safeColor(value) {
  if (namedColor.test(value) || hexColor.test(value)) return value.toLowerCase();
  const rgb = rgbColor.exec(value);
  if (rgb) {
    const [, r, g, b, a] = rgb;
    if ([r, g, b].some((n) => Number(n) > 255)) return null;
    return a === undefined ? `rgb(${Number(r)},${Number(g)},${Number(b)})`
      : `rgba(${Number(r)},${Number(g)},${Number(b)},${a})`;
  }
  const hsl = hslColor.exec(value);
  if (hsl) {
    const [, h, s, l, a] = hsl;
    if (Number(h) > 360 || Number(s) > 100 || Number(l) > 100) return null;
    return a === undefined ? `hsl(${Number(h)},${Number(s)}%,${Number(l)}%)`
      : `hsla(${Number(h)},${Number(s)}%,${Number(l)}%,${a})`;
  }
  return null;
}

function safeStyle(value, drop) {
  const safe = [];
  for (const declaration of value.split(';')) {
    const trimmed = declaration.trim();
    if (!trimmed) continue;
    const match = /^([a-z-]+)\s*:\s*(.+)$/i.exec(trimmed);
    if (!match) { drop(); continue; }
    const property = match[1].toLowerCase();
    const rawValue = match[2].trim();
    if (property === 'color' || property === 'background-color') {
      const color = safeColor(rawValue);
      if (color) safe.push(property + ':' + color);
      else drop();
    } else if (property === 'font-weight') {
      if (fontWeight.test(rawValue)) safe.push(property + ':' + rawValue.toLowerCase());
      else drop();
    } else if (property === 'text-decoration') {
      const tokens = rawValue.split(/\s+/).filter(Boolean);
      if (tokens.length && tokens.every((token) => textDecorationToken.test(token)) &&
          tokens.some((token) => /^(?:underline|line-through)$/i.test(token))) {
        safe.push(property + ':' + tokens.map((token) => token.toLowerCase()).join(' '));
      } else drop();
    } else {
      drop();
    }
  }
  return safe.join(';');
}

function renderOpeningTag(tag, source, drop) {
  const attrs = new Map();
  for (const [_, name, quoted, single, bare] of source.matchAll(attributePattern)) {
    const key = name.toLowerCase();
    if (attrs.has(key)) {
      drop();
      continue;
    }
    const value = quoted ?? single ?? bare ?? '';
    if (tag === 'a' && key === 'href') {
      const url = decodeLink(value);
      if (publicHttps(url)) attrs.set(key, url);
      else drop();
    } else if (key === 'title') {
      attrs.set(key, decodeEntities(value));
    } else if (key === 'style') {
      const style = safeStyle(value, drop);
      if (style) attrs.set(key, style);
    } else {
      drop();
    }
  }
  return '<' + tag + [...attrs].map(([key, value]) => ' ' + key + '="' + escapeAttr(value) + '"').join('') + '>';
}

function cleanMarkup(html, drop) {
  const pieces = [];
  const stack = [];
  const openTags = new Map();
  const suppressed = [];
  html = html.replace(/<!--(?:-?>|[\s\S]*?(?:--!?>|$))/g, () => { drop(); return ''; });
  for (let cursor = 0; cursor < html.length;) {
    const blocked = suppressed.at(-1);
    if (blocked === 'plaintext') break;
    const rawClosing = rawClosings.get(blocked);
    if (rawClosing) {
      rawClosing.lastIndex = cursor;
      const closingMatch = rawClosing.exec(html);
      if (!closingMatch) break;
      cursor = closingMatch.index;
    }
    const next = html.indexOf('<', cursor);
    if (next < 0) {
      if (!suppressed.length) pieces.push(escapeText(decodeEntities(html.slice(cursor))));
      break;
    }
    if (!suppressed.length && next > cursor) pieces.push(escapeText(decodeEntities(html.slice(cursor, next))));
    cursor = next + 1;
    const match = /^(\/?)([a-z][a-z0-9:-]*)(?=[\t\n\f\r />]|$)/i.exec(html.slice(cursor));
    if (!match && !/[!?]/.test(html[cursor] ?? '')) {
      if (!suppressed.length) pieces.push('&lt;');
      continue;
    }
    const end = tagEnd(html, cursor + (match?.[0].length ?? 1));
    if (end < 0) { if (!suppressed.length) drop(); break; }
    const attrs = html.slice(cursor + (match?.[0].length ?? 1), end);
    cursor = end + 1;
    if (!match) { if (!suppressed.length) drop(); continue; }
    const closing = match[1] === '/';
    const tag = match[2].toLowerCase();
    const foreignVoid = (tag === 'svg' || tag === 'math') && attrs.endsWith('/');
    if (suppressed.length) {
      const top = suppressed.at(-1);
      if (closing && top === tag) suppressed.pop();
      else if (!closing && blockedTags.has(tag) && !foreignVoid) suppressed.push(tag);
      continue;
    }
    if (blockedTags.has(tag)) {
      if (!closing) {
        drop();
        if (!foreignVoid) suppressed.push(tag);
      }
    } else if (!allowedTags.has(tag)) {
      if (!closing) drop();
    } else if (closing) {
      if (!openTags.get(tag)) continue;
      let closed;
      do {
        closed = stack.pop();
        openTags.set(closed, openTags.get(closed) - 1);
        pieces.push('</' + closed + '>');
      } while (closed !== tag);
    } else {
      pieces.push(renderOpeningTag(tag, attrs, drop));
      if (!voidTags.has(tag)) {
        stack.push(tag);
        openTags.set(tag, (openTags.get(tag) ?? 0) + 1);
      }
    }
  }
  while (stack.length) pieces.push('</' + stack.pop() + '>');
  return pieces.join('');
}

function relativeFile(value) {
  return typeof value === 'string' && value !== '' && !/[\\:\u0000-\u001f\u007f]/.test(value) &&
    value.split('/').every((part) => part !== '' && part !== '.' && part !== '..');
}

function inventory(root) {
  const files = new Set();
  const directories = [''];
  while (directories.length) {
    const prefix = directories.pop();
    for (const dirent of fs.readdirSync(path.join(root, prefix), { withFileTypes: true })) {
      const file = prefix ? prefix + '/' + dirent.name : dirent.name;
      if (dirent.isDirectory()) directories.push(file);
      else if (dirent.isFile()) files.add(file);
    }
  }
  return files;
}

function simpleCycles(graph) {
  const reverse = new Map([...graph.keys()].map((key) => [key, []]));
  for (const [from, targets] of graph) for (const target of targets) reverse.get(target).push(from);
  const incoming = new Map([...reverse].map(([key, parents]) => [key, parents.length]));
  const acyclic = [...graph.keys()].filter((key) => incoming.get(key) === 0);
  for (const key of acyclic) {
    for (const target of graph.get(key)) {
      const degree = incoming.get(target) - 1;
      incoming.set(target, degree);
      if (degree === 0) acyclic.push(target);
    }
  }
  const cycles = [];
  for (const start of [...graph.keys()].sort(compare)) {
    if (!incoming.get(start) || !graph.get(start).size) continue;
    // Only visit nodes that can return to the smallest key without a smaller key.
    const returning = new Set([start]);
    const pending = [start];
    while (pending.length) {
      for (const from of reverse.get(pending.pop())) {
        if (from > start && incoming.get(from) && !returning.has(from)) { returning.add(from); pending.push(from); }
      }
    }
    const route = [start];
    const onRoute = new Set(route);
    const edges = [graph.get(start).values()];
    while (edges.length) {
      const next = edges.at(-1).next();
      if (next.done) {
        edges.pop();
        onRoute.delete(route.pop());
      } else if (next.value === start) {
        cycles.push([...route, start]);
      } else if (returning.has(next.value) && !onRoute.has(next.value)) {
        route.push(next.value);
        onRoute.add(next.value);
        edges.push(graph.get(next.value).values());
      }
    }
  }
  return cycles;
}

const digits = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

function segmentDeltas(segment) {
  const values = [];
  let number = 0;
  let shift = 0;
  for (const char of segment) {
    const digit = digits.indexOf(char);
    if (digit < 0 || shift > 30) return null;
    number += (digit & 31) * 2 ** shift;
    if (digit & 32) {
      shift += 5;
    } else {
      const magnitude = Math.floor(number / 2);
      values.push(number % 2 ? -magnitude : magnitude);
      number = shift = 0;
    }
  }
  return shift === 0 && [1, 4, 5].includes(values.length) ? values : null;
}

const commonSecrets = [
  ['aws_key', /\bAKIA[A-Z0-9]{16}\b/],
  ['github_token', /\bghp_[A-Za-z0-9]{20,}\b/],
  ['stripe_key', /\bsk_live_[A-Za-z0-9]{16,}\b/],
  ['private_key', /-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----/],
];

function sourceName(root, file) {
  if (/^[a-z][a-z0-9+.-]*:/i.test(file) || file.startsWith('//') || file.startsWith('/')) return file;
  if (!root) return path.posix.normalize(file);
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(root)) {
    return parseUrl(file, root.replace(/\/?$/, '/'))?.href ?? file;
  }
  return path.posix.join(root, file);
}

const coordinateOrder = (a, b) => a.line - b.line || a.column - b.column;
const offsetBy = (base, offset) => ({
  line: base.line + offset.line, column: offset.column + (offset.line === 0 ? base.column : 0),
});

function collectMapFindings(map, origin, end, report) {
  if (map?.version !== 3) return;
  const sources = list(map.sources);
  const credentials = list(map.sourcesContent).map((content) => {
    const matches = new Map();
    for (const [line, text] of string(content).split(/\r\n|[\r\n\u2028\u2029]/).entries()) {
      const kinds = secretPatterns.filter(([, pattern]) => pattern.test(text)).map(([kind]) => kind);
      if (kinds.length) matches.set(line, kinds);
    }
    return matches;
  });
  if (!credentials.some((matches) => matches.size)) return;
  const best = new Map();
  let source = 0;
  let originalLine = 0;
  let originalColumn = 0;
  let name = 0;
  for (const [line, segments] of string(map.mappings).split(';').entries()) {
    let column = 0;
    for (const segment of segments.split(',')) {
      const delta = segmentDeltas(segment);
      if (!delta) continue;
      column += delta[0];
      if (delta.length === 1) continue;
      source += delta[1];
      originalLine += delta[2];
      originalColumn += delta[3];
      name += delta[4] ?? 0;
      const kinds = credentials[source]?.get(originalLine);
      if (!kinds || column < 0 || originalColumn < 0 || (delta.length === 5 && name < 0) ||
        typeof sources[source] !== 'string' || !sources[source]) continue;
      const generated = offsetBy(origin, { line, column });
      if (coordinateOrder(generated, end) >= 0) continue;
      const key = source + ':' + originalLine;
      const prior = best.get(key);
      if (!prior || coordinateOrder(generated, prior.generated) < 0) {
        best.set(key, { generated, source, originalLine, kinds });
      }
    }
  }
  for (const { generated, source, originalLine, kinds } of best.values()) {
    for (const kind of kinds) report(generated, sourceName(string(map.sourceRoot), sources[source]), originalLine, kind);
  }
}

function mapPositions(map, origin, end, report) {
  if (map?.version !== 3) return;
  if (Array.isArray(map.sections)) {
    for (const section of map.sections) {
      const submap = section && section.map;
      if (!submap || submap.version !== 3) continue;
      collectMapFindings(submap, section.offset ?? { line: 0, column: 0 }, end, report);
    }
    return;
  }
  collectMapFindings(map, origin, end, report);
}

function sourceMap(file, code, read) {
  let last;
  const directive = /^[\t ]*\/\/[#@][\t ]*sourceMappingURL[\t ]*=[\t ]*(\S+)[\t ]*\r?$|\/\*[#@]\s*sourceMappingURL\s*=\s*([^\s*]+)\s*\*\//gm;
  for (const match of code.matchAll(directive)) last = match[1] ?? match[2];
  if (!last) return null;
  if (/^data:/i.test(last)) {
    const base64 = /;base64,([\w+/=]+)$/i.exec(last);
    if (!base64) return null;
    try { return JSON.parse(Buffer.from(base64[1], 'base64').toString('utf8')); }
    catch { return null; }
  }
  const ref = decodeURIComponent(last);
  if (!ref || ref.startsWith('/') || /[:\\\u0000-\u001f]/.test(ref)) return null;
  const target = path.posix.join(path.posix.dirname(file), ref);
  const body = read(target);
  return body ? JSON.parse(body.toString('utf8')) : null;
}

const compareCycle = (a, b) => {
  const length = Math.min(a.length, b.length);
  for (let i = 0; i < length; i++) {
    const order = compare(a[i], b[i]);
    if (order) return order;
  }
  return a.length - b.length;
};

function orderedCycles(cycles) {
  const unique = new Map(cycles.map((cycle) => [JSON.stringify(cycle), cycle]));
  return [...unique.values()].sort(compareCycle);
}

const uniqueSorted = (rows, fields) => {
  const key = (row) => JSON.stringify(fields.map((field) => row[field]));
  return [...new Map(rows.map((row) => [key(row), row])).values()].sort((a, b) => {
    for (const field of fields) {
      const order = compare(a[field], b[field]);
      if (order) return order;
    }
    return 0;
  });
};

function auditBuild(root) {
  const files = inventory(root);
  const manifestPath = path.join(root, manifestName);
  const manifest = files.has(manifestName) ? readManifest(fs.readFileSync(manifestPath, 'utf8')) : [];
  const byKey = new Map(manifest.filter((row) => row.module && !reserved.has(row.entry)).map((row) => [row.entry, row]));
  const referenced = new Set();
  const broken = [];
  const sri = [];
  const graph = new Map([...byKey.keys()].map((entry) => [entry, new Set()]));
  const buffers = new Map();
  const digests = new Map();
  const read = (file) => {
    if (!relativeFile(file) || !files.has(file)) return null;
    if (!buffers.has(file)) buffers.set(file, fs.readFileSync(path.join(root, file)));
    return buffers.get(file);
  };

  for (const { entry, file, integrity, strong, deps, module } of manifest) {
    if (relativeFile(file)) referenced.add(file);
    const body = read(file);
    if (!body) broken.push({ entry, ref: string(file), reason: 'missing_file' });
    else {
      const integrityMatch = /^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$/s.exec(string(integrity).trim());
      if (strong && !(integrityMatch && (integrityMatch[1] === 'sha384' || integrityMatch[1] === 'sha512'))) {
        sri.push({ entry, file, reason: 'weak_or_missing_sri' });
      }
      if (integrityMatch) {
        const [, algorithm, expected] = integrityMatch;
        const key = JSON.stringify([file, algorithm]);
        if (!digests.has(key)) digests.set(key, createHash(algorithm).update(body).digest('base64'));
        if (digests.get(key) !== expected) sri.push({ entry, file, reason: 'mismatch' });
      }
    }
    for (const dep of list(deps)) {
      if (!byKey.has(dep)) broken.push({ entry, ref: string(dep), reason: 'missing_key' });
      else if (module) graph.get(entry)?.add(dep);
    }
  }
  for (const [entry, targets] of graph) graph.set(entry, new Set([...targets].sort(compare)));
  const findings = [];
  for (const file of [...files].sort(compare)) {
    if (!/\.(?:js|mjs|cjs)$/i.test(file)) continue;
    let map;
    try { map = sourceMap(file, read(file).toString('utf8'), read); }
    catch (err) { if (!(err instanceof SyntaxError || err instanceof URIError)) throw err; }
    if (!map) continue;
    mapPositions(map, { line: 0, column: 0 }, { line: Infinity, column: Infinity },
      (pos, orig_source, originalLine, kind) => findings.push({
        gen_file: file, gen_line: pos.line + 1, gen_col: pos.column + 1,
        orig_source, orig_line: originalLine + 1, kind,
      }));
  }
  return {
    ok: true,
    orphan_assets: [...files].filter((file) => isAsset(file) && !referenced.has(file)).sort(compare),
    broken_refs: uniqueSorted(broken, ['entry', 'ref', 'reason']),
    sri_failures: uniqueSorted(sri, ['entry', 'reason', 'file']),
    import_cycles: orderedCycles(simpleCycles(graph)),
    secret_findings: uniqueSorted(findings, ['gen_file', 'gen_line', 'gen_col', 'kind', 'orig_source', 'orig_line']),
  };
}

const secretPatterns = [...commonSecrets, ['registration_secret', /\breg_demo_[a-z0-9]{20,}\b/]];
const manifestName = 'sdk-release.ndjson';
const isAsset = (file) => /^(?:browser|worker|metadata)\//.test(file) && /\.(?:[cm]?js|css|json|html|wasm)$/i.test(file);
const readJournal = (text) => text.split(/\r?\n/).filter((line) => line.trim()).map((line) => record(JSON.parse(line)));
const signingAlgorithms = new Set(['RS256', 'RS384', 'RS512', 'PS256', 'PS384', 'PS512', 'ES256', 'ES384', 'ES512', 'EdDSA']);
const endpointAllowed = (url) => publicHttps(url) && !url.includes('#');
const validId = (id) => /^[a-zA-Z0-9][\w.-]{0,95}$/.test(string(id)) && !reserved.has(id);
const registrationKey = ({ tenant, client_id }) => validId(tenant) && validId(client_id) ? tenant + '/' + client_id : '';

function cleanRegistration(input, count) {
  const { tenant, client_id, metadata: raw, consent } = input;
  const request = record(raw);
  const metadata = {};
  for (const field of ['redirect_uris', 'post_logout_redirect_uris']) {
    metadata[field] = [...new Set(list(request[field]).filter((value) => {
      if (endpointAllowed(value)) return true;
      count('endpoint', field);
      return false;
    }))];
  }
  for (const field of ['issuer', 'jwks_uri']) {
    if (endpointAllowed(request[field])) metadata[field] = request[field];
    else if (field === 'issuer' || Object.hasOwn(request, field)) count('endpoint', field);
  }
  metadata.response_types = [...new Set(list(request.response_types).filter((response) => {
    if (response === 'code') return true;
    count('policy', 'response_types');
    return false;
  }))];
  metadata.grant_types = [...new Set(list(request.grant_types).filter((grant) => {
    if (grant === 'authorization_code' || grant === 'refresh_token') return true;
    count('policy', 'grant_types');
    return false;
  }))];
  if (!metadata.grant_types.includes('authorization_code')) {
    metadata.grant_types.unshift('authorization_code');
    count('policy', 'grant_types');
  }
  if (request.require_pkce !== true || request.pkce_method !== 'S256') count('policy', 'pkce');
  metadata.require_pkce = true;
  metadata.pkce_method = 'S256';
  const alg = request.id_token_signed_response_alg;
  if (!signingAlgorithms.has(alg)) count('policy', 'id_token_signed_response_alg');
  metadata.id_token_signed_response_alg = signingAlgorithms.has(alg) ? alg : 'RS256';

  const clientType = request.client_type === 'confidential' ? 'confidential' : 'public';
  metadata.client_type = clientType;
  const secret = string(request.client_secret);
  const usableSecret = /^[!-~]{32,}$/.test(secret);
  if (clientType === 'confidential' && usableSecret) metadata.client_secret = '***REDACTED***';
  else if (clientType === 'confidential' || Object.hasOwn(request, 'client_secret')) count('policy', 'client_secret');

  const enabled = Boolean(metadata.issuer && metadata.redirect_uris.length && metadata.response_types.includes('code') &&
    (clientType === 'public' || usableSecret));
  const clean = { tenant, client_id, enabled, metadata };
  if (typeof consent === 'string') clean.consent = cleanMarkup(consent, () => count('markup', 'consent'));
  return clean;
}

function cleanJournal(input) {
  const counters = { blocked_endpoint: 0, blocked_policy: 0, blocked_callback: 0, blocked_markup: 0, blocked_key: 0 };
  const violations = new Set();
  const count = (kind, where) => { counters['blocked_' + kind]++; violations.add(where); };
  const rows = discardReserved(input, () => count('key', 'reserved_key'));
  const registrations = [];
  const byKey = new Map();
  const ambiguous = new Set();
  for (const row of rows) {
    if (row.record !== 'registration') continue;
    const key = registrationKey(row);
    if (!key) { count('policy', 'registration:invalid_identity'); continue; }
    if (byKey.has(key)) { ambiguous.add(key); count('policy', key + ':duplicate_registration'); continue; }
    const registration = cleanRegistration(row, (kind, field) => count(kind, key + ':' + field));
    byKey.set(key, registration);
    registrations.push(registration);
  }
  for (const key of ambiguous) byKey.get(key).enabled = false;
  const seenStates = new Set();
  const accepted_callbacks = [];
  for (const row of rows) {
    if (row.record !== 'callback') continue;
    const { request_id, tenant, client_id, phase, redirect_uri, issuer, state, expected_state } = row;
    const key = registrationKey(row);
    const registration = byKey.get(key);
    const stateKey = JSON.stringify([key, phase, state]);
    const phaseName = string(phase);
    const field = phaseName === 'login' ? 'redirect_uris' : 'post_logout_redirect_uris';
    const eligible = registration?.enabled && (phaseName === 'login' || phaseName === 'logout') &&
      registration.metadata[field].includes(redirect_uri) &&
      registration.metadata.issuer === issuer && /^[a-zA-Z0-9_-]{16,128}$/.test(string(state)) &&
      expected_state === state && !seenStates.has(stateKey) && validId(request_id);
    if (!eligible) count('callback', (validId(request_id) ? request_id : 'callback') + ':rejected');
    else {
      seenStates.add(stateKey);
      accepted_callbacks.push({ request_id, tenant, client_id, phase, redirect_uri });
    }
  }
  return { ok: true, config: { registrations, accepted_callbacks }, registration_violations: [...violations].sort(compare), ...counters };
}

function readManifest(text) {
  const rows = [];
  for (const row of readJournal(text)) {
    if (!validId(row.label)) continue;
    const file = row.artifact;
    if (row.record === 'target') {
      rows.push({ entry: 'target:' + row.label, file, integrity: row.digest, strong: true, deps: row.requires });
      rows.push({ entry: 'metadata:' + row.label, file: row.declarations, strong: false });
    } else if (row.record === 'piece') {
      rows.push({ entry: row.label, file, integrity: row.digest, strong: row.tier === 'bootstrap', deps: row.requires, module: true });
    }
  }
  return rows;
}

function benchmark() {
  const started = performance.now();
  const registrationCount = 1800;
  const moduleCount = 410;
  const assetCount = 35;
  const journal = [];
  for (let i = 0; i < registrationCount; i++) {
    const cb = 'https://apps.login.example/continue/' + i;
    const id = ['front', i].join('-');
    const issuer = 'https://login.example/realm';
    const state = 'artifact_observation_' + i;
    journal.push({ record: 'registration', tenant: 'east', client_id: id, metadata: {
      issuer, redirect_uris: [cb, 'http://local.invalid/'], response_types: ['code', 'token'], client_type: 'public',
      id_token_signed_response_alg: 'PS256', require_pkce: true, pkce_method: 'S256',
    }, consent: '<p>继续授权 <a href="https://manual.login.example/a">条款</a></p>' },
    { record: 'callback', request_id: 'c' + i, tenant: 'east', client_id: id,
      phase: 'login', redirect_uri: cb, issuer, state, expected_state: state });
  }
  const cleaned = cleanJournal(readJournal(journal.map((row) => JSON.stringify(row)).join('\n')));
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'oidcshield-'));
  let result;
  try {
    fs.mkdirSync(path.join(root, 'worker'), { recursive: true });
    const map = {
      version: 3, sources: ['registration.ts'], mappings: 'AAAA;AACA;AACA',
      sourcesContent: [Array.from({ length: 3 }, (_, i) => "const hint='reg_demo_0000000000000000000" + i + "';").join('\n')],
    };
    fs.writeFileSync(path.join(root, 'worker/registration.map'), JSON.stringify(map));
    const assets = Array.from({ length: assetCount }, (_, i) => {
      const artifact = 'worker/chunk' + i + '.js';
      const body = 'export const n=' + i + ';\n// worker line one\n// worker line two\n//# sourceMappingURL=registration.map\n';
      fs.writeFileSync(path.join(root, artifact), body);
      return { artifact, digest: 'sha512-' + createHash('sha512').update(body).digest('base64') };
    });
    const rows = Array.from({ length: moduleCount }, (_, i) => ({
      ...assets[i % assetCount], record: 'piece', label: 'p' + i, tier: 'bootstrap', requires: i ? ['p' + (i - 1)] : [],
    }));
    fs.writeFileSync(path.join(root, manifestName), rows.map((row) => JSON.stringify(row)).join('\n'));
    result = auditBuild(root);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
  return { ok: true, registrations: cleaned.config.registrations.length, callbacks: cleaned.config.accepted_callbacks.length,
    modules: moduleCount, findings: result.secret_findings.length, elapsed_sec: (performance.now() - started) / 1000 };
}

const [, , command, input] = process.argv;
if (command === 'clean' && input) console.log(JSON.stringify(cleanJournal(readJournal(fs.readFileSync(input, 'utf8')))));
else if (command === 'audit' && input) console.log(JSON.stringify(auditBuild(input)));
else if (command === 'bench') console.log(JSON.stringify(benchmark()));
else { console.error('usage: node oidcshield.mjs <clean|audit|bench> [path]'); process.exitCode = 2; }
