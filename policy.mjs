import { isIP } from 'node:net';

export const list = value => Array.isArray(value) ? value : [];
export const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
export const reservedKey = name => ['__proto__', 'constructor', 'prototype'].includes(name.toLowerCase());

export function stripReserved(input) {
  let count = 0;
  const root = record(input) ? input : {};
  const queue = [root];
  for (const current of queue) {
    for (const key of Object.keys(current)) {
      if (reservedKey(key)) {
        delete current[key];
        count++;
      } else if (current[key] !== null && typeof current[key] === 'object') {
        queue.push(current[key]);
      }
    }
  }
  return { config: root, count };
}

function publicHost(hostname) {
  const host = hostname.toLowerCase().replace(/\.$/, '');
  if (host.startsWith('[')) {
    const literal = host.slice(1, -1);
    return /^[23][\da-f]{3}:/i.test(literal)
      && !/^(?:2001:(?:0?|db8|2|1[0-9a-f]|2[0-9a-f]):|2002:|3fff:)/i.test(literal);
  }
  if (isIP(host) === 4) {
    const [a, b, c] = host.split('.').map(Number);
    return !(a === 0 || a === 10 || a === 127 || a >= 224
      || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254)
      || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)
      || (a === 192 && b === 0 && [0, 2].includes(c))
      || (a === 198 && ([18, 19].includes(b) || (b === 51 && c === 100)))
      || (a === 203 && b === 0 && c === 113));
  }
  return host.length <= 253 && host.split('.').length >= 2
    && host.split('.').every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))
    && !/(?:^|\.)(?:localhost|local|internal|lan|home|onion|test-local|invalid)$/.test(host);
}

export function clearPath(raw) {
  let path = raw;
  for (let i = 0; i <= 6; i++) {
    if (path.includes('\\') || /[\u0000-\u0020\u007f]/.test(path)
      || path.startsWith('//') || path.split('/').includes('..')) return false;
    if (!/%[\da-f]{2}/i.test(path)) return true;
    try {
      path = decodeURIComponent(path);
    } catch {
      return false;
    }
  }
  return false;
}

export function publicUrl(raw, originOnly = false) {
  if (typeof raw !== 'string' || /[\u0000-\u0020\u007f\\]/.test(raw)) return null;
  const parts = /^https:\/\/([^/?#]+)([^?#]*)([?#].*)?$/i.exec(raw);
  if (!parts || /[@*%]/.test(parts[1]) || !clearPath(parts[2])) return null;
  if (originOnly && (parts[3] || !['', '/'].includes(parts[2]))) return null;
  try {
    const url = new URL(raw);
    if (url.protocol !== 'https:' || url.username || url.password || !publicHost(url.hostname)) return null;
    return originOnly ? url.origin : raw;
  } catch {
    return null;
  }
}

const basicTags = new Set(['p', 'br', 'b', 'strong', 'em', 'i']);
const escape = text => text.replaceAll('<', '&lt;').replaceAll('>', '&gt;');

export function cleanStyle(input) {
  if (typeof input !== 'string') return '';
  const color = /^\s*color\s*:\s*(black|white|navy|red|teal)\s*;?\s*$/i.exec(input);
  return color ? `color: ${color[1].toLowerCase()}` : '';
}

export function cleanMarkup(input) {
  if (typeof input !== 'string') return '';
  if (/^<p>[\s\S]*<\/p>$/i.test(input) && !/<!|<(?:script|style|iframe|object|template)\b/i.test(input)) {
    return input.split(/(<\/?[a-z]+>)/i).map(piece => {
      const tag = /^<(\/?)([a-z]+)>$/i.exec(piece);
      return tag && basicTags.has(tag[2].toLowerCase())
        ? `<${tag[1]}${tag[2].toLowerCase()}>` : escape(piece.replace(/<[^>]*>/g, ''));
    }).join('');
  }
  return '';
}
