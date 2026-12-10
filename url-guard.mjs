const CONTROL_RE = /[\x00-\x1F\x7F]/;
const URL_BASE = 'https://wxguard.invalid/';

export const cmpText = (a, b) => a < b ? -1 : a > b ? 1 : 0;
export function cmpArray(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const c = cmpText(String(a[i]), String(b[i]));
    if (c) return c;
  }
  return a.length - b.length;
}

export function deepPercentDecode(input, depth = 10) {
  let out = String(input);
  for (let i = 0; i < depth; i++) {
    if (!/%[0-9a-fA-F]{2}/.test(out)) break;
    let next;
    try { next = decodeURIComponent(out); } catch { break; }
    if (next === out) break;
    out = next;
  }
  return out;
}

export function parseLooseIpv4(raw) {
  const s = String(raw || '').trim();
  if (!s || s.includes(':')) return null;
  const parts = s.split('.');
  if (parts.length < 1 || parts.length > 4) return null;
  const octet = label => {
    if (/^0[xX][0-9a-fA-F]+$/.test(label)) return Number.parseInt(label.slice(2), 16);
    if (/^0[0-7]+$/.test(label)) return Number.parseInt(label, 8);
    if (/^[0-9]+$/.test(label)) return Number.parseInt(label, 10);
    return null;
  };
  const nums = parts.map(octet);
  if (nums.some(n => n === null || !Number.isFinite(n))) return null;
  let value;
  if (parts.length === 4) {
    if (nums.some(n => n > 255)) return null;
    value = (((nums[0] << 24) >>> 0) + (nums[1] << 16) + (nums[2] << 8) + nums[3]) >>> 0;
  } else if (parts.length === 3) {
    if (nums[0] > 255 || nums[1] > 255 || nums[2] > 65535) return null;
    value = (((nums[0] << 24) >>> 0) + (nums[1] << 16) + nums[2]) >>> 0;
  } else if (parts.length === 2) {
    if (nums[0] > 255 || nums[1] > 16777215) return null;
    value = (((nums[0] << 24) >>> 0) + nums[1]) >>> 0;
  } else {
    if (nums[0] > 4294967295) return null;
    value = nums[0] >>> 0;
  }
  return value;
}

export function classifyIpv4(n) {
  const a = (n >>> 24) & 255, b = (n >>> 16) & 255, c = (n >>> 8) & 255;
  if (a === 0 || a === 10 || a === 127) return 'private';
  if (a === 100 && (b & 0xc0) === 64) return 'private';
  if (a === 169 && b === 254) return 'private';
  if (a === 172 && b >= 16 && b <= 31) return 'private';
  if (a === 192 && ((b === 0 && c === 0) || b === 168 || (b === 0 && c === 2))) return 'private';
  if (a === 192 && b === 88 && c === 99) return 'private';
  if (a === 198 && (b === 18 || b === 19)) return 'private';
  if (a === 198 && b === 51 && c === 100) return 'private';
  if (a === 203 && b === 0 && c === 113) return 'private';
  if (a >= 224) return 'private';
  return 'public';
}

export function parseIpv6(raw) {
  let s = String(raw || '').trim();
  if (s.startsWith('[')) s = s.slice(1, s.indexOf(']') >= 0 ? s.indexOf(']') : s.length);
  const zone = s.indexOf('%');
  if (zone >= 0) s = s.slice(0, zone);
  const lastColon = s.lastIndexOf(':');
  if (s.includes('.') && lastColon >= 0) {
    const v4 = parseLooseIpv4(s.slice(lastColon + 1));
    if (v4 === null) return null;
    s = s.slice(0, lastColon + 1) + ((v4 >>> 16) & 65535).toString(16).padStart(4, '0') + ':' + (v4 & 65535).toString(16).padStart(4, '0');
  }
  let groups;
  if (s.includes('::')) {
    const [left, right] = s.split('::');
    const l = left ? left.split(':') : [];
    const r = right ? right.split(':') : [];
    const missing = 8 - l.length - r.length;
    if (missing < 0) return null;
    groups = [...l, ...Array(missing).fill('0'), ...r];
  } else groups = s.split(':');
  if (groups.length !== 8) return null;
  const out = [];
  for (const g of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
    out.push(Number.parseInt(g, 16));
  }
  return out;
}

export function classifyIpv6(g) {
  if (g.every(x => x === 0)) return 'private';
  if (g.slice(0, 7).every(x => x === 0) && g[7] === 1) return 'private';
  if ((g[0] & 0xffc0) === 0xfe80) return 'private';
  if ((g[0] & 0xfe00) === 0xfc00) return 'private';
  if ((g[0] & 0xff00) === 0xff00) return 'private';
  if ((g[0] & 0xffc0) === 0xfec0) return 'private';
  if (g[0] === 0x2001 && g[1] === 0x0db8) return 'private';
  if (g[0] === 0x0100 && g.slice(1).every(x => x === 0)) return 'private';
  if (g.slice(0, 5).every(x => x === 0) && (g[5] === 0xffff || g[5] === 0)) {
    return classifyIpv4(((g[6] << 16) | g[7]) >>> 0);
  }
  if (g[0] === 0x2002) return classifyIpv4(((g[1] << 16) | g[2]) >>> 0);
  return 'public';
}

