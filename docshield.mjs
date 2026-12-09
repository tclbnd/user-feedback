import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import net from 'node:net';
import { createHash } from 'node:crypto';
import { performance } from 'node:perf_hooks';
import { fileURLToPath } from 'node:url';

const compareText = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

function dedupeSorted(items, compare = compareText) {
  items.sort(compare);
  const out = [];
  for (const item of items) {
    if (!out.length || compare(out[out.length - 1], item) !== 0) out.push(item);
  }
  return out;
}

const NAMED_ENTITIES = new Map(Object.entries({
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©', reg: '®',
  trade: '™', hellip: '…', mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’',
  ldquo: '“', rdquo: '”', prime: '′', Prime: '″', colon: ':', sol: '/', rsol: '\\',
  Tab: '\t', NewLine: '\n', CR: '\r', space: ' ', nbsp: ' ', thinsp: ' ',
  '&#39;': "'",
}));

function decodeEntities(input) {
  if (typeof input !== 'string' || !input.includes('&')) return input;
  return input.replace(/&(#x[0-9a-fA-F]+|#[0-9]+|[A-Za-z][A-Za-z0-9-]+);?/g, (whole, body) => {
    if (body[0] === '#') {
      const hex = body[1] === 'x' || body[1] === 'X';
      const code = Number.parseInt(body.slice(hex ? 2 : 1), hex ? 16 : 10);
      if (Number.isInteger(code) && code >= 0 && code <= 0x10ffff) {
        try { return String.fromCodePoint(code); } catch { return whole; }
      }
      return whole;
    }
    return NAMED_ENTITIES.get(body) ?? NAMED_ENTITIES.get(`${body};`) ?? whole;
  });
}

function escapeHtml(value) {
  return String(value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function decodePercentDeep(value) {
  let current = value;
  for (let i = 0; i < 3; i += 1) {
    let decoded;
    try { decoded = decodeURIComponent(current); } catch { break; }
    if (decoded === current) break;
    current = decoded;
  }
  return current;
}

function ipv4IsPublic(ip) {
  const parts = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(ip);
  if (!parts) return false;
  const octets = parts.slice(1).map(Number);
  if (octets.some(n => n > 255)) return false;
  const n = ((octets[0] << 24) | (octets[1] << 16) | (octets[2] << 8) | octets[3]) >>> 0;
  const first = n >>> 24;
  const masked = bits => (n & bits) >>> 0;
  return !(
    first === 0 || first === 10 || first === 127 || first >= 224 ||
    masked(0xffc00000) === 0x64400000 || // 100.64.0.0/10 CGNAT
    masked(0xfff00000) === 0xac100000 || // 172.16.0.0/12
    masked(0xffff0000) === 0xc0a80000 || // 192.168.0.0/16
    masked(0xffff0000) === 0xa9fe0000 || // 169.254.0.0/16
    masked(0xffffff00) === 0xc0000000 || // 192.0.0.0/24
    masked(0xffffff00) === 0xc0000200 || // 192.0.2.0/24
    masked(0xffffff00) === 0xc0586300 || // 192.88.99.0/24
    masked(0xfffe0000) === 0xc6120000 || // 198.18.0.0/15
    masked(0xffffff00) === 0xc6336400 || // 198.51.100.0/24
    masked(0xffffff00) === 0xcb007100    // 203.0.113.0/24
  );
}

function expandIpv6(ip) {
  let text = ip.replace(/%.*$/, '');
  const lastColon = text.lastIndexOf(':');
  const tail = text.slice(lastColon + 1);
  if (tail.includes('.')) {
    const v4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(tail);
    if (!v4) return null;
    const octets = v4.slice(1).map(Number);
    if (octets.some(n => n > 255)) return null;
    text = `${text.slice(0, lastColon + 1)}${((octets[0] << 8) | octets[1]).toString(16)}:${((octets[2] << 8) | octets[3]).toString(16)}`;
  }
  const pieces = text.split('::');
  let groups;
  if (pieces.length === 2) {
    const left = pieces[0] ? pieces[0].split(':') : [];
    const right = pieces[1] ? pieces[1].split(':') : [];
    const missing = 8 - left.length - right.length;
    if (missing < 0) return null;
    groups = [...left, ...Array(missing).fill('0'), ...right];
  } else if (pieces.length === 1) {
    groups = text.split(':');
  } else {
    return null;
  }
  if (groups.length !== 8 || groups.some(g => !/^[0-9a-f]{1,4}$/i.test(g))) return null;
  return groups.map(g => Number.parseInt(g, 16));
}

function ipv6IsPublic(ip) {
  const g = expandIpv6(ip);
  if (!g) return false;
  if (g.every(n => n === 0)) return false;
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0 && g[6] === 0 && g[7] === 1) return false;
  if ((g[0] & 0xff00) === 0xff00) return false; // multicast
  if ((g[0] & 0xffc0) === 0xfe80) return false; // link-local
  if ((g[0] & 0xfe00) === 0xfc00) return false; // unique local
  if (g[0] === 0x2001 && g[1] === 0x0db8) return false; // documentation
  if (g[0] === 0x0100 && g[1] === 0) return false; // discard prefix
  if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
    return ipv4IsPublic(`${(g[6] >> 8) & 255}.${g[6] & 255}.${(g[7] >> 8) & 255}.${g[7] & 255}`);
  }
  if (g[0] === 0x2002) {
    return ipv4IsPublic(`${(g[1] >> 8) & 255}.${g[1] & 255}.${(g[2] >> 8) & 255}.${g[2] & 255}`);
  }
  return true;
}

