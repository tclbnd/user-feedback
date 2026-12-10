// Strict endpoint validation for parkguard.
// Covers: root-relative site paths and safe public HTTPS URLs, with defenses
// against malformed numeric IPs, private/reserved ranges, IPv6 transition
// encapsulation (mapped / NAT64 / 6to4 / Teredo), zone ids and encoded traversal.

const RE_WS = /\s/u;
const RE_CTRL = /[\x00-\x1f\x7f]/;
const RE_CF = /\p{Cf}/u;
const isHex = (c) => (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');

function hasRawControlOrFormat(s) {
  return RE_CTRL.test(s) || RE_CF.test(s);
}

// Every '%' in a path portion must be a well-formed %HH sequence.
function validPercentEncoding(pathPart) {
  for (let i = 0; i < pathPart.length; i += 1) {
    if (pathPart[i] === '%') {
      if (i + 2 >= pathPart.length) return false;
      if (!isHex(pathPart[i + 1]) || !isHex(pathPart[i + 2])) return false;
      i += 2;
    }
  }
  return true;
}

// Repeated decodeURIComponent to fixed point; null when decoding fails or
// does not converge within the round budget.
function deepDecodePath(p) {
  let cur = p;
  for (let r = 0; r < 16; r += 1) {
    let next;
    try {
      next = decodeURIComponent(cur);
    } catch {
      return null;
    }
    if (next === cur) return cur;
    cur = next;
  }
  return null;
}

// Shared traversal / disguise checks on a path portion (without query/hash).
function pathIsSafe(pathPart) {
  if (pathPart.length > 0) {
    if (!validPercentEncoding(pathPart)) return false;
    const dec = deepDecodePath(pathPart);
    if (dec === null) return false;
    if (dec.includes('//') || dec.includes('\\')) return false;
    if (hasRawControlOrFormat(dec)) return false;
    for (const seg of dec.split('/')) {
      if (seg === '.' || seg === '..') return false;
    }
  }
  return true;
}

// Site root-relative path: single leading '/', no protocol-relative '//'.
export function isSafeRootRelative(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (raw[0] !== '/' || raw[1] === '/') return false;
  if (RE_WS.test(raw) || hasRawControlOrFormat(raw) || raw.includes('\\')) return false;
  let cut = raw.length;
  for (let i = 0; i < raw.length; i += 1) {
    const c = raw[i];
    if (c === '?' || c === '#') { cut = i; break; }
  }
  return pathIsSafe(raw.slice(0, cut));
}

function parseIpPart(p) {
  if (/^0[xX][0-9a-fA-F]+$/.test(p)) return parseInt(p.slice(2), 16);
  if (/^0[0-7]+$/.test(p) && p.length > 1) return parseInt(p, 8);
  if (/^[0-9]+$/.test(p)) return parseInt(p, 10);
  return null;
}

// Loose legacy inet_aton-style parse (1..4 dotted parts, octal/hex/decimal).
function looseParseIPv4(host) {
  const parts = host.split('.');
  if (parts.length < 1 || parts.length > 4) return null;
  const vals = parts.map(parseIpPart);
  if (vals.some((v) => v === null || !Number.isInteger(v) || v < 0)) return null;
  if (parts.length === 4) {
    if (vals.some((v) => v > 255)) return null;
    return (((vals[0] << 8 | vals[1]) << 8 | vals[2]) << 8 | vals[3]) >>> 0;
  }
  if (parts.length === 3) {
    if (vals[0] > 255 || vals[1] > 255 || vals[2] > 65535) return null;
    return ((vals[0] << 24) | (vals[1] << 16) | vals[2]) >>> 0;
  }
  if (parts.length === 2) {
    if (vals[0] > 255 || vals[1] > 0xffffff) return null;
    return ((vals[0] << 24) | vals[1]) >>> 0;
  }
  if (vals[0] > 0xffffffff) return null;
  return vals[0] >>> 0;
}

// All contract-enumerated non-public IPv4 ranges.
export function isPublicIPv4Octets(o) {
  const [a, b, c] = o;
  if (a === 0) return false;
  if (a === 10) return false;
  if (a === 100 && b >= 64 && b <= 127) return false;
  if (a === 127) return false;
  if (a === 169 && b === 254) return false;
  if (a === 172 && b >= 16 && b <= 31) return false;
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return false;
  if (a === 192 && b === 168) return false;
  if (a === 198 && (b === 18 || b === 19)) return false;
  if (a === 198 && b === 51 && c === 100) return false;
  if (a === 203 && b === 0 && c === 113) return false;
  if (a >= 224) return false; // 224.0.0.0/4 multicast and 240.0.0.0/4+ reserved
  return true;
}

function octetsFromGroups(hi, lo) {
  return [(hi >> 8) & 255, hi & 255, (lo >> 8) & 255, lo & 255];
}

// Strict IPv6 parser + transition/range classification. `host` is the text
// inside square brackets (no brackets). Returns true only for public,
// supported addresses.
function validateIPv6(host) {
  if (host.includes('%')) return false; // zone identifier rejected
  let s = host;
  const v4 = s.match(/(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})$/);
  if (v4) {
    const oct = v4[1].split('.').map(Number);
    if (oct.some((x) => x > 255)) return false;
    const hi = (oct[0] << 8) | oct[1];
    const lo = (oct[2] << 8) | oct[3];
    s = s.slice(0, v4.index) + hi.toString(16) + ':' + lo.toString(16);
  }
  let groups;
  const dbl = s.indexOf('::');
  if (dbl !== -1) {
    if (s.indexOf('::', dbl + 2) !== -1) return false;
    const left = s.slice(0, dbl).split(':').filter((x) => x !== '');
    const right = s.slice(dbl + 2).split(':').filter((x) => x !== '');
    const missing = 8 - left.length - right.length;
    if (missing < 1) return false;
    groups = [...left, ...new Array(missing).fill('0'), ...right];
  } else {
    groups = s.split(':');
  }
  if (groups.length !== 8) return false;
  const g = [];
  for (const grp of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(grp)) return false;
    g.push(parseInt(grp, 16));
  }
  const [g0, g1, g2, g3, g4, g5, g6, g7] = g;

  if (g.every((x) => x === 0)) return false; // unspecified ::
  if (g0 === 0 && g1 === 0 && g2 === 0 && g3 === 0 && g4 === 0 && g5 === 0 && g6 === 0 && g7 === 1) return false; // ::1

  // IPv4-compatible ::/96 (first six hextets zero).
  if (g0 === 0 && g1 === 0 && g2 === 0 && g3 === 0 && g4 === 0 && g5 === 0) return false;

  // NAT64 local-use prefix 64:ff9b:1::/48 -> always reject.
  if (g0 === 0x0064 && g1 === 0xff9b && g2 === 0x0001) return false;

  // IPv4-mapped ::ffff:0:0/96 -> embedded IPv4 must be public.
  if (g0 === 0 && g1 === 0 && g2 === 0 && g3 === 0 && g4 === 0 && g5 === 0xffff) {
    return isPublicIPv4Octets(octetsFromGroups(g6, g7));
  }

  // NAT64 well-known prefix 64:ff9b::/96 -> embedded IPv4 must be public.
  if (g0 === 0x0064 && g1 === 0xff9b && g2 === 0 && g3 === 0 && g4 === 0 && g5 === 0) {
    return isPublicIPv4Octets(octetsFromGroups(g6, g7));
  }

  // 6to4 2002::/16 -> embedded IPv4 lives in g1/g2.
  if (g0 === 0x2002) {
    return isPublicIPv4Octets(octetsFromGroups(g1, g2));
  }

  // Teredo 2001:0000::/32 -> server IPv4 in g2/g3, obfuscated client IPv4
  // in g6/g7 (bitwise complement of the real client address).
  if (g0 === 0x2001 && g1 === 0x0000) {
    const server = octetsFromGroups(g2, g3);
    const clientObf = ((g6 << 16) | g7) >>> 0;
    const client = (~clientObf) >>> 0;
    const clientOct = [(client >>> 24) & 255, (client >>> 16) & 255, (client >>> 8) & 255, client & 255];
    return isPublicIPv4Octets(server) && isPublicIPv4Octets(clientOct);
  }

  // ULA fc00::/7
  if ((g0 & 0xfe00) === 0xfc00) return false;
  // Link-local fe80::/10
  if ((g0 & 0xffc0) === 0xfe80) return false;
  // Multicast ff00::/8
  if (g0 >= 0xff00) return false;
  // Documentation 2001:db8::/32
  if (g0 === 0x2001 && g1 === 0x0db8) return false;
  // Benchmarking 2001:2::/48
  if (g0 === 0x2001 && g1 === 0x0002 && g2 === 0) return false;
  // Global unicast must live in 2000::/3.
  if ((g0 & 0xe000) !== 0x2000) return false;
  return true;
}