export function classifyHost(host) {
  const h0 = String(host || '').trim().toLowerCase();
  if (!h0) return 'invalid';
  if (h0.startsWith('[') || h0.includes(':')) {
    const g = parseIpv6(h0);
    return g ? classifyIpv6(g) : 'invalid';
  }
  const v4 = parseLooseIpv4(h0);
  if (v4 !== null) return classifyIpv4(v4);
  const h = h0.replace(/\.$/, '');
  if (h === 'localhost' || h === 'ip6-localhost' || h === 'ip6-loopback') return 'private';
  const suffixes = ['localhost', 'localdomain', 'local', 'lan', 'internal', 'intranet', 'private', 'corp', 'corporate', 'home', 'home.arpa', 'test', 'example', 'invalid'];
  for (const suffix of suffixes) {
    if (h === suffix || h.endsWith('.' + suffix)) return 'private';
  }
  if (!h.includes('.')) return 'private';
  if (!/^[\p{L}\p{N}_.-]+$/u.test(h) || h.includes('..') || h.startsWith('-') || h.endsWith('-')) return 'invalid';
  return 'public';
}

function rawHostOf(url) {
  const schemeAt = url.indexOf(':');
  if (schemeAt < 0) return null;
  const authority = url.slice(schemeAt + 1).split(/[/?#]/)[0];
  const hostPart = authority.split('@').pop() || '';
  if (hostPart.startsWith('[')) return hostPart.slice(1, hostPart.indexOf(']') >= 0 ? hostPart.indexOf(']') : hostPart.length);
  return hostPart.split(':')[0];
}

function pathSegmentsSafe(pathText) {
  if (CONTROL_RE.test(pathText) || CONTROL_RE.test(deepPercentDecode(pathText))) return false;
  return deepPercentDecode(pathText).split(/[\\/]/).every(seg => seg !== '..');
}

function absoluteEndpointSafe(value) {
  let u;
  try { u = new URL(value); } catch { return false; }
  if (u.protocol.toLowerCase() !== 'https:') return false;
  const authority = value.slice(value.indexOf(':') + 1).split(/[/?#]/)[0];
  if (authority.includes('@')) return false;
  if (classifyHost(u.hostname) !== 'public') return false;
  const rawHost = rawHostOf(value);
  if (rawHost && classifyHost(rawHost) !== 'public') return false;
  return pathSegmentsSafe(u.pathname);
}

function relativeEndpointSafe(value) {
  if (/^\/\//.test(value) || /[\\]/.test(value)) return false;
  if (/^[a-z][a-z0-9+.-]*:/i.test(deepPercentDecode(value))) return false;
  let u;
  try { u = new URL(value, URL_BASE); } catch { return false; }
  if (u.protocol !== 'https:' || u.host !== 'wxguard.invalid') return false;
  return pathSegmentsSafe(value.split(/[?#]/)[0]);
}

export function isValidEndpoint(value, allowRelative = false) {
  if (typeof value !== 'string' || value.length === 0 || value.length > 8192) return false;
  if (/\s/.test(value) || CONTROL_RE.test(value)) return false;
  if (CONTROL_RE.test(deepPercentDecode(value))) return false;
  if (/^[a-z][a-z0-9+.-]*:/i.test(value)) return absoluteEndpointSafe(value);
  return allowRelative ? relativeEndpointSafe(value) : false;
}

export function isSafePageUrl(value) {
  if (typeof value !== 'string' || !value || value.length > 8192 || CONTROL_RE.test(value)) return false;
  const decoded = deepPercentDecode(value.trim());
  if (/^[a-z][a-z0-9+.-]*:/i.test(decoded)) {
    const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(decoded)[1].toLowerCase();
    if (scheme === 'https' || scheme === 'http') {
      try {
        const u = new URL(decoded);
        return (u.protocol.toLowerCase() === `${scheme}:`) &&
          classifyHost(u.hostname) === 'public' && pathSegmentsSafe(u.pathname);
      } catch { return false; }
    }
    if (scheme === 'mailto' && /^mailto:[^\s<>"]+@[^\s<>"]+$/i.test(decoded)) return true;
    if (scheme === 'tel' && /^tel:[+0-9().\-\s]{1,40}$/i.test(decoded)) return true;
    return false;
  }
  if (decoded.startsWith('//') || decoded.includes('\\')) return false;
  try {
    const u = new URL(decoded, URL_BASE);
    return u.protocol === 'https:' && u.host === 'wxguard.invalid' && pathSegmentsSafe(decoded.split(/[?#]/)[0]);
  } catch { return false; }
}