function hostIsPublic(hostname) {
  const host = hostname.replace(/^\[|\]$/g, '').replace(/\.+$/, '').toLowerCase();
  const ipVersion = net.isIP(host);
  if (ipVersion === 4) return ipv4IsPublic(host);
  if (ipVersion === 6) return ipv6IsPublic(host);
  if (!/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$/.test(host)) return false;
  if (!host.includes('.')) return false;
  if (host === 'localhost' || host.endsWith('.localhost')) return false;
  const tld = host.slice(host.lastIndexOf('.') + 1);
  return !['local', 'localhost', 'localdomain', 'internal', 'lan', 'home', 'corp', 'intranet', 'invalid'].includes(tld);
}

function isSafeAddress(value) {
  if (typeof value !== 'string' || value.length === 0 || value.length > 16384) return false;
  const raw = decodeEntities(value);
  if (/\p{Cc}/u.test(raw) || /\s/u.test(raw) || raw.includes('\\')) return false;
  if (!/^https:\/\//i.test(raw)) return false;
  let url;
  try { url = new URL(raw); } catch { return false; }
  if (url.protocol.toLowerCase() !== 'https:') return false;
  const schemeMatch = /^[a-z][a-z0-9+.-]*:\/\//i.exec(raw);
  const authority = schemeMatch ? raw.slice(schemeMatch[0].length).split(/[/?#]/, 1)[0] : '';
  if (authority.includes('@') || url.username || url.password) return false;
  if (!hostIsPublic(url.hostname)) return false;
  const pathSegments = url.pathname.split('/');
  for (const segment of pathSegments) {
    const decoded = decodePercentDeep(segment);
    if (segment === '..' || decoded.split(/[\\/]/).some(part => part === '..')) return false;
  }
  return true;
}

const SERVER_VALUE_RE = /^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$/;
const TEMPLATE_NAME_RE = /^[A-Za-z][A-Za-z0-9_]*$/;

function isValidServerVariable(variable) {
  if (!variable || typeof variable !== 'object' || Array.isArray(variable)) return false;
  if (typeof variable.default !== 'string' || !SERVER_VALUE_RE.test(variable.default)) return false;
  if (Object.hasOwn(variable, 'enum')) {
    if (!Array.isArray(variable.enum) ||
      !variable.enum.every(value => typeof value === 'string' && SERVER_VALUE_RE.test(value)) ||
      !variable.enum.includes(variable.default)) return false;
  }
  return true;
}

function isValidServer(server) {
  if (!server || typeof server !== 'object' || Array.isArray(server) || typeof server.url !== 'string') return false;
  const url = server.url;
  const scheme = /^[a-z][a-z0-9+.-]*:\/\//i.exec(url);
  if (!scheme || scheme[0].toLowerCase() !== 'https://') return false;
  const afterScheme = url.slice(scheme[0].length);
  const authority = afterScheme.split(/[/?#]/, 1)[0];
  if (/[{}]/.test(authority)) return false;
  const references = [];
  for (const match of url.matchAll(/\{([^{}]*)\}/g)) references.push(match[1]);
  if (url.replace(/\{[^{}]*\}/g, '').includes('{') || url.replace(/\{[^{}]*\}/g, '').includes('}')) return false;
  if (references.some(name => !TEMPLATE_NAME_RE.test(name))) return false;
  const variables = server.variables;
  if (variables !== undefined) {
    if (!variables || typeof variables !== 'object' || Array.isArray(variables)) return false;
    for (const variable of Object.values(variables)) {
      if (!isValidServerVariable(variable)) return false;
    }
  }
  if (references.length) {
    if (!variables || typeof variables !== 'object' || Array.isArray(variables)) return false;
    for (const name of references) {
      if (!Object.hasOwn(variables, name) || !isValidServerVariable(variables[name])) return false;
    }
  }
  return isSafeAddress(url.replace(/\{[^{}]*\}/g, 'x'));
}

const ALLOWED_HTML_TAGS = new Set(['p', 'strong', 'em', 'b', 'i', 'u', 'span', 'ul', 'ol', 'li', 'br', 'code', 'pre', 'a', 'blockquote']);
const DROP_HTML_TAGS = new Set(['script', 'style', 'iframe', 'frame', 'frameset', 'object', 'embed', 'applet', 'form', 'input', 'button', 'textarea', 'select', 'option', 'optgroup', 'svg', 'math', 'link', 'meta', 'base', 'title', 'template', 'noscript']);
const VOID_HTML_TAGS = new Set(['br', 'img', 'hr', 'input', 'meta', 'link', 'area', 'base', 'col', 'embed', 'source', 'track', 'wbr']);
const RAW_TEXT_HTML_TAGS = new Set(['script', 'style', 'textarea', 'title']);
const SAFE_COLORS = new Set(['black', 'white', 'red', 'green', 'blue', 'gray', 'grey', 'navy', 'teal', 'purple', 'orange', 'transparent']);

function parseHtmlAttributes(text) {
  const attrs = [];
  let i = 0;
  while (i < text.length) {
    while (i < text.length && /\s/.test(text[i])) i += 1;
    if (i >= text.length) break;
    const nameStart = i;
    while (i < text.length && /[^\s=/>]/.test(text[i])) i += 1;
    const name = text.slice(nameStart, i);
    while (i < text.length && /\s/.test(text[i])) i += 1;
    let value = '';
    if (text[i] === '=') {
      i += 1;
      while (i < text.length && /\s/.test(text[i])) i += 1;
      if (text[i] === '"' || text[i] === "'") {
        const quote = text[i];
        const valueStart = i + 1;
        i += 1;
        while (i < text.length && text[i] !== quote) i += 1;
        value = text.slice(valueStart, i);
        if (text[i] === quote) i += 1;
      } else {
        const valueStart = i;
        while (i < text.length && !/\s/.test(text[i]) && text[i] !== '>' && text[i] !== '/') i += 1;
        value = text.slice(valueStart, i);
      }
    }
    if (name) attrs.push({ name: name.toLowerCase(), value });
  }
  return attrs;
}

function parseHtmlFragment(input) {
  const root = { type: 'root', children: [] };
  const stack = [root];
  let last = 0;
  let i = 0;
  const appendText = (end) => {
    if (end > last) stack[stack.length - 1].children.push({ type: 'text', value: input.slice(last, end) });
  };
  while (i < input.length) {
    if (input[i] !== '<') { i += 1; continue; }
    if (input.startsWith('<!--', i)) {
      const end = input.indexOf('-->', i + 4);
      appendText(i);
      i = end === -1 ? input.length : end + 3;
      last = i;
      continue;
    }
    if (input[i + 1] === '!' || input[i + 1] === '?') {
      const end = input.indexOf('>', i + 2);
      appendText(i);
      i = end === -1 ? input.length : end + 1;
      last = i;
      continue;
    }
    const closing = /^<\/\s*([a-zA-Z][a-zA-Z0-9-]*)\s*>/i.exec(input.slice(i));
    if (closing) {
      appendText(i);
      const tag = closing[1].toLowerCase();
      for (let k = stack.length - 1; k > 0; k -= 1) {
        if (stack[k].tag === tag) { stack.length = k; break; }
      }
      i += closing[0].length;
      last = i;
      continue;
    }
    const openingName = /^<([a-zA-Z][a-zA-Z0-9-]*)/.exec(input.slice(i));
    if (!openingName) { i += 1; continue; }
    const tag = openingName[1].toLowerCase();
    const nameEnd = i + openingName[0].length;
    let j = nameEnd;
    let quote = null;
    while (j < input.length) {
      const ch = input[j];
      if (quote) {
        if (ch === quote) quote = null;
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === '>') {
        break;
      }
      j += 1;
    }
    const tagEnd = input[j] === '>' ? j + 1 : j;
    const attributeText = input.slice(nameEnd, j);
    const selfClosing = /\/\s*$/.test(attributeText);
    appendText(i);
    const element = { type: 'element', tag, attrs: parseHtmlAttributes(attributeText), children: [] };
    stack[stack.length - 1].children.push(element);
    if (RAW_TEXT_HTML_TAGS.has(tag) && !selfClosing) {
      const close = new RegExp(`</${tag}\\s*>`, 'i').exec(input.slice(tagEnd));
      if (close) {
        element.children.push({ type: 'text', value: input.slice(tagEnd, tagEnd + close.index) });
        i = tagEnd + close.index + close[0].length;
      } else {
        element.children.push({ type: 'text', value: input.slice(tagEnd) });
        i = input.length;
      }
      last = i;
      continue;
    }
    if (!selfClosing && !VOID_HTML_TAGS.has(tag)) stack.push(element);
    i = tagEnd;
    last = i;
  }
  if (last < input.length) root.children.push({ type: 'text', value: input.slice(last) });
  return root;
}

function sanitizeStyleValue(rawStyle) {
  const declarations = [];
  for (const declaration of decodeEntities(rawStyle).split(';')) {
    const colon = declaration.indexOf(':');
    if (colon <= 0) continue;
    const property = declaration.slice(0, colon).trim().toLowerCase();
    const value = declaration.slice(colon + 1).trim();
    if (!value) continue;
    if (property === 'color' || property === 'background-color') {
      const normalized = value.toLowerCase();
      if (SAFE_COLORS.has(normalized) || /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(value)) {
        declarations.push(`${property}:${SAFE_COLORS.has(normalized) ? normalized : value}`);
      }
    } else if (property === 'font-weight') {
      const normalized = value.toLowerCase();
      if (normalized === 'normal' || normalized === 'bold' || /^[1-9]00$/.test(normalized)) {
        declarations.push(`${property}:${normalized}`);
      }
    } else if (property === 'text-decoration') {
      const normalized = value.toLowerCase();
      if (normalized === 'none' || normalized === 'underline' || normalized === 'line-through') {
        declarations.push(`${property}:${normalized}`);
      }
    }
  }
  return declarations.join(';');
}

function serializeHtmlNode(node) {
  if (node.type === 'text') return escapeHtml(decodeEntities(node.value));
  const { tag } = node;
  if (DROP_HTML_TAGS.has(tag)) return '';
  if (!ALLOWED_HTML_TAGS.has(tag)) return node.children.map(serializeHtmlNode).join('');
  const attributes = [];
  const seen = new Set();
  for (const attribute of node.attrs) {
    if (seen.has(attribute.name)) continue;
    seen.add(attribute.name);
    if (attribute.name === 'title') {
      attributes.push(`title="${escapeHtml(decodeEntities(attribute.value))}"`);
    } else if (tag === 'a' && attribute.name === 'href') {
      const href = decodeEntities(attribute.value);
      if (isSafeAddress(href)) attributes.push(`href="${escapeHtml(href)}"`);
    } else if (attribute.name === 'style') {
      const style = sanitizeStyleValue(attribute.value);
      if (style) attributes.push(`style="${escapeHtml(style)}"`);
    }
  }
  if (tag === 'br') return '<br>';
  const opening = `<${tag}${attributes.length ? ` ${attributes.join(' ')}` : ''}>`;
  return `${opening}${node.children.map(serializeHtmlNode).join('')}</${tag}>`;
}

function sanitizeRichText(value) {
  if (typeof value !== 'string') return value;
  return serializeHtmlNode(parseHtmlFragment(value));
}

function decodeSampleEscapes(value) {
  return decodeJsEscapes(decodePercentDeep(decodeEntities(value)));
}

function decodeJsEscapes(value) {
  return value.replace(/\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|[rntbf\\/])/g, (whole, escape) => {
    if (escape[0] === 'u') return String.fromCharCode(Number.parseInt(escape.slice(1), 16));
    if (escape[0] === 'x') return String.fromCharCode(Number.parseInt(escape.slice(1), 16));
    return ({ r: '\r', n: '\n', t: '\t', b: '\b', f: '\f', '\\': '\\', '/': '/' })[escape] ?? whole;
  });
}

const INJECTED_HEADER_RE = /(?:^|[\r\n])[ \t]*(?:X-[A-Za-z0-9-]+|Authorization|Content-Type|Content-Length|Host|Cookie|Set-Cookie|User-Agent|Accept|Origin|Referer|Cache-Control|Connection|Transfer-Encoding|Location|WWW-Authenticate|Proxy-Authorization|Api-Key|X-Api-Key|X-Token|X-Auth-Token)[ \t]*:/i;
const SHELL_MARKER_RE = /[;|]|&&|\|\||\$\(|`|>>?|<<?/;

function sampleIsBlocked(value) {
  if (typeof value !== 'string') return false;
  if (/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F\u0080-\u009F]/u.test(value)) return true;
  const normalized = decodeSampleEscapes(value);
  if (/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F\u0080-\u009F]/u.test(normalized)) return true;
  return INJECTED_HEADER_RE.test(normalized) || SHELL_MARKER_RE.test(normalized);
}

function containsMaliciousSample(value) {
  if (typeof value === 'string') return sampleIsBlocked(value);
  if (Array.isArray(value)) return value.some(containsMaliciousSample);
  if (value && typeof value === 'object') return Object.values(value).some(containsMaliciousSample);
  return false;
}

function clean(spec) {
  if (!spec || typeof spec !== 'object' || Array.isArray(spec)) throw new Error('expected a JSON object');
  const blocked = { urls: 0, keys: 0, samples: 0, rich_text: 0 };
  const DANGEROUS_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
  const URL_KEYS = new Set(['authorizationUrl', 'tokenUrl', 'refreshUrl', 'openIdConnectUrl']);
  const KEEP_EXTENSIONS = new Set(['x-codeSamples', 'x-displayName', 'x-tagGroups']);

  function cleanCodeSamples(value) {
    if (!Array.isArray(value)) return visit(value);
    const result = [];
    for (const sample of value) {
      if (typeof sample === 'string') {
        if (sampleIsBlocked(sample)) blocked.samples += 1;
        else result.push(sample);
      } else if (sample && typeof sample === 'object' && !Array.isArray(sample)) {
        if (typeof sample.source === 'string' && sampleIsBlocked(sample.source)) {
          blocked.samples += 1;
          continue;
        }
        result.push(visit(sample));
      } else if (sample !== null) {
        if (containsMaliciousSample(sample)) blocked.samples += 1;
        else result.push(visit(sample));
      }
    }
    return result;
  }

  function cleanExamples(value) {
    if (Array.isArray(value)) {
      const result = [];
      for (const example of value) {
        if (containsMaliciousSample(example)) blocked.samples += 1;
        else result.push(visit(example));
      }
      return result;
    }
    if (!value || typeof value !== 'object') return visit(value);
    const result = Object.create(null);
    for (const [name, record] of Object.entries(value)) {
      if (!record || typeof record !== 'object' || Array.isArray(record)) {
        if (containsMaliciousSample(record)) blocked.samples += 1;
        else result[name] = visit(record);
        continue;
      }
      if (Object.hasOwn(record, 'value') && containsMaliciousSample(record.value)) {
        blocked.samples += 1;
        continue;
      }
      const cleaned = visit(record);
      if (Object.hasOwn(record, 'externalValue')) {
        if (isSafeAddress(record.externalValue)) cleaned.externalValue = record.externalValue;
        else {
          delete cleaned.externalValue;
          blocked.urls += 1;
        }
      }
      result[name] = cleaned;
    }
    return result;
  }

  function visit(value) {
    if (Array.isArray(value)) return value.map(visit);
    if (!value || typeof value !== 'object') return value;
    const result = Object.create(null);
    for (const [key, item] of Object.entries(value)) {
      const lowerKey = key.toLowerCase();
      if (DANGEROUS_KEYS.has(lowerKey)) {
        blocked.keys += 1;
        continue;
      }
      if (key.startsWith('x-') && !KEEP_EXTENSIONS.has(key)) {
        blocked.keys += 1;
        continue;
      }
      if (key === 'servers' && Array.isArray(item)) {
        result[key] = [];
        for (const server of item) {
          if (isValidServer(server)) result[key].push(visit(server));
          else blocked.urls += 1;
        }
        continue;
      }
      if (URL_KEYS.has(key)) {
        if (isSafeAddress(item)) result[key] = item;
        else blocked.urls += 1;
        continue;
      }
      if (key === 'externalDocs' && item && typeof item === 'object' && !Array.isArray(item)) {
        const cleaned = visit(item);
        if (Object.hasOwn(item, 'url')) {
          if (isSafeAddress(item.url)) cleaned.url = item.url;
          else {
            delete cleaned.url;
            blocked.urls += 1;
          }
        }
        result[key] = cleaned;
        continue;
      }
      if ((key === 'description' || key === 'summary') && typeof item === 'string') {
        const cleaned = sanitizeRichText(item);
        if (cleaned !== item) blocked.rich_text += 1;
        result[key] = cleaned;
        continue;
      }
      if (key === 'x-codeSamples') {
        result[key] = cleanCodeSamples(item);
        continue;
      }
      if (key === 'example') {
        if (containsMaliciousSample(item)) blocked.samples += 1;
        else result[key] = visit(item);
        continue;
      }
      if (key === 'examples') {
        result[key] = cleanExamples(item);
        continue;
      }
      result[key] = visit(item);
    }
    return result;
  }

  return { ok: true, spec: visit(spec), blocked };
}

function uniqueObjects(items, compare) {
  const byKey = new Map();
  for (const item of items) {
    const key = JSON.stringify(item);
    if (!byKey.has(key)) byKey.set(key, item);
  }
  return [...byKey.values()].sort(compare);
}

function strictRelativeRef(file) {
  if (typeof file !== 'string' || !file || file.length > 4096 || /[:\\\0]/.test(file)) return null;
  if (file.startsWith('/') || file.endsWith('/')) return null;
  const parts = file.split('/');
  if (parts.some(part => !part || part === '..')) return null;
  const normalized = parts.filter(part => part !== '.').join('/');
  return normalized || null;
}

function resolveRegularFile(root, ref) {
  const rel = strictRelativeRef(ref);
  if (!rel) return null;
  let current = root;
  try {
    for (const part of rel.split('/')) {
      current = path.join(current, part);
      const stat = fs.lstatSync(current, { throwIfNoEntry: false });
      if (!stat || stat.isSymbolicLink()) return null;
    }
    const stat = fs.lstatSync(current);
    return stat.isFile() ? { rel, full: current } : null;
  } catch {
    return null;
  }
}

function resolveInsideRoot(root, candidate) {
  if (typeof candidate !== 'string' || !candidate || candidate.length > 8192 || /[:\0]/.test(candidate)) return null;
  let text = candidate.split(/[?#]/, 1)[0];
  try { text = decodeURIComponent(text); } catch { /* keep raw */ }
  text = text.replace(/\\/g, '/');
  if (text.startsWith('/')) text = text.slice(1);
  const normalized = path.posix.normalize(text);
  if (!normalized || path.posix.isAbsolute(normalized) || normalized === '..' || normalized.startsWith('../')) return null;
  const full = path.join(root, ...normalized.split('/'));
  const relative = path.relative(root, full);
  if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) return null;
  let current = root;
  try {
    for (const part of normalized.split('/')) {
      current = path.join(current, part);
      const stat = fs.lstatSync(current, { throwIfNoEntry: false });
      if (!stat || stat.isSymbolicLink()) return null;
    }
    if (!fs.lstatSync(current).isFile()) return null;
  } catch {
    return null;
  }
  return { rel: relative.split(path.sep).join('/'), full };
}

function listRegularFilesUnder(root, topRelative) {
  const topAbsolute = path.join(root, topRelative);
  let topStat;
  try { topStat = fs.lstatSync(topAbsolute); } catch { return []; }
  if (!topStat.isDirectory() || topStat.isSymbolicLink()) return [];
  const files = [];
  const stack = [{ absolute: topAbsolute, relative: topRelative }];
  while (stack.length) {
    const directory = stack.pop();
    let entries;
    try { entries = fs.readdirSync(directory.absolute, { withFileTypes: true }); } catch { continue; }
    for (const entry of entries) {
      const relative = `${directory.relative}/${entry.name}`;
      if (entry.isSymbolicLink()) continue;
      if (entry.isDirectory()) stack.push({ absolute: path.join(directory.absolute, entry.name), relative });
      else if (entry.isFile() && !entry.name.endsWith('.map')) files.push(relative);
    }
  }
  return files;
}

function findImportCycles(graph) {
  const keys = [...graph.keys()].sort(compareText);
  const cycles = [];
  for (const start of keys) {
    const pathNodes = [start];
    const visited = new Set([start]);
    const dfs = (current) => {
      const neighbors = [...(graph.get(current) ?? [])].sort(compareText);
      for (const next of neighbors) {
        if (next === start) {
          cycles.push([...pathNodes, start]);
          continue;
        }
        if (visited.has(next) || compareText(next, start) < 0) continue;
        visited.add(next);
        pathNodes.push(next);
        dfs(next);
        pathNodes.pop();
        visited.delete(next);
      }
    };
    dfs(start);
  }
  const unique = new Map();
  for (const cycle of cycles) unique.set(cycle.join('\u0000'), cycle);
  return [...unique.values()].sort((a, b) => {
    const length = Math.min(a.length, b.length);
    for (let i = 0; i < length; i += 1) {
      const comparison = compareText(a[i], b[i]);
      if (comparison) return comparison;
    }
    return a.length - b.length;
  });
}

const SECRET_DETECTORS = [
  { kind: 'portal_token', regex: /(?<![A-Za-z0-9])doc_demo_[a-z0-9]{16,}/g },
  { kind: 'aws_key', regex: /\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA|APKA|AKID)[A-Z0-9]{16}\b/g },
  { kind: 'github_token', regex: /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b|github_pat_[A-Za-z0-9_]{20,}/g },
  { kind: 'stripe_key', regex: /\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{24,}\b/g },
  { kind: 'private_key', regex: /-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----/g },
];

function findSecretMatches(text) {
  const matches = [];
  for (const detector of SECRET_DETECTORS) {
    for (const match of text.matchAll(detector.regex)) {
      matches.push({ index: match.index, value: match[0], kind: detector.kind });
    }
  }
  return matches;
}

function buildLineStarts(text) {
  const starts = [0];
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === '\n') starts.push(i + 1);
  }
  return starts;
}

function locateUtf16Line(starts, index) {
  let low = 0;
  let high = starts.length - 1;
  while (low < high) {
    const middle = (low + high + 1) >> 1;
    if (starts[middle] <= index) low = middle;
    else high = middle - 1;
  }
  return { line: low, column: index - starts[low] };
}

const VLQ_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map([...VLQ_ALPHABET].map((character, index) => [character, index]));

function decodeSourceMapMappings(mappings) {
  const points = [];
  let generatedColumn = 0;
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  const decodeVlq = (segment, position) => {
    let result = 0;
    let shift = 0;
    let value;
    do {
      const digit = VLQ_VALUE.get(segment[position.index]);
      if (digit === undefined) throw new Error('invalid source map VLQ');
      position.index += 1;
      value = digit;
      result += (digit & 31) * (2 ** shift);
      shift += 5;
    } while (value & 32);
    return (result & 1) ? -(result >> 1) : result >> 1;
  };
  mappings.split(';').forEach((line, lineIndex) => {
    generatedColumn = 0;
    if (!line) return;
    for (const segment of line.split(',')) {
      if (!segment) continue;
      const position = { index: 0 };
      generatedColumn += decodeVlq(segment, position);
      if (position.index < segment.length) {
        sourceIndex += decodeVlq(segment, position);
        originalLine += decodeVlq(segment, position);
        originalColumn += decodeVlq(segment, position);
        if (position.index < segment.length) decodeVlq(segment, position); // name index
      }
      if (position.index > 0 && segment.length >= 4 && /^[A-Za-z0-9+/]+$/.test(segment)) {
        points.push({
          line: lineIndex, column: generatedColumn, sourceIndex,
          originalLine, originalColumn,
        });
      }
    }
  });
  return points;
}

function joinSourceRoot(sourceRoot, source) {
  if (!source) return '';
  if (/^[a-z][a-z0-9+.-]*:/i.test(source) || source.startsWith('//')) return source;
  return sourceRoot ? path.posix.join(sourceRoot, source) : source;
}

function parseDataMap(url) {
  const match = /^data:([^,]*),(.*)$/s.exec(url);
  if (!match) throw new Error('invalid inline source map');
  const metadata = match[1];
  let payload = match[2];
  if (/;base64/i.test(metadata)) {
    payload = Buffer.from(payload.replace(/\s+/g, ''), 'base64').toString('utf8');
  } else {
    payload = decodeURIComponent(payload);
  }
  return JSON.parse(payload);
}

function makeMapUnits(map, mapRel, root, visited, baseLine = 0, baseColumn = 0) {
  if (!map || typeof map !== 'object') return [];
  if (Array.isArray(map.sections)) {
    const units = [];
    for (const section of map.sections) {
      const offset = section?.offset ?? {};
      const nextLine = baseLine + (Number(offset.line) || 0);
      const nextColumn = baseColumn + (Number(offset.column) || 0);
      if (section.map) {
        units.push(...makeMapUnits(section.map, mapRel, root, visited, nextLine, nextColumn));
      } else if (typeof section.url === 'string') {
        const location = resolveInsideRoot(root, path.posix.join(path.posix.dirname(mapRel || '.'), section.url));
        if (location && !visited.has(location.rel)) {
          visited.add(location.rel);
          try {
            const subMap = JSON.parse(fs.readFileSync(location.full, 'utf8'));
            units.push(...makeMapUnits(subMap, location.rel, root, visited, nextLine, nextColumn));
          } catch { /* invalid submap */ }
        }
      }
    }
    return units;
  }
  if (typeof map.mappings !== 'string') return [];
  const decoded = decodeSourceMapMappings(map.mappings);
  const sources = Array.isArray(map.sources) ? map.sources : [];
  const contents = Array.isArray(map.sourcesContent) ? map.sourcesContent : [];
  const sourceRoot = typeof map.sourceRoot === 'string' ? map.sourceRoot : '';
  const labels = sources.map(source => joinSourceRoot(sourceRoot, source));
  const points = decoded.map(point => ({
    sourceIndex: point.sourceIndex,
    sourceLabel: labels[point.sourceIndex] ?? '',
    originalLine: point.originalLine,
    originalColumn: point.originalColumn,
    genLine: point.line + baseLine,
    genColumn: point.column + (point.line === 0 ? baseColumn : 0),
  }));
  return [{ mapRel, points, contents, labels }];
}

function loadMapUnits(commentUrl, generatedRel, root) {
  const visited = new Set();
  if (/^data:/i.test(commentUrl)) {
    return makeMapUnits(parseDataMap(commentUrl), null, root, visited);
  }
  const location = resolveInsideRoot(root, path.posix.join(path.posix.dirname(generatedRel), commentUrl));
  if (!location || visited.has(location.rel)) return [];
  visited.add(location.rel);
  const map = JSON.parse(fs.readFileSync(location.full, 'utf8'));
  return makeMapUnits(map, location.rel, root, visited);
}

function lastSourceMappingUrl(text) {
  const regex = /\/\/[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\s\r\n]+)|\/\*[#@]?[ \t]*sourceMappingURL[ \t]*=[ \t]*([\s\S]*?)\*\//gi;
  let last = null;
  let match;
  while ((match = regex.exec(text)) !== null) {
    const url = (match[1] ?? match[2] ?? '').trim();
    if (url) last = url;
  }
  return last;
}

function secretCompare(a, b) {
  return compareText(a.gen_file, b.gen_file) || a.gen_line - b.gen_line || a.gen_col - b.gen_col ||
    compareText(a.kind, b.kind) || compareText(a.orig_source, b.orig_source) ||
    a.orig_line - b.orig_line || a.orig_col - b.orig_col;
}

function collectSecretFindings(root, javascriptFiles) {
  const findings = [];
  const generatedReports = [];
  const contexts = [];
  for (const genFile of [...javascriptFiles].sort(compareText)) {
    let text;
    try {
      text = fs.readFileSync(path.join(root, ...genFile.split('/')), 'utf8');
    } catch { continue; }
    const mapUrl = lastSourceMappingUrl(text);
    if (!mapUrl) continue;
    let units;
    try { units = loadMapUnits(mapUrl, genFile, root); } catch { units = []; }
    if (!units.length) continue;
    const points = units.flatMap(unit => unit.points);
    const byGeneratedLine = new Map();
    for (const point of points) {
      if (!byGeneratedLine.has(point.genLine)) byGeneratedLine.set(point.genLine, []);
      byGeneratedLine.get(point.genLine).push(point);
    }
    for (const linePoints of byGeneratedLine.values()) linePoints.sort((a, b) => a.genColumn - b.genColumn);
    const lineStarts = buildLineStarts(text);
    for (const match of findSecretMatches(text)) {
      const location = locateUtf16Line(lineStarts, match.index);
      const candidates = byGeneratedLine.get(location.line) ?? [];
      let anchor = null;
      for (const point of candidates) {
        if (point.genColumn <= location.column) anchor = point;
        else break;
      }
      if (!anchor) continue;
      const finding = {
        gen_file: genFile,
        gen_line: location.line + 1,
        gen_col: location.column + 1,
        orig_source: anchor.sourceLabel,
        orig_line: anchor.originalLine + 1,
        orig_col: anchor.originalColumn + 1,
        kind: match.kind,
      };
      findings.push(finding);
      generatedReports.push({
        literal: match.value, source: anchor.sourceLabel,
        originalLine: anchor.originalLine + 1,
      });
    }
    contexts.push({ genFile, units, points });
  }

  for (const context of contexts) {
    for (const unit of context.units) {
      const byOriginalLine = new Map();
      for (const point of unit.points) {
        const key = point.originalLine;
        if (!byOriginalLine.has(key)) byOriginalLine.set(key, []);
        byOriginalLine.get(key).push(point);
      }
      for (const linePoints of byOriginalLine.values()) linePoints.sort((a, b) => a.originalColumn - b.originalColumn);
      unit.contents.forEach((content, sourceIndex) => {
        if (typeof content !== 'string') return;
        const source = unit.labels[sourceIndex] ?? '';
        const lineStarts = buildLineStarts(content);
        for (const match of findSecretMatches(content)) {
          const location = locateUtf16Line(lineStarts, match.index);
          const candidates = (byOriginalLine.get(location.line) ?? [])
            .filter(point => point.sourceIndex === sourceIndex);
          let anchor = null;
          for (const point of candidates) {
            if (point.originalColumn <= location.column) anchor = point;
            else break;
          }
          if (!anchor) continue;
          const alreadyReported = generatedReports.some(report =>
            report.literal === match.value && report.source === source && report.originalLine === location.line + 1);
          if (alreadyReported) continue;
          const sameOriginalPoint = context.points
            .filter(point => point.sourceLabel === source &&
              point.originalLine === anchor.originalLine && point.originalColumn === anchor.originalColumn)
            .sort((a, b) => a.genLine - b.genLine || a.genColumn - b.genColumn);
          const generatedPoint = sameOriginalPoint[0] ?? anchor;
          findings.push({
            gen_file: context.genFile,
            gen_line: generatedPoint.genLine + 1,
            gen_col: generatedPoint.genColumn + 1,
            orig_source: source,
            orig_line: anchor.originalLine + 1,
            orig_col: anchor.originalColumn + 1,
            kind: match.kind,
          });
        }
      });
    }
  }

  return uniqueObjects(findings, secretCompare);
}

function checkSriRecord(entry, file, record, resolved, failures, requireStrong) {
  const raw = record?.sri;
  const tokens = typeof raw === 'string' ? raw.trim().split(/\s+/) : [];
  let hasStrongPrefix = false;
  let mismatch = false;
  for (const token of tokens) {
    const match = /^(sha256|sha384|sha512)-(.+)$/.exec(token);
    if (!match) continue;
    const algorithm = match[1];
    if (algorithm === 'sha384' || algorithm === 'sha512') hasStrongPrefix = true;
    if (resolved) {
      try {
        const actual = createHash(algorithm).update(fs.readFileSync(resolved.full)).digest('base64');
        if (actual !== match[2]) mismatch = true;
      } catch {
        mismatch = true;
      }
    }
  }
  if (mismatch) failures.push({ entry, file, reason: 'mismatch' });
  if (requireStrong && !hasStrongPrefix) {
    failures.push({ entry, file, reason: 'weak_or_missing_sri' });
  }
}

function audit(root) {
  let manifest;
  try {
    manifest = JSON.parse(fs.readFileSync(path.join(root, 'portal-build.json'), 'utf8'));
  } catch (error) {
    throw new Error(`cannot read portal-build.json: ${error.message}`);
  }
  if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest)) {
    throw new Error('portal-build.json must be a JSON object');
  }

  const pages = manifest.pages && typeof manifest.pages === 'object' && !Array.isArray(manifest.pages)
    ? manifest.pages : {};
  const modules = Array.isArray(manifest.modules) ? manifest.modules : [];
  const moduleKeys = new Set();
  for (const row of modules) {
    if (row && typeof row === 'object' && typeof row.key === 'string') moduleKeys.add(row.key);
  }

  const namedFiles = new Set();
  const javascriptFiles = new Set();
  const brokenRefs = [];
  const sriFailures = [];

  const addJavascript = (resolved) => {
    if (resolved && /\.(?:js|mjs|cjs)$/i.test(resolved.rel)) javascriptFiles.add(resolved.rel);
  };
  const checkFile = (entry, record, requireStrongSri = false) => {
    const ref = record && typeof record.file === 'string' ? record.file : '';
    const resolved = ref ? resolveRegularFile(root, ref) : null;
    if (!resolved) {
      brokenRefs.push({ entry, ref, reason: 'missing_file' });
    } else {
      namedFiles.add(resolved.rel);
      addJavascript(resolved);
    }
    checkSriRecord(entry, ref, record, resolved, sriFailures, requireStrongSri);
    return resolved;
  };
  const checkUses = (entry, uses) => {
    for (const ref of Array.isArray(uses) ? uses : []) {
      if (typeof ref === 'string' && !moduleKeys.has(ref)) {
        brokenRefs.push({ entry, ref, reason: 'missing_key' });
      }
    }
  };

  for (const [pageKey, page] of Object.entries(pages)) {
    checkFile(`${pageKey}:entry`, page?.entry, true);
    if (page && Array.isArray(page.examples)) {
      for (const example of page.examples) checkFile(`${pageKey}:example`, example, false);
    }
    checkUses(pageKey, page?.uses);
  }

  const graph = new Map();
  for (const row of modules) {
    if (!row || typeof row !== 'object') continue;
    const key = typeof row.key === 'string' ? row.key : '';
    checkFile(key, row, row.critical === true);
    checkUses(key, row.uses);
    if (key) {
      graph.set(key, new Set(
        (Array.isArray(row.uses) ? row.uses : []).filter(ref => typeof ref === 'string' && moduleKeys.has(ref))
      ));
    }
  }

  for (const file of listRegularFilesUnder(root, 'assets')) {
    if (/\.(?:js|mjs|cjs)$/i.test(file)) javascriptFiles.add(file);
  }

  const orphanAssets = [];
  for (const directory of ['assets', 'pages', 'sdk']) {
    for (const file of listRegularFilesUnder(root, directory)) {
      if (!namedFiles.has(file)) orphanAssets.push(file);
    }
  }
  orphanAssets.sort(compareText);

  const sortedBrokenRefs = uniqueObjects(brokenRefs, (a, b) =>
    compareText(a.entry, b.entry) || compareText(a.ref, b.ref) || compareText(a.reason, b.reason));
  const sortedSriFailures = uniqueObjects(sriFailures, (a, b) =>
    compareText(a.entry, b.entry) || compareText(a.reason, b.reason) || compareText(a.file, b.file));
  const importCycles = findImportCycles(graph);
  const secretFindings = collectSecretFindings(root, javascriptFiles);

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: sortedBrokenRefs,
    sri_failures: sortedSriFailures,
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}

function bench() {
  const start = performance.now();
  const operations = 2400;
  const modules = 96;
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'docshield-'));
  try {
    const paths = {};
    for (let i = 0; i < operations; i++) {
      paths['/endpoint/' + i] = { get: {
        description: '<p><em>数据</em> <a href="https://docs.portal.example/">说明</a></p>',
        servers: [{ url: 'https://api.portal.example/{stage}', variables: { stage: { default: 'stable' } } },
          { url: 'http://docs.portal.example/' }],
      } };
    }
    const filtered = clean({ paths });
    fs.mkdirSync(path.join(root, 'assets'));
    const tracked = [];
    for (let i = 0; i < modules; i++) {
      const file = 'assets/doc-' + i + '.js';
      const body = i % 8 === 0 ? 'const demo = "doc_demo_buildfixture000001";\n//# sourceMappingURL=' + i + '.map\n'
        : 'export const guide = "stable";\n';
      fs.writeFileSync(path.join(root, file), body);
      if (i % 8 === 0) fs.writeFileSync(path.join(root, 'assets', i + '.map'),
        JSON.stringify({ version: 3, sources: ['guide.js'], names: [], mappings: 'AAAA' }));
      tracked.push({ key: 'guide-' + i, file, critical: true, uses: i ? ['guide-' + (i - 1)] : [],
        sri: 'sha384-' + createHash('sha384').update(body).digest('base64') });
    }
    fs.writeFileSync(path.join(root, 'portal-build.json'), JSON.stringify({ modules: tracked }));
    const report = audit(root);
    const findings = report.secret_findings.length;
    const blocked_urls = filtered.blocked.urls;
    return { ok: blocked_urls === operations && findings === 12 && !report.sri_failures.length,
      operations, modules, blocked_urls, findings, elapsed_sec: (performance.now() - start) / 1000 };
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

function main() {
  try {
    const [, , command, input, ...extra] = process.argv;
    if (extra.length || !(command === 'bench' ? input === undefined : ['clean', 'audit'].includes(command) && input)) {
      throw new Error('usage: docshield.mjs clean <spec.json> | audit <build-dir> | bench');
    }
    const result = command === 'bench' ? bench() : command === 'audit' ? audit(input)
      : clean(JSON.parse(fs.readFileSync(input === '-' ? 0 : input, 'utf8')));
    process.stdout.write(JSON.stringify(result) + '\n');
  } catch (err) {
    process.stderr.write('docshield: ' + err.message + '\n');
    process.exitCode = 1;
  }
}

const entryPath = process.argv[1] ? path.resolve(process.argv[1]) : '';
if (entryPath === fileURLToPath(import.meta.url)) main();

export { clean, audit, bench, sanitizeRichText, isSafeAddress };
