const CTRL = /[\u0000-\u001f\u007f]/;
const ZW = /[​‌‍⁠﻿]/;

function badChars(s) {
  return CTRL.test(s) || ZW.test(s);
}

function buildIPv4(vals) {
  if (vals.length === 1) return vals[0] >>> 0;
  if (vals.length === 2) return ((vals[0] << 24) | vals[1]) >>> 0;
  if (vals.length === 3) return ((vals[0] << 24) | (vals[1] << 16) | vals[2]) >>> 0;
  return ((vals[0] << 24) | (vals[1] << 16) | (vals[2] << 8) | vals[3]) >>> 0;
}

function parseIPv4(host) {
  if (typeof host !== 'string' || !host) return null;
  const parts = host.split('.');
  if (parts.length < 1 || parts.length > 4) return null;
  const vals = [];
  let canonical = parts.length === 4;
  for (const p of parts) {
    if (!p) return null;
    let v;
    if (/^0x[0-9a-f]+$/i.test(p)) {
      v = parseInt(p.slice(2), 16);
      canonical = false;
    } else if (/^0[0-7]+$/.test(p)) {
      v = parseInt(p, 8);
      canonical = false;
    } else if (/^[0-9]+$/.test(p)) {
      v = parseInt(p, 10);
      if (p.length > 1 && p[0] === '0') canonical = false;
    } else {
      return null;
    }
    if (!Number.isFinite(v) || v < 0) return null;
    vals.push(v);
  }
  const lastBits = 32 - 8 * (parts.length - 1);
  for (let i = 0; i < vals.length; i++) {
    const bits = i === vals.length - 1 ? lastBits : 8;
    if (vals[i] >= 2 ** bits) return null;
  }
  return { value: buildIPv4(vals), canonical };
}

export function ipv4IsBad(value) {
  const a = (value >>> 24) & 0xff;
  const b = (value >>> 16) & 0xff;
  const c = (value >>> 8) & 0xff;
  if (value === 0 || a === 0) return true;
  if (a === 10) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  if (a === 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 0 && c === 0) return true;
  if (a === 192 && b === 0 && c === 2) return true;
  if (a === 192 && b === 88 && c === 99) return true;
  if (a === 192 && b === 168) return true;
  if (a === 198 && b >= 18 && b <= 19) return true;
  if (a === 198 && b === 51 && c === 100) return true;
  if (a === 203 && b === 0 && c === 113) return true;
  if (a >= 224) return true;
  return false;
}

function toWords(part) {
  if (!part) return [];
  const out = [];
  const groups = part.split(':');
  for (let i = 0; i < groups.length; i++) {
    const g = groups[i];
    if (!g) return null;
    if (g.includes('.')) {
      if (i !== groups.length - 1) return null;
      const v4 = parseIPv4(g);
      if (!v4) return null;
      out.push((v4.value >>> 16) & 0xffff, v4.value & 0xffff);
    } else {
      if (!/^[0-9a-f]{1,4}$/.test(g)) return null;
      out.push(parseInt(g, 16));
    }
  }
  return out;
}

export function parseIPv6(host) {
  let h = host;
  if (h.startsWith('[') && h.endsWith(']')) h = h.slice(1, -1);
  h = h.toLowerCase();
  if (!h.includes(':') || /[^0-9a-f:.]/.test(h)) return null;
  let head = h;
  let tail = null;
  if (h.includes('::')) {
    if (h.indexOf('::') !== h.lastIndexOf('::')) return null;
    const idx = h.indexOf('::');
    head = h.slice(0, idx);
    tail = h.slice(idx + 2);
  }
  const hw = toWords(head);
  if (!hw) return null;
  if (tail === null) return hw.length === 8 ? hw : null;
  const tw = toWords(tail);
  if (!tw) return null;
  const missing = 8 - hw.length - tw.length;
  if (missing < 1) return null;
  return hw.concat(new Array(missing).fill(0), tw);
}

function embeddedV4(words, offset) {
  return ((words[offset] << 16) | words[offset + 1]) >>> 0;
}