function validateDnsOrIpv4(host) {
  if (host === '') return false;
  const h = host.toLowerCase();
  // Hosts that look like numeric IP encodings must be canonical public IPv4.
  if (/^[0-9a-fx.]+$/.test(h) && /\d/.test(h)) {
    const loose = looseParseIPv4(h);
    if (loose !== null) {
      if (!/^(0|[1-9]\d{0,2})(\.(0|[1-9]\d{0,2})){3}$/.test(h)) return false;
      const oct = h.split('.').map(Number);
      if (oct.some((x) => x > 255)) return false;
      return isPublicIPv4Octets(oct);
    }
  }
  // Strict DNS hostname syntax.
  if (h.length > 253) return false;
  const labels = h.split('.');
  if (labels.length < 2) return false; // single-label hosts are banned
  for (const lab of labels) {
    if (lab.length === 0 || lab.length > 63) return false;
    if (!/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(lab)) return false;
  }
  if (h === 'localhost' || h === 'home.arpa') return false;
  const suffixes = ['.localhost', '.local', '.internal', '.lan', '.test', '.invalid', '.home.arpa', '.onion'];
  for (const suf of suffixes) {
    if (h.endsWith(suf)) return false;
  }
  return true;
}

export function isSafePublicHttps(raw) {
  if (typeof raw !== 'string' || raw.length < 9) return false;
  if (!/^https:\/\//i.test(raw)) return false;
  if (RE_WS.test(raw) || RE_CTRL.test(raw) || RE_CF.test(raw)) return false;
  if (raw.includes('\\') || raw.includes('*')) return false;

  const rest = raw.slice(8);
  let end = rest.length;
  for (let i = 0; i < rest.length; i += 1) {
    const c = rest[i];
    if (c === '/' || c === '?' || c === '#') { end = i; break; }
  }
  const authority = rest.slice(0, end);
  const tail = rest.slice(end);
  if (authority.length === 0) return false;
  if (authority.includes('@')) return false;

  let host;
  let portStr = null;
  if (authority[0] === '[') {
    const close = authority.indexOf(']');
    if (close < 0) return false;
    host = authority.slice(1, close);
    const after = authority.slice(close + 1);
    if (after === '') { /* no port */ } else if (after[0] === ':') portStr = after.slice(1);
    else return false;
  } else {
    const colon = authority.indexOf(':');
    if (colon >= 0) {
      host = authority.slice(0, colon);
      portStr = authority.slice(colon + 1);
    } else {
      host = authority;
    }
  }
  if (portStr !== null) {
    if (!/^\d+$/.test(portStr) || portStr.length === 0 || Number(portStr) > 65535) return false;
  }
  if (host.includes(':')) {
    if (!validateIPv6(host)) return false;
  } else if (!validateDnsOrIpv4(host)) {
    return false;
  }

  // Path portion (before ?/#) traversal / encoding checks.
  const pathPart = tail.split(/[?#]/)[0];
  if (pathPart.length > 0 && !pathIsSafe(pathPart)) return false;
  return true;
}

// kind: 'callback' requires public https only; 'link' allows root-relative too.
export function validateEndpoint(raw, { relativeAllowed }) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (/^https:\/\//i.test(raw)) return isSafePublicHttps(raw);
  if (relativeAllowed) return isSafeRootRelative(raw);
  return false;
}