export function ipv6IsBad(words) {
  if (!words) return true;
  const w = words;
  if (w.every((x) => x === 0)) return true;
  if (w.slice(0, 7).every((x) => x === 0) && w[7] === 1) return true;
  const first = w[0];
  if ((first & 0xfe00) === 0xfc00) return true;
  if ((first & 0xffc0) === 0xfe80) return true;
  if ((first & 0xffc0) === 0xfec0) return true;
  if ((first & 0xff00) === 0xff00) return true;
  if (w[0] === 0x0064 && w[1] === 0xff9b && w[2] === 0 && w[3] === 0 && w[4] === 0 && w[5] === 0) {
    if (ipv4IsBad(embeddedV4(w, 6))) return true;
  }
  if (w[0] === 0x0064 && w[1] === 0xff9b && w[2] === 0x0001) return true;
  if (w[0] === 0x2002) return true;
  if (w[0] === 0x2001 && w[1] === 0x0000) return true;
  if (w[0] === 0x2001 && w[1] === 0x0db8) return true;
  if (w[0] === 0 && w[1] === 0 && w[2] === 0 && w[3] === 0 && w[4] === 0 && w[5] === 0xffff) {
    return ipv4IsBad(embeddedV4(w, 6));
  }
  if (w[0] === 0 && w[1] === 0 && w[2] === 0 && w[3] === 0 && w[4] === 0 && w[5] === 0) {
    if (w[6] !== 0 || w[7] !== 0) return ipv4IsBad(embeddedV4(w, 6));
  }
  return false;
}

function safeDomain(host) {
  if (!host || /[^a-z0-9._-]/.test(host)) return false;
  if (host === 'localhost') return false;
  if (host.endsWith('.local') || host.endsWith('.internal') ||
      host.endsWith('.localhost') || host.endsWith('.home.arpa')) return false;
  return true;
}

function hostIsSafe(host) {
  if (!host) return false;
  if (host.startsWith('[') || host.includes(':')) {
    const words = parseIPv6(host);
    return !!words && !ipv6IsBad(words);
  }
  const v4 = parseIPv4(host);
  if (v4) return v4.canonical && !ipv4IsBad(v4.value);
  if (/^[0-9.]+$/.test(host)) return false;
  return safeDomain(host);
}

function decodeOnce(s) {
  try {
    return decodeURIComponent(s);
  } catch {
    return s;
  }
}

function fullyDecode(s, rounds) {
  let cur = s;
  for (let i = 0; i < rounds; i++) {
    const next = decodeOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function hasDotSegments(s) {
  const parts = s.split(/[/\\]/);
  for (const p of parts) {
    if (p === '.' || p === '..') return true;
  }
  return false;
}

function authorityOf(u) {
  const m = /^https:\/\/([\s\S]*)$/i.exec(u);
  if (!m) return null;
  const rest = m[1];
  const end = rest.search(/[/?#]/);
  return {
    authority: end < 0 ? rest : rest.slice(0, end),
    after: end < 0 ? '' : rest.slice(end),
  };
}

export function isSafePublicHttps(u) {
  if (typeof u !== 'string' || !u) return false;
  if (badChars(u) || /\s/.test(u)) return false;
  const parsed = authorityOf(u);
  if (!parsed || !parsed.authority) return false;
  const authority = parsed.authority;
  if (authority.includes('@')) return false;
  let host;
  if (authority.startsWith('[')) {
    const close = authority.indexOf(']');
    if (close < 0) return false;
    host = authority.slice(0, close + 1);
    const after = authority.slice(close + 1);
    if (after && !/^:\d+$/.test(after)) return false;
  } else {
    const colon = authority.indexOf(':');
    if (colon >= 0) {
      host = authority.slice(0, colon);
      const port = authority.slice(colon + 1);
      if (!/^\d+$/.test(port) || authority.indexOf(':', colon + 1) >= 0) return false;
    } else {
      host = authority;
    }
  }
  if (!hostIsSafe(host.toLowerCase())) return false;
  const after = parsed.after;
  let path = '';
  if (after.startsWith('/')) {
    const q = after.search(/[?#]/);
    path = q < 0 ? after : after.slice(0, q);
  }
  if (badChars(path) || path.includes('\\')) return false;
  const decoded = fullyDecode(path, 20);
  if (badChars(decoded) || decoded.includes('\\') || hasDotSegments(decoded)) return false;
  return true;
}

export function isSafeRelativePath(u) {
  if (typeof u !== 'string' || !u.startsWith('/')) return false;
  if (badChars(u) || /\s/.test(u) || u.includes('\\')) return false;
  if (u.length > 1 && u[1] === '/') return false;
  if (u.includes('//')) return false;
  const decoded = fullyDecode(u, 20);
  if (badChars(decoded) || decoded.includes('\\')) return false;
  if (decoded.includes('//') || hasDotSegments(decoded)) return false;
  return true;
}

export function isSafeUrlLike(u) {
  return isSafePublicHttps(u) || isSafeRelativePath(u);
}

export function isSafeAnchor(u) {
  return typeof u === 'string' && /^#[\w.-]+$/.test(u);
}
